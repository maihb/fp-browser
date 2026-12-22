#!/usr/bin/env python3
"""Rename-only endpoint, exit-IP display, remote-desktop entry, and session resume after restarts."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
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

            assert (await _profile(sess, env, "env-01"))["exit"] is None
            async with sess.post(check_url, json={}, headers=hdrs) as resp:
                assert resp.status == 400, "a stopped workspace has no exit"

            await env.mgr.start_profile("env-01", focus_window=False)
            with mock.patch(PROBE, return_value=dict(UK_EXIT)) as probe:
                got = await _wait_exit(sess, env, "env-01", "ok")
                assert got["ip"] == UK_EXIT["ip"] and got["timezone_match"] is False
                assert probe.call_args.args[0] is None, "no proxy configured, lookup must go out directly"
                for _ in range(3):
                    await _profile(sess, env, "env-01")
                assert probe.call_count == 1, "polling must reuse the cached result"
                async with sess.post(check_url, json={}, headers=hdrs) as resp:
                    assert (await resp.json())["exit"]["ip"] == UK_EXIT["ip"]
                assert probe.call_count == 2, "manual check must bypass the cache"

            agent_view = await env.mgr.agent_list_profiles()
            assert agent_view["profiles"] and all("exit" not in p for p in agent_view["profiles"])

            with mock.patch(PROBE, side_effect=ConnectionError("boom")):
                async with sess.post(check_url, json={}, headers=hdrs) as resp:
                    failed = (await resp.json())["exit"]
            assert failed["state"] == "error" and failed["error"] == "boom" and "ip" not in failed

            await env.mgr.stop_profile("env-01")
            assert (await _profile(sess, env, "env-01"))["exit"] is None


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
