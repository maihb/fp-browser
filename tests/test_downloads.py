#!/usr/bin/env python3
"""Per-workspace download folder: launch preferences, console list / fetch / delete, and path safety."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from unittest import mock
from urllib.parse import quote

import aiohttp
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402

STATIC_DIR = SERVER_DIR / "fp_manager_pkg/static"


def _browser_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))


def _user_dir(env: ClusterTestEnv, env_id: str) -> Path:
    return Path(env.mgr.find_profile(env_id)["user_data_dir"])


def _downloads(env: ClusterTestEnv, env_id: str) -> Path:
    path = _user_dir(env, env_id) / "Downloads"
    path.mkdir(parents=True, exist_ok=True)
    return path


@_async_test
async def test_each_workspace_downloads_into_its_own_folder() -> None:
    async with ClusterTestEnv() as env:
        seen = set()
        for env_id in ("env-01", "env-02"):
            await env.mgr.start_profile(env_id, focus_window=False)
            prefs = json.loads((_user_dir(env, env_id) / "Default/Preferences").read_text(encoding="utf-8"))
            expected = _user_dir(env, env_id) / "Downloads"
            assert prefs["download"]["default_directory"] == str(expected)
            assert prefs["savefile"]["default_directory"] == str(expected)
            assert expected.is_dir()
            seen.add(str(expected))
        assert len(seen) == 2


@_async_test
async def test_unusable_download_folder_keeps_other_preferences() -> None:
    async with ClusterTestEnv() as env:
        (_user_dir(env, "env-02") / "Downloads").write_text("not a folder", encoding="utf-8")
        await env.mgr.start_profile("env-02", focus_window=False)
        prefs = json.loads((_user_dir(env, "env-02") / "Default/Preferences").read_text(encoding="utf-8"))
        assert "download" not in prefs
        assert prefs["intl"]["accept_languages"]


@_async_test
async def test_list_fetch_and_delete() -> None:
    async with ClusterTestEnv() as env:
        folder = _downloads(env, "env-02")
        name = "报表 100%#1 'a\"b'.csv"
        body = os.urandom(700_001)
        (folder / name).write_bytes(body)
        (folder / "empty.txt").write_bytes(b"")
        (folder / "movie.mp4.crdownload").write_bytes(b"half")
        (folder / ".org.chromium.Chromium.x").write_bytes(b"tmp")
        (folder / "page_files").mkdir()
        os.utime(folder / name, (2_000_000_000, 2_000_000_000))
        base = f"{env.mgr_base}/api/profiles/env-02/downloads"
        url = f"{base}/{quote(name, safe='')}"

        async with _browser_session() as anon:
            for method, target in (("GET", base), ("GET", url), ("DELETE", url)):
                async with anon.request(method, _raw(target)) as resp:
                    assert resp.status == 401

        async with _browser_session() as sess:
            hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
            async with sess.get(base) as resp:
                files = (await resp.json())["files"]
            assert [f["name"] for f in files][0] == name, "newest first"
            assert {f["name"]: f["partial"] for f in files} == {name: False, "empty.txt": False, "movie.mp4.crdownload": True}
            assert files[0]["size"] == len(body)

            async with sess.get(_raw(url)) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Disposition"] == f"attachment; filename*=UTF-8''{quote(name, safe='')}"
                assert resp.headers["Content-Type"] == "application/octet-stream"
                assert await resp.read() == body
            async with sess.get(f"{base}/empty.txt") as resp:
                assert (resp.status, await resp.read()) == (200, b"")

            async with sess.delete(_raw(url)) as resp:
                assert resp.status == 403, "delete must require CSRF"
            assert (folder / name).exists()
            async with sess.delete(_raw(url), headers=hdrs) as resp:
                assert resp.status == 200
            assert not (folder / name).exists()
            for method in ("GET", "DELETE"):
                async with sess.request(method, _raw(url), headers=hdrs) as resp:
                    assert resp.status == 404

            async with sess.get(f"{env.mgr_base}/api/profiles/env-03/downloads") as resp:
                assert (await resp.json())["files"] == [], "never launched: no folder yet"
            async with sess.get(f"{env.mgr_base}/api/profiles/nope/downloads") as resp:
                assert resp.status == 404


def _raw(url: str):
    from yarl import URL

    return URL(url, encoded=True)


@_async_test
async def test_links_and_paths_cannot_leave_the_folder() -> None:
    """The manager runs as root while the browser user owns this folder, so nothing in it may be followed."""
    async with ClusterTestEnv() as env:
        folder = _downloads(env, "env-02")
        secret = env.tmp_dir / "secret.txt"
        secret.write_text("root only", encoding="utf-8")
        (folder / "link.txt").symlink_to(secret)
        (folder / "sub").mkdir()
        os.mkfifo(folder / "pipe")
        base = f"{env.mgr_base}/api/profiles/env-02/downloads"

        async with _browser_session() as sess:
            hdrs = {"X-CSRF-Token": await env.admin_login(sess)}
            async with sess.get(base) as resp:
                assert (await resp.json())["files"] == []
            for bad in ("link.txt", "sub", "pipe", "..%2FDefault%2FPreferences", "%2Fetc%2Fpasswd", "%2E%2E", "a%00b"):
                for method in ("GET", "DELETE"):
                    async with sess.request(method, _raw(f"{base}/{bad}"), headers=hdrs) as resp:
                        assert resp.status in (400, 404), (method, bad)
                        assert "root only" not in await resp.text()
            assert secret.exists() and (folder / "link.txt").is_symlink()

            real = env.tmp_dir / "elsewhere"
            real.mkdir()
            (real / "secret.txt").write_text("root only", encoding="utf-8")
            other = _user_dir(env, "env-03")
            other.mkdir(parents=True, exist_ok=True)
            (other / "Downloads").symlink_to(real)
            for tail in ("", "/secret.txt"):
                async with sess.get(f"{env.mgr_base}/api/profiles/env-03/downloads{tail}") as resp:
                    assert resp.status == 403


@_async_test
async def test_interrupted_transfer_is_not_reported_as_complete() -> None:
    async with ClusterTestEnv() as env:
        path = _downloads(env, "env-02") / "big.bin"
        path.write_bytes(b"x" * 1000)
        real_open = env.mgr.open_download

        async def _claims_more(env_id: str, name: str):
            fh, size = await real_open(env_id, name)
            return fh, size + 5000

        async with _browser_session() as sess:
            await env.admin_login(sess)
            with mock.patch.object(env.mgr, "open_download", side_effect=_claims_more):
                with pytest.raises(aiohttp.ClientError):
                    async with sess.get(f"{env.mgr_base}/api/profiles/env-02/downloads/big.bin") as resp:
                        await resp.read()


def test_drawer_treats_file_names_as_untrusted_and_is_initialized_before_console() -> None:
    from fp_manager_pkg import ui_assets

    js = (STATIC_DIR / "downloads.js").read_text(encoding="utf-8")
    code = "\n".join(line for line in js.splitlines() if "不要拼进" not in line)
    assert "innerHTML" not in code and "onclick" not in code
    html = ui_assets.WEB_UI_HTML
    assert html.index("let filesEnvId") < html.rindex("bootstrapAuth();")
