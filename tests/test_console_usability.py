#!/usr/bin/env python3
"""Rename-only endpoint, exit-IP display, remote-desktop entry, and session resume after restarts."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import tomllib
from unittest import mock

import aiohttp
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402

PROBE = "fp_manager_pkg.exit_probe.probe_exit_info"
UK_EXIT = {
    "ip": "203.0.113.9",
    "country": "英国",
    "country_code": "GB",
    "city": "伦敦",
    "isp": "Example ISP",
    "timezone": "Europe/London",
    "latency_ms": 85,
}


def _browser_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))


async def _profile(sess: aiohttp.ClientSession, env: ClusterTestEnv, env_id: str) -> dict:
    async with sess.get(f"{env.mgr_base}/api/profiles") as resp:
        assert resp.status == 200
        data = await resp.json()
    return next(p for p in data["profiles"] if p["id"] == env_id)


async def _wait_exit(sess: aiohttp.ClientSession, env: ClusterTestEnv, env_id: str, state: str) -> dict:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        cur = (await _profile(sess, env, env_id))["exit"]
        if cur and cur["state"] == state and not cur["checking"]:
            return cur
        await asyncio.sleep(0.02)
    raise AssertionError(f"{env_id} exit never reached {state}: {cur}")


@_async_test
async def test_rename_changes_only_the_name_and_keeps_browser_running() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.start_profile("env-01", focus_window=False)
        before = dict(env.mgr.find_profile("env-01"))
        pid = env.mgr.runtimes["env-01"].proc.pid
        url = f"{env.mgr_base}/api/profiles/env-01/rename"

        async with _browser_session() as sess:
            hdrs = {"X-CSRF-Token": await env.admin_login(sess)}

            async with sess.post(url, json={"name": "x"}) as resp:
                assert resp.status == 403, "rename must require CSRF"
            async with sess.post(url, json={"name": "  英国主号  "}, headers=hdrs) as resp:
                assert resp.status == 200
                assert (await resp.json())["name"] == "英国主号"

            for bad in ({"name": "a", "seed": 1}, {"name": "a", "proxy": ""}, {"name": " "}, {}, {"name": 5},
                        {"name": "a" * 65}, {"name": "a\nb"}):
                async with sess.post(url, json=bad, headers=hdrs) as resp:
                    assert resp.status == 400, bad
            async with sess.post(f"{env.mgr_base}/api/profiles/nope/rename", json={"name": "a"}, headers=hdrs) as resp:
                assert resp.status == 404

        after = dict(env.mgr.find_profile("env-01"))
        assert after.pop("name") == "英国主号"
        before.pop("name")
        assert after == before, "rename touched something other than the name"
        rt = env.mgr.runtimes["env-01"]
        assert rt.proc.pid == pid and rt.proc.returncode is None
        saved = json.loads(env.fp_manager.PROFILES_FILE.read_text(encoding="utf-8"))
        assert next(p for p in saved["profiles"] if p["id"] == "env-01")["name"] == "英国主号"


@_async_test
async def test_exit_ip_lifecycle_and_not_exposed_to_agents() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile("env-01", {"agent_enabled": True, "timezone": "America/Los_Angeles"})
        async with _browser_session() as sess:
            hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
            check_url = f"{env.mgr_base}/api/profiles/env-01/check-exit"

            await env.mgr.start_profile("env-01", focus_window=False)
            with mock.patch(PROBE, return_value=dict(UK_EXIT)) as probe:
                got = await _wait_exit(sess, env, "env-01", "ok")
                assert got["ip"] == UK_EXIT["ip"] and got["timezone_match"] is False
                assert probe.call_args.args[0] is None, "no proxy configured, lookup must go out directly"
                await asyncio.gather(*(e.exit_task for e in env.mgr.idle_exits.values() if e.exit_task))
                looked_up = probe.call_count  # 其他停着的环境也各查一次
                for _ in range(3):
                    await _profile(sess, env, "env-01")
                assert probe.call_count == looked_up, "polling must reuse the cached result"
                async with sess.post(check_url, json={}, headers=hdrs) as resp:
                    assert (await resp.json())["exit"]["ip"] == UK_EXIT["ip"]
                assert probe.call_count == looked_up + 1, "manual check must bypass the cache"

            agent_view = await env.mgr.agent_list_profiles()
            assert agent_view["profiles"] and all("exit" not in p for p in agent_view["profiles"])

            with mock.patch(PROBE, side_effect=ConnectionError("boom")):
                async with sess.post(check_url, json={}, headers=hdrs) as resp:
                    failed = (await resp.json())["exit"]
            assert failed["state"] == "error" and failed["error"] == "boom" and "ip" not in failed

            await env.mgr.stop_profile("env-01")
            with mock.patch(PROBE, return_value=dict(UK_EXIT)) as probe:
                assert (await _wait_exit(sess, env, "env-01", "ok"))["ip"] == UK_EXIT["ip"], "still shown once stopped"
                assert probe.call_args.args[0] is None


def _port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


@_async_test
async def test_exit_of_stopped_workspace_is_checked_without_starting_the_browser() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile("env-01", {"proxy": "socks5://198.51.100.1:1080", "timezone": "Europe/London"})
        own_port = int(env.mgr.find_profile("env-01")["cdp_port"]) + env.relay_offset
        ports: list[int] = []

        def _probe(port: int | None, *_args: object) -> dict:
            assert port is not None and _port_open(port), "the lookup must go through a live relay, never directly"
            ports.append(port)
            return dict(UK_EXIT)

        async with _browser_session() as sess:
            hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
            check_url = f"{env.mgr_base}/api/profiles/env-01/check-exit"
            with mock.patch(PROBE, side_effect=_probe):
                got = await _wait_exit(sess, env, "env-01", "ok")
                assert got["ip"] == UK_EXIT["ip"] and got["timezone_match"] is True
                assert len(ports) == 1 and ports[0] != own_port, "must not take the port the browser will use"
                assert not _port_open(ports[0]), "the temporary relay must be closed afterwards"
                await _profile(sess, env, "env-01")
                assert len(ports) == 1, "polling must reuse the cached result"
                async with sess.post(check_url, json={}, headers=hdrs) as resp:
                    assert (await resp.json())["exit"]["state"] == "ok"
                assert len(ports) == 2, "manual check must bypass the cache"
            assert not env.mgr.runtimes and not env.chromes, "checking must not launch a browser"
            assert not (await _profile(sess, env, "env-01"))["running"]

            # 换代理后旧结果立刻作废；代理不通要如实显示，不能退回直连去查。
            await env.mgr.update_profile("env-01", {"proxy": "socks5://198.51.100.2:1080"})
            with mock.patch(PROBE, side_effect=ConnectionError("boom")) as probe:
                failed = await _wait_exit(sess, env, "env-01", "error")
                assert failed["error"] == "boom" and "ip" not in failed
                assert all(call.args[0] is not None for call in probe.call_args_list)

            # 启动后改用运行实例自己的检测结果。
            await env.mgr.start_profile("env-01", focus_window=False)
            with mock.patch(PROBE, side_effect=_probe):
                assert (await _wait_exit(sess, env, "env-01", "ok"))["ip"] == UK_EXIT["ip"]
                assert ports[-1] == own_port


@_async_test
async def test_exit_lookups_of_stopped_workspaces_are_limited_and_pruned() -> None:
    from fp_manager_pkg import exit_probe

    async with ClusterTestEnv() as env:
        for i in range(6):
            await env.mgr.create_profile({"id": f"idle-{i}", "proxy": f"socks5://198.51.100.{i + 10}:1080"})
        lock, active, peak = threading.Lock(), 0, 0

        def _probe(*_args: object) -> dict:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return dict(UK_EXIT)

        with mock.patch(PROBE, side_effect=_probe):
            env.mgr.refresh_stale_exit_info()
            await asyncio.gather(*(e.exit_task for e in env.mgr.idle_exits.values() if e.exit_task))
        done = [k for k, e in env.mgr.idle_exits.items() if e.exit_info]
        assert {"env-01", *(f"idle-{i}" for i in range(6))} <= set(done)
        assert peak <= exit_probe.IDLE_CONCURRENCY
        await env.mgr.delete_profile("idle-0")
        env.mgr.refresh_stale_exit_info()
        assert "idle-0" not in env.mgr.idle_exits


@_async_test
async def test_exit_result_of_previous_proxy_node_is_discarded() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.start_profile("env-01", focus_window=False)
        rt = env.mgr.runtimes["env-01"]
        entered, release = threading.Event(), threading.Event()

        def _slow_probe(*_args: object) -> dict:
            entered.set()
            release.wait(5)
            return dict(UK_EXIT)

        with mock.patch(PROBE, side_effect=_slow_probe):
            task = env.mgr._ensure_exit_probe("env-01", rt)
            await asyncio.to_thread(entered.wait, 5)
            assert env.mgr._ensure_exit_probe("env-01", rt) is task, "concurrent checks must share one lookup"
            rt.launched_proxy = "socks5://198.51.100.1:1080"
            release.set()
            await task
        assert env.mgr._public_exit(rt)["state"] == "idle"


@_async_test
async def test_rdp_credential_requires_admin_and_secret_file_is_removed(tmp_path: Path | None = None) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        secret_file = Path(tmp) / "fp-rdp.secret"
        secret_file.write_text("Rdp_secret_1", encoding="utf-8")
        extra = {"FP_RDP_SECRET_FILE": str(secret_file), "RDP_USER": "desk", "PUBLIC_RDP_PORT": "53389", "PUBLIC_NOVNC_PORT": "6081"}
        with mock.patch.dict(os.environ, extra, clear=False):
            async with ClusterTestEnv() as env:
                assert not secret_file.exists(), "secret file must be removed once read"
                url = f"{env.mgr_base}/api/auth/rdp-credential"
                async with _browser_session() as sess:
                    async with sess.post(url, json={}) as resp:
                        assert resp.status == 401
                    hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
                    async with sess.post(url, json={}) as resp:
                        assert resp.status == 403
                    async with sess.post(url, json={}, headers=hdrs) as resp:
                        assert resp.status == 200 and "no-store" in resp.headers.get("Cache-Control", "")
                        assert await resp.json() == {"ok": True, "user": "desk", "password": "Rdp_secret_1"}
                    async with sess.get(f"{env.mgr_base}/api/profiles") as resp:
                        raw = await resp.text()
                    assert "Rdp_secret_1" not in raw
                    acc = json.loads(raw)["desktop_access"]
                    assert (acc["rdp_port"], acc["rdp_user"], acc["novnc_port"]) == (53389, "desk", 6081)
                await env.mgr.start_profile("env-01", focus_window=False)
                assert "FP_RDP_SECRET_FILE" not in env.chromes[19201].spawned_env

            # 文件已被读走：重启后的管理器没有凭据，应明确返回 404。
            async with ClusterTestEnv() as env:
                async with _browser_session() as sess:
                    hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
                    async with sess.post(f"{env.mgr_base}/api/auth/rdp-credential", json={}, headers=hdrs) as resp:
                        assert resp.status == 404


class _ForwardProxy(BaseHTTPRequestHandler):
    geo_body = b""
    seen: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).seen.append(self.path)
        if self.path.startswith("http://ip-api.com/"):
            body, code = type(self).geo_body, 200 if type(self).geo_body else 503
        elif self.path.startswith("http://api.ipify.org/"):
            body, code = b"203.0.113.77", 200
        else:
            body, code = b"", 502
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


def test_probe_goes_through_relay_and_falls_back_to_plain_ip() -> None:
    from fp_manager_pkg import exit_probe

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ForwardProxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        _ForwardProxy.geo_body = json.dumps(
            {"status": "success", "query": "203.0.113.9", "country": "英国", "countryCode": "GB",
             "city": "伦敦", "timezone": "Europe/London", "isp": "Example ISP"}
        ).encode()
        info = exit_probe.probe_exit_info(port, 4.0)
        assert info["ip"] == "203.0.113.9" and info["timezone"] == "Europe/London" and info["latency_ms"] >= 1
        assert len(_ForwardProxy.seen) == 1 and _ForwardProxy.seen[0].startswith("http://ip-api.com/")

        _ForwardProxy.geo_body = b""
        info = exit_probe.probe_exit_info(port, 4.0)
        assert info["ip"] == "203.0.113.77" and info["timezone"] == ""
    finally:
        srv.shutdown()
        srv.server_close()
    with pytest.raises(ConnectionError):
        exit_probe.probe_exit_info(port, 2.0)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("Europe/London", "Europe/London", True),
        ("Asia/Shanghai", "Asia/Hong_Kong", True),
        ("Europe/London", "UTC", False),
        ("America/Los_Angeles", "Asia/Shanghai", False),
        ("America/Los_Angeles", "", None),
        ("Not/AZone", "UTC", None),
    ],
)
def test_timezone_comparison_covers_dst(a: str, b: str, expected: bool | None) -> None:
    from fp_manager_pkg.exit_probe import timezones_equivalent

    assert timezones_equivalent(a, b) is expected


def test_desktop_defaults_favor_smoothness_and_entrypoint_hands_over_rdp_secret() -> None:
    gfx = tomllib.loads((SERVER_DIR / "desktop_assets/xrdp_gfx.toml").read_text(encoding="utf-8"))
    assert gfx["codec"]["order"][0] == "RFX"
    assert gfx["x264"]["lan"]["fps_num"] == 60 and gfx["x264"]["lan"]["vbv_max_bitrate"] >= 16_000
    ini = (SERVER_DIR / "desktop_assets/xrdp.ini").read_text(encoding="utf-8")
    for key in ("h264_frame_interval", "rfx_frame_interval", "normal_frame_interval"):
        assert f"{key}=16" in ini

    entry = (SERVER_DIR / "entrypoint.sh").read_text(encoding="utf-8")
    write_at = entry.index('"$RDP_PASSWORD" > /run/fp-rdp.secret')
    assert entry.rindex("umask 077", 0, write_at) > entry.index("chpasswd")
    assert write_at < entry.index("unset RDP_PASSWORD RDP_PW\nRDP_UID")


def _running_file(env: ClusterTestEnv) -> Path:
    return env.fp_manager.MANAGER_DIR / "running.json"


def _saved_running(env: ClusterTestEnv) -> list[str]:
    return json.loads(_running_file(env).read_text(encoding="utf-8"))["running"]


@_async_test
async def test_running_workspaces_are_relaunched_after_container_restart() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile("env-01", {"auto_start": False})
        for eid in ("env-01", "env-02", "env-03"):
            await env.mgr.start_profile(eid)
        assert _saved_running(env) == ["env-01", "env-02", "env-03"]

        await env.mgr.stop_profile("env-01")
        assert _saved_running(env) == ["env-02", "env-03"], "a deliberate stop must not come back"
        await env.mgr.restart_profile("env-02")
        assert _saved_running(env) == ["env-02", "env-03"]

        await env.mgr.shutdown_all()
        assert not env.mgr.runtimes
        assert _saved_running(env) == ["env-02", "env-03"], "container shutdown must keep the record"

        # 同一份数据目录上的新管理器，等于容器重启后的状态。
        env.mgr.shutting_down = False
        env.mgr._init_resume_state()
        order: list[tuple[str, list[str]]] = []
        real_start = env.mgr.start_profile

        async def _tracked(eid: str, **kw: object) -> dict:
            if eid == "env-02":
                order.append((eid, _saved_running(env)))
                raise RuntimeError("simulated launch failure")
            res = await real_start(eid, **kw)
            order.append((eid, _saved_running(env)))
            return res

        with mock.patch.object(env.mgr, "start_profile", side_effect=_tracked):
            await env.mgr.launch_startup_profiles()
        assert [eid for eid, _ in order] == ["env-02", "env-03"]
        assert "env-03" in order[0][1], "envs still waiting for their turn must stay recorded"
        assert _saved_running(env) == ["env-03"] and set(env.mgr.runtimes) == {"env-03"}


@_async_test
async def test_startup_ids_survive_missing_or_broken_record() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile("env-01", {"auto_start": True})
        _running_file(env).unlink(missing_ok=True)
        assert env.mgr.take_startup_ids() == ["env-01"]
        for broken in ("{", "[]", '{"running": 5}'):
            _running_file(env).write_text(broken, encoding="utf-8")
            assert env.mgr.take_startup_ids() == ["env-01"], broken
        _running_file(env).write_text('{"running": ["env-03", "deleted-env"]}', encoding="utf-8")
        assert env.mgr.take_startup_ids() == ["env-01", "env-03"]


@_async_test
async def test_previous_tabs_are_restored_only_when_a_session_exists() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.start_profile("env-02")
        first = env.chromes[19202].cmd_args
        assert first[-1] == "about:blank" and "--restore-last-session" not in first

        sessions = Path(env.mgr.find_profile("env-02")["user_data_dir"]) / "Default" / "Sessions"
        sessions.mkdir(parents=True)
        (sessions / "Session_1").write_bytes(b"")
        assert env.mgr.engine.build_startup_args(env.mgr.find_profile("env-02")) == ["about:blank"]
        (sessions / "Session_2").write_bytes(b"SNSS")
        await env.mgr.restart_profile("env-02")
        again = env.chromes[19202].cmd_args
        assert again[-1] == "--restore-last-session" and "about:blank" not in again


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("hostname", ["127.0.0.1", "192.0.2.5", "fp.example.com", "::1"])
def test_rdp_link_is_a_valid_url(hostname: str) -> None:
    """An unescaped colon makes everything after rdp:// an invalid port, and the browser silently drops the link."""
    js = (SERVER_DIR / "fp_manager_pkg/static/console.js").read_text(encoding="utf-8")
    code = js[js.index("function desktopHost()"):js.index("function renderDesktopNav()")]
    code += js[js.index("function rdpSettings()"):js.index("async function copyRdpPassword()")]
    script = (
        f"const window = {{ location: {{ hostname: {json.dumps(hostname)} }} }};"
        "const state = { desktop_access: { rdp_port: 53389, rdp_user: 'admin' }, desktop_screen: { width: 1920, height: 1080 } };"
        f"{code}; const u = rdpUri(); new URL(u); console.log(u);"
    )
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, res.stderr
    uri = res.stdout.strip()
    assert ":" not in uri[len("rdp://"):]
    host = f"[{hostname}]" if ":" in hostname else hostname
    from urllib.parse import unquote

    assert unquote(uri).startswith(f"rdp://full address=s:{host}:53389&username=s:admin&")


