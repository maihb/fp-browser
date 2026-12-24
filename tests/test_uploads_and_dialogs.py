#!/usr/bin/env python3
"""fp_upload_files end to end (client -> gateway -> manager -> file chooser) and page dialog handling."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import quote

import aiohttp
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402

ENV = "env-02"
NODE = 777


async def _allow_agent(env: ClusterTestEnv) -> None:
    await env.mgr.update_profile(ENV, {"agent_enabled": True})


class FakePage:
    """Answers the file chooser and dialog parts of CDP; everything else falls through to FakeChromeInstance."""

    def __init__(self) -> None:
        self.intercepting = False
        self.opens_chooser = True
        self.chooser: dict[str, Any] = {"frameId": "main-frame", "mode": "selectMultiple", "backendNodeId": NODE}
        self.document: dict[str, Any] = {"nodeName": "#document", "backendNodeId": 1}
        self.set_files: list[dict[str, Any]] = []
        self.iframe_session = ""
        self.long_poll = False
        self.dialog_on: str = ""
        self.dialog_type = "confirm"
        self.dialog_open = False
        self.dialog_answers: list[dict[str, Any]] = []
        self.blocked: list[dict[str, Any]] = []

    async def __call__(self, ws: Any, pkt: dict[str, Any]) -> bool:
        method, params, sid = pkt.get("method"), pkt.get("params") or {}, pkt.get("sessionId")

        async def reply(result: dict[str, Any] | None = None) -> bool:
            await ws.send_json({"id": pkt["id"], "sessionId": sid, "result": result or {}})
            return True

        if method == "Page.handleJavaScriptDialog":
            self.dialog_answers.append(params)
            self.dialog_open = False
            await ws.send_json({"method": "Page.javascriptDialogClosed", "sessionId": sid, "params": {}})
            return await reply()
        if self.dialog_open and sid:
            self.blocked.append(pkt)  # 真实浏览器此时也不会应答
            return True
        if method == "Page.setInterceptFileChooserDialog":
            self.intercepting = params["enabled"]
            return await reply()
        if method == "Page.getFrameTree" and sid == self.iframe_session:
            return await reply({"frameTree": {"frame": {"id": "x"}, "childFrames": [{"frame": {"id": "iframe-1"}}]}})
        if method == "Page.enable" and self.long_poll:
            for rid, kind, frame in (("r1", "Fetch", "page-1"), ("r2", "Document", "iframe-1")):
                await ws.send_json({
                    "method": "Network.requestWillBeSent",
                    "sessionId": sid,
                    "params": {"requestId": rid, "type": kind, "frameId": frame},
                })
            return await reply()
        if method == "DOM.getDocument":
            return await reply({"root": self.document})
        if method == "DOM.setFileInputFiles":
            self.set_files.append({**params, "sid": sid})
            return await reply()
        released = method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased"
        if self.dialog_on and (method == self.dialog_on or (self.dialog_on == "click" and released)):
            self.dialog_on, self.dialog_open = "", True
            await ws.send_json({
                "method": "Page.javascriptDialogOpening",
                "sessionId": sid,
                "params": {"type": self.dialog_type, "message": "确定发布吗？", "url": "https://a.example"},
            })
            return True
        if released and self.intercepting and self.opens_chooser:
            await ws.send_json({"method": "Page.fileChooserOpened", "sessionId": sid, "params": self.chooser})
        return False


async def _open(env: ClusterTestEnv) -> tuple[Any, FakePage]:
    await _allow_agent(env)
    harness = env.new_harness()
    await harness.claim_env(ENV)
    page = FakePage()
    env.chromes[env.mgr.find_profile(ENV)["cdp_port"]].custom_ws_responder = page
    await harness.observe(ENV)
    return harness, page


@_async_test
async def test_upload_button_receives_every_file_and_retry_sends_nothing() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            video = env.tmp_dir / "新品 100%#1 'a\"b'.mp4"
            video.write_bytes(os.urandom(3_000_001))
            cover = env.tmp_dir / "cover.png"
            cover.write_bytes(b"png")
            args = {"paths": [str(video), str(cover)], "ref": "@e1"}

            text, _, meta = await harness.upload_files(ENV, args)
            assert "[UPLOAD: 2 file(s)" in text and "[ENV: env-02" in text
            assert meta["bytes"] == 3_000_004
            sent = page.set_files[0]
            assert sent["backendNodeId"] == NODE
            assert [Path(f).name for f in sent["files"]] == [video.name, cover.name]
            assert Path(sent["files"][0]).read_bytes() == video.read_bytes()
            assert Path(sent["files"][0]).is_relative_to(env.tmp_dir / "downloads/.uploads" / ENV)
            assert os.stat(sent["files"][0]).st_mode & 0o777 == 0o644
            assert page.intercepting is False, "the human operator must get normal file dialogs back"

            before = os.stat(sent["files"][0]).st_ino
            await harness.upload_files(ENV, args)
            assert os.stat(page.set_files[1]["files"][0]).st_ino == before, "same content must not be sent again"
            assert not [p for p in (env.tmp_dir / "downloads/.uploads").rglob(".part-*")]
        finally:
            await harness.shutdown()


@_async_test
async def test_chooser_inside_a_cross_origin_iframe_uses_that_frames_session() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.iframe_session = "iframe-session"
            harness._sessions[ENV]._session_to_target["iframe-session"] = "x"
            page.chooser = {"frameId": "iframe-1", "mode": "selectSingle", "backendNodeId": NODE}
            pic = env.tmp_dir / "a.png"
            pic.write_bytes(b"a")
            await harness.upload_files(ENV, {"paths": [str(pic)], "ref": "@e1", "observe_after": "none"})
            assert page.set_files[-1]["sid"] == "iframe-session", "the event itself came from the page's session"
        finally:
            await harness.shutdown()


@_async_test
async def test_requests_that_never_finish_do_not_slow_every_action() -> None:
    async with ClusterTestEnv() as env:
        await _allow_agent(env)
        harness = env.new_harness()
        await harness.claim_env(ENV)
        page = FakePage()
        page.long_poll = True
        env.chromes[env.mgr.find_profile(ENV)["cdp_port"]].custom_ws_responder = page
        try:
            await harness.observe(ENV)
            assert set(harness._sessions[ENV].inflight_requests) == {"r1"}, "an iframe's document never reports back here"
            await asyncio.sleep(1.1)
            started = time.monotonic()
            await harness.act(ENV, [{"type": "click", "ref": "@e1"}])
            assert time.monotonic() - started < 1.5
        finally:
            await harness.shutdown()


@_async_test
async def test_chooser_problems_are_explained() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        sys.modules["fp_harness_pkg.uploads"].CHOOSER_WAIT_SEC = 0.2
        err = env.harness_mod.HarnessError
        try:
            a, b = env.tmp_dir / "a.png", env.tmp_dir / "b.png"
            a.write_bytes(b"a")
            b.write_bytes(b"b")

            page.opens_chooser = False
            with pytest.raises(err) as exc:
                await harness.upload_files(ENV, {"paths": [str(a)], "ref": "@e1"})
            assert exc.value.error_code == "NO_FILE_CHOOSER" and page.intercepting is False

            page.opens_chooser = True
            page.chooser = {"mode": "selectSingle", "backendNodeId": NODE}
            with pytest.raises(err) as exc:
                await harness.upload_files(ENV, {"paths": [str(a), str(b)], "ref": "@e1"})
            assert exc.value.error_code == "BAD_REQUEST"

            page.chooser = {"mode": "selectMultiple"}
            with pytest.raises(err) as exc:
                await harness.upload_files(ENV, {"paths": [str(a)], "ref": "@e1"})
            assert exc.value.error_code == "FILE_CHOOSER_UNSUPPORTED"

            for bad in ([], ["relative.png"], [str(env.tmp_dir / "missing.png")], [str(env.tmp_dir)]):
                with pytest.raises(err) as exc:
                    await harness.upload_files(ENV, {"paths": bad, "ref": "@e1"})
                assert exc.value.error_code == "BAD_REQUEST"
            assert page.set_files == []
        finally:
            await harness.shutdown()


def _file_input(node: int, *attrs: str) -> dict[str, Any]:
    return {"nodeName": "INPUT", "backendNodeId": node, "attributes": ["type", "file", *attrs]}


@_async_test
async def test_without_a_target_the_matching_file_input_is_used() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        err = env.harness_mod.HarnessError
        try:
            clip = env.tmp_dir / "clip.mp4"
            clip.write_bytes(b"v")
            with pytest.raises(err) as exc:
                await harness.upload_files(ENV, {"paths": [str(clip)]})
            assert exc.value.error_code == "NO_FILE_INPUT"

            image_only = _file_input(11, "accept", "image/*,.gif")
            video = _file_input(12, "accept", "video/mp4,video/quicktime", "multiple", "")
            page.document = {
                "nodeName": "#document",
                "backendNodeId": 1,
                "children": [
                    {"nodeName": "INPUT", "backendNodeId": 5, "attributes": ["type", "text"]},
                    image_only,
                    {"nodeName": "X-UP", "backendNodeId": 6, "shadowRoots": [
                        {"nodeName": "IFRAME", "backendNodeId": 7, "contentDocument": {"backendNodeId": 8, "children": [video]}},
                    ]},
                ],
            }
            await harness.upload_files(ENV, {"paths": [str(clip)], "observe_after": "none"})
            assert page.set_files[-1]["backendNodeId"] == 12

            page.document["children"].append(_file_input(13))
            with pytest.raises(err) as exc:
                await harness.upload_files(ENV, {"paths": [str(clip)]})
            assert exc.value.error_code == "AMBIGUOUS_FILE_INPUT" and "[2] accept=any" in exc.value.message
            await harness.upload_files(ENV, {"paths": [str(clip)], "input_index": 2, "observe_after": "none"})
            assert page.set_files[-1]["backendNodeId"] == 13
        finally:
            await harness.shutdown()


@_async_test
async def test_upload_endpoint_requires_the_exclusive_lease_and_intact_content() -> None:
    async with ClusterTestEnv() as env:
        harness, _ = await _open(env)
        try:
            lease = harness._leases[(ENV, "exclusive")].lease_id
            body = b"hello" * 1000
            digest = hashlib.sha256(body).hexdigest()
            root = env.tmp_dir / "downloads/.uploads"

            def url(token: str = env.cdp_token, name: str = "a.png", sha: str = digest) -> str:
                return f"{env.gw_origin}/{token}/profiles/{ENV}/uploads/{sha}/{name}"

            async with aiohttp.ClientSession() as sess:
                async def put(target: str, lid: str = lease, data: Any = body) -> tuple[int, dict]:
                    async with sess.put(target, data=data, headers={"X-Lease-Id": lid}) as resp:
                        return resp.status, await resp.json()

                assert (await put(url(token="wrong")))[0] == 403
                assert (await put(url(), lid="ls_nope"))[1]["error_code"] == "LEASE_EXPIRED"
                assert (await put(url(), lid=""))[1]["error_code"] == "ENV_LEASED"
                assert (await put(url(), data=b""))[0] == 400
                assert (await put(url(), data=b"tampered"))[0] == 400
                assert (await put(url(name="..%2F..%2Fescape")))[0] == 400
                assert (await put(url(name=quote("长" * 80))))[0] == 400
                assert not [p for p in root.rglob("*") if p.is_file()]

                direct = f"{env.mgr_base}/api/agent/profiles/{ENV}/uploads/{digest}/a.png"
                assert (await put(direct))[0] == 401, "the manager only accepts the gateway"

                assert (await put(url()))[1]["exists"] is True
                async with sess.get(url(), headers={"X-Lease-Id": lease}) as resp:
                    assert (await resp.json())["exists"] is True
        finally:
            await harness.shutdown()


@_async_test
async def test_long_transfer_keeps_the_lease_and_old_files_are_cleaned_up() -> None:
    async with ClusterTestEnv() as env:
        harness, _ = await _open(env)
        uploads = sys.modules["fp_manager_pkg.uploads"]
        uploads.LEASE_TOUCH_SEC = 0.05
        try:
            root = env.tmp_dir / "downloads/.uploads" / ENV
            stale = root / ("0" * 16)
            stale.mkdir(parents=True)
            (stale / "old.mp4").write_bytes(b"x")
            os.utime(stale, (time.time() - uploads.KEEP_SEC - 60,) * 2)

            lease = env.mgr.exclusive_leases[ENV]
            body = os.urandom(200_000)

            async def slow() -> Any:
                for i in range(0, len(body), 20_000):
                    await asyncio.sleep(0.05)
                    lease["expires_mono"] = min(lease["expires_mono"], time.monotonic() + 0.2)
                    yield body[i : i + 20_000]

            url = f"{env.gw_cdp_base}/profiles/{ENV}/uploads/{hashlib.sha256(body).hexdigest()}/a.bin"
            async with aiohttp.ClientSession() as sess:
                headers = {"X-Lease-Id": lease["lease_id"], "Content-Length": str(len(body))}
                async with sess.put(url, data=slow(), headers=headers) as resp:
                    assert resp.status == 200, await resp.text()
            assert not stale.exists()

            await harness.release_env(ENV)
            await env.mgr.delete_profile(ENV)
            assert not root.exists(), "deleting a workspace removes its files"
        finally:
            await harness.shutdown()


@_async_test
async def test_confirm_dialog_is_reported_at_once_and_can_be_answered() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.dialog_on = "click"
            started = time.monotonic()
            text, _, meta = await harness.act(ENV, [{"type": "click", "ref": "@e1"}, {"type": "press", "key": "Enter"}])
            assert "JS_DIALOG_OPEN: type=confirm" in text and "确定发布吗？" in text
            assert meta["stopped_at_step"] == 0
            assert "JS_DIALOG_OPEN" in (await harness.observe(ENV))[0]
            blocked, _, _ = await harness.act(ENV, [{"type": "click", "ref": "@e2"}])
            assert "JS_DIALOG_OPEN" in blocked and "executed=0/1" in blocked
            assert time.monotonic() - started < 5, "must not wait for CDP timeouts"

            text, _, _ = await harness.act(ENV, [{"type": "accept_dialog"}, {"type": "wait", "ms": 50}])
            assert page.dialog_answers == [{"accept": True}]
            assert "executed=2/2" in text and "Primary Action" in text

            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness.act(ENV, [{"type": "dismiss_dialog"}])
            assert exc.value.error_code == "NO_PAGE_DIALOG"
        finally:
            await harness.shutdown()


@_async_test
async def test_leave_page_prompt_does_not_hang_navigation() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.dialog_on, page.dialog_type = "Page.navigate", "beforeunload"
            started = time.monotonic()
            text, _, _ = await harness.act(ENV, [{"type": "navigate", "url": "https://b.example/"}])
            assert "type=beforeunload" in text and "discards unsaved input" in text
            assert time.monotonic() - started < 3
            await harness.act(ENV, [{"type": "dismiss_dialog"}], observe_after="none")
            assert page.dialog_answers == [{"accept": False}]
        finally:
            await harness.shutdown()


@_async_test
async def test_unanswered_dialog_does_not_block_the_next_session() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.dialog_on = "click"
            await harness.act(ENV, [{"type": "click", "ref": "@e1"}])
            await harness.release_env(ENV)
            assert page.dialog_answers == [{"accept": False}], "never confirm something nobody decided on"

            await harness.claim_env(ENV)
            await harness.observe(ENV)
            session = harness._sessions[ENV]
            send = session.send
            session.send = lambda *a, timeout=1.0, **kw: send(*a, timeout=min(timeout, 0.3), **kw)
            page.dialog_open = True  # 弹窗是别的会话留下的，这个会话收不到通知
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness.observe(ENV)
            assert exc.value.error_code == "PAGE_UNRESPONSIVE"
        finally:
            await harness.shutdown()