def test_taskbar_clock_follows_the_focused_workspace(tmp_path: Path) -> None:
    import ctypes
    from datetime import datetime, timezone
    import importlib.util

    with mock.patch.object(ctypes, "CDLL", return_value=mock.MagicMock()):
        spec = importlib.util.spec_from_file_location("fp_decor_clock", str(SERVER_DIR / "fp_decor.py"))
        decor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(decor)

    now = datetime(2026, 12, 22, 2, 56, tzinfo=timezone.utc)
    assert decor.format_clock({"id": "uy", "timezone": "America/Los_Angeles"}, now) == "uy · 洛杉矶 12-21 18:56"
    assert decor.format_clock({"id": "uk", "timezone": "Europe/London"}, now) == "uk · 伦敦 12-22 02:56"
    assert decor.format_clock({"id": "x", "timezone": "America/Port_of_Spain"}, now) == "x · Port of Spain 12-21 22:56"
    for unknown in (None, {"id": "x", "timezone": "Bad/Zone"}, {"id": "x"}):
        assert decor.format_clock(unknown, now) == "UTC 12-22 02:56"

    out = tmp_path / "clock.txt"
    writer = decor.ClockWriter(out, max_bytes=60)
    la, uk = {"id": "uy", "timezone": "America/Los_Angeles"}, {"id": "uk", "timezone": "Europe/London"}
    for prof in (la, la, uk):
        writer.update(prof)
    lines = out.read_text(encoding="utf-8").splitlines()
    assert [ln.split(" ")[0] for ln in lines] in (["uy", "uk"], ["uy", "uy", "uk"]), "unchanged text must not be appended"
    for prof in (la, uk, la, uk):
        writer.update(prof)
    assert out.stat().st_size <= 60 + 40, "file must be truncated instead of growing forever"
    assert out.read_text(encoding="utf-8").splitlines()[-1].startswith("uk · ")

    rc = (SERVER_DIR / "desktop_assets/tint2rc").read_text(encoding="utf-8")
    assert "panel_items = ETSE" in rc and rc.count("execp = new") == 2 and "/run/fp-clock.txt" in rc


def test_taskbar_titles_start_with_the_workspace_name() -> None:
    from taskbar_titles import TaskbarTitles, format_title

    shop = {"id": "shop-01", "name": "店铺A"}
    assert format_title(shop, "订单 - 后台 - Chromium") == "店铺A · 订单 - 后台"
    assert format_title(shop, "订单 - Google Chrome") == "店铺A · 订单"
    assert format_title({"id": "shop-01", "name": " "}, "Chromium 使用技巧 - Chromium") == "shop-01 · Chromium 使用技巧"
    assert format_title({"id": "x", "name": "一二三四五六七八九十一二三四五"}, "a") == "一二三四五六七八九十一二三… · a"

    windows = {1: ["订单 - Chromium", "订单 - Chromium"], 2: ["", ""]}
    watched, writes = [], []

    def write(wid, text):
        writes.append(text)
        windows[wid][1] = text

    titles = TaskbarTitles(lambda wid: tuple(windows[wid]), write, watched.append)
    assert titles.assign(1, shop) is True and windows[1][1] == "店铺A · 订单"
    assert titles.assign(1, shop) is False and titles.refresh(1) is False, "its own write must not trigger another one"
    windows[1] = ["首页 - Chromium", "首页 - Chromium"]  # the window manager resets it when the page title changes
    assert titles.refresh(1) is True and windows[1][1] == "店铺A · 首页"
    titles.assign(1, {"id": "shop-01", "name": "店铺B"})
    assert windows[1] == ["首页 - Chromium", "店铺B · 首页"], "the real window title stays untouched"
    assert titles.assign(2, shop) is False, "a window without a title yet is left alone"
    assert watched == [1, 2] and len(writes) == 3
    titles.keep_only([2])
    assert titles.refresh(1) is False

    decor = (SERVER_DIR / "fp_decor.py").read_text(encoding="utf-8")
    assert "titles.assign(wid, matched_prof)" in decor and "titles.refresh(ev.xproperty.window)" in decor
    assert "taskbar_titles.py" in (SERVER_DIR / "Dockerfile").read_text(encoding="utf-8")


def test_rdp_certificate_survives_container_rebuilds(tmp_path: Path) -> None:
    import subprocess

    entry = (SERVER_DIR / "entrypoint.sh").read_text(encoding="utf-8")
    block = entry[entry.index("TLS_DIR=/profile"):entry.index("# Apply modular xrdp")].replace("chown root:root", ": chown")

    def boot(container: str) -> bytes:
        xrdp = tmp_path / container
        xrdp.mkdir()
        script = block.replace("/profile/", f"{tmp_path}/profile/").replace("/etc/xrdp/", f"{xrdp}/")
        subprocess.run(["sh", "-ec", "TLS_CN=desk.example.com\n" + script], check=True)
        assert (xrdp / "key.pem").stat().st_mode & 0o777 == 0o600
        return (xrdp / "cert.pem").read_bytes()

    first = boot("a")
    assert boot("b") == first, "a rebuilt container must present the same certificate"
    tls = tmp_path / "profile/_fp_manager/tls"
    assert tls.stat().st_mode & 0o777 == 0o700
    (tls / "cert.pem").write_text("broken")
    renewed = boot("c")
    assert renewed != first and b"BEGIN CERTIFICATE" in renewed


@_async_test
async def test_decor_state_reports_the_timezone_the_browser_was_launched_with() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile("env-01", {"timezone": "Europe/London"})
        await env.mgr.start_profile("env-01")
        await env.mgr.update_profile("env-01", {"timezone": "Asia/Tokyo"})
        state = {p["id"]: p for p in (await env.mgr.serialize_decor_state())["profiles"]}
        assert state["env-01"]["timezone"] == "Europe/London", "pages keep the old timezone until the browser restarts"
        await env.mgr.stop_profile("env-01")
        state = {p["id"]: p for p in (await env.mgr.serialize_decor_state())["profiles"]}
        assert state["env-01"]["timezone"] == "Asia/Tokyo"


def test_list_pencil_is_the_only_rename_entry() -> None:
    js = (SERVER_DIR / "fp_manager_pkg/static/console.js").read_text(encoding="utf-8")
    assert js.count("startRename(") == 2, "one definition and one caller: the pencil in the list"
    submit = js[js.index("async function submitEditor(ev)"):]
    assert submit.count("payload.name =") == 1
    assert submit.index("if (!editingId) {") < submit.index("payload.name =") < submit.index("method: 'POST'")
