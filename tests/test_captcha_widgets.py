#!/usr/bin/env python3
"""Embedded human verification widgets: detection, hints, refused clicks and the read-only view.

组件的网址、尺寸和结果字段照着 2026-12 用官方测试密钥加载的真实组件写，测试本身不访问外网。
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fp_harness_pkg import captcha_widgets as captcha  # noqa: E402
from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402

ENV = "env-02"
WIDGET_NODE = 900
TOKEN = "TOKEN-MUST-NOT-LEAK"

TURNSTILE = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/turnstile/f/av0/rch/x/1x0AA/auto/fbE/new/normal?lang=auto"
RECAPTCHA = "https://www.google.com/recaptcha/api2/anchor?ar=1&k=6Le&hl=zh-CN&size=normal"
RECAPTCHA_POPUP = "https://www.google.com/recaptcha/api2/bframe?hl=zh-CN&k=6Le"
HCAPTCHA = "https://newassets.hcaptcha.com/captcha/v1/e1bb/static/hcaptcha.html#frame=checkbox&id=0z&host=localhost"


@pytest.mark.parametrize(("url", "expected"), [
    (TURNSTILE, (captcha.TURNSTILE, False)),
    (RECAPTCHA, (captcha.RECAPTCHA, False)),
    (RECAPTCHA.replace("api2", "enterprise").replace("www.google.com", "www.recaptcha.net"), (captcha.RECAPTCHA, False)),
    (RECAPTCHA_POPUP, (captcha.RECAPTCHA, True)),
    (HCAPTCHA, (captcha.HCAPTCHA, False)),
    (HCAPTCHA.replace("=checkbox", "=challenge"), (captcha.HCAPTCHA, True)),
    (RECAPTCHA.replace("size=normal", "size=invisible"), None),
    (HCAPTCHA.replace("=checkbox", "=checkbox-invisible"), None),
    (TURNSTILE.replace("cloudflare.com", "cloudflare.com.example.com"), None),
    ("https://www.google.com/maps/embed?pb=1", None),
    ("https://[broken", None),
    ("", None),
])
def test_only_widgets_a_visitor_may_have_to_solve_are_recognised(url: str, expected: Any) -> None:
    assert captcha.classify(url) == expected


class WidgetPage:
    """Adds iframes and result fields to FakeChromeInstance's page snapshot."""

    def __init__(self, chrome: Any) -> None:
        self.chrome = chrome
        self.iframes: list[dict[str, Any]] = []
        self.fields: dict[str, str] = {}

    def show(self, src: str, box: list[float], visibility: str = "visible") -> None:
        self.iframes.append({"src": src, "box": box, "visibility": visibility})

    def _snapshot(self) -> dict[str, Any]:
        snap = self.chrome._build_dom_and_ax()[1]
        strings, doc = snap["strings"], snap["documents"][0]
        nodes, layout = doc["nodes"], doc["layout"]
        nodes["inputValue"], nodes["textValue"] = {"index": [], "value": []}, {"index": [], "value": []}

        def s(value: str) -> int:
            strings.append(value)
            return len(strings) - 1

        def add(tag: str, backend_id: int, attrs: dict[str, str]) -> int:
            nodes["parentIndex"].append(4)
            nodes["nodeName"].append(s(tag))
            nodes["backendNodeId"].append(backend_id)
            nodes["attributes"].append([s(x) for pair in attrs.items() for x in pair])
            return len(nodes["nodeName"]) - 1

        for n, frame in enumerate(self.iframes):
            layout["nodeIndex"].append(add("IFRAME", WIDGET_NODE + n, {"src": frame["src"]}))
            layout["bounds"].append(frame["box"])
            layout["styles"].append([s(v) for v in ("inline", frame["visibility"], "1", "auto", "auto")])
            layout["text"].append(-1)
        for name, value in self.fields.items():
            hidden = name.startswith("cf-")
            i = add("INPUT" if hidden else "TEXTAREA", 0, {"name": name, **({"type": "hidden"} if hidden else {})})
            rare = nodes["inputValue" if hidden else "textValue"]
            rare["index"].append(i)
            rare["value"].append(s(value))
        return snap

    async def __call__(self, ws: Any, pkt: dict[str, Any]) -> bool:
        method, node = pkt.get("method"), int((pkt.get("params") or {}).get("backendNodeId") or 0)
        if method == "DOMSnapshot.captureSnapshot":
            result: dict[str, Any] = self._snapshot()
        elif method == "DOM.getContentQuads" and WIDGET_NODE <= node < WIDGET_NODE + len(self.iframes):
            x, y, w, h = self.iframes[node - WIDGET_NODE]["box"]
            result = {"quads": [[x, y, x + w, y, x + w, y + h, x, y + h]]}
        else:
            return False
        await ws.send_json({"id": pkt["id"], "sessionId": pkt.get("sessionId"), "result": result})
        return True


async def _open(env: ClusterTestEnv) -> tuple[Any, WidgetPage]:
    await env.mgr.update_profile(ENV, {"agent_enabled": True})
    harness = env.new_harness()
    await harness.claim_env(ENV)
    chrome = env.chromes[env.mgr.find_profile(ENV)["cdp_port"]]
    page = chrome.custom_ws_responder = WidgetPage(chrome)
    return harness, page


def _click(x: float, y: float) -> list[dict[str, Any]]:
    return [{"type": "click", "x": x, "y": y, "coord_space": "viewport_css"}]


@_async_test
async def test_turnstile_only_warns_and_clears_once_it_passes_by_itself() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.show(TURNSTILE, [100, 300, 300, 65])
            page.fields["cf-turnstile-response"] = ""
            text, _, meta = await harness.observe(ENV)
            assert meta["compliance_gate"] == captcha.PENDING
            assert "still checking" in text and "fp_request_handoff" not in text

            _, _, meta = await harness.act(ENV, [{"type": "fill", "ref": "@e1", "text": "me"}, {"type": "click", "ref": "@e2"}])
            assert meta["batch"]["executed_steps"] == 2, "the rest of the form stays usable"
            clicks = page.chrome.click_count
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness.act(ENV, _click(120, 330))
            assert exc.value.error_code == "COMPLIANCE_GATE_BLOCKED"
            assert page.chrome.click_count == clicks

            page.fields["cf-turnstile-response"] = TOKEN
            text, _, meta = await harness.observe(ENV, full_ax=True)
            assert meta["compliance_gate"] == "clear" and "NOTICE" not in text
            assert TOKEN not in text and TOKEN not in str(meta)
        finally:
            await harness.shutdown()


@_async_test
async def test_a_widget_that_does_not_pass_is_handed_to_the_operator() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.show(TURNSTILE, [100, 300, 300, 65])
            page.fields["cf-turnstile-response"] = ""
            await harness.observe(ENV)
            with mock.patch.object(captcha, "AUTO_PASS_SEC", 0.0):
                text, _, meta = await harness.observe(ENV)
            assert meta["compliance_gate"] == captcha.PENDING
            assert "needs a person" in text and f"fp_request_handoff(env_id='{ENV}'" in text

            # 勾选框类的组件不会自己通过，一出现就提示
            page.iframes.clear()
            page.fields = {"g-recaptcha-response": ""}
            page.show(RECAPTCHA, [100, 300, 304, 78])
            text, _, _ = await harness.observe(ENV)
            assert "reCAPTCHA widget needs a person" in text

            page.iframes[0]["box"] = [100, 500, 304, 78]  # 观察之后页面滚动过，按组件现在的位置拦
            await harness.act(ENV, _click(120, 320), observe_after="none")
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness.act(ENV, _click(120, 520))
            assert exc.value.error_code == "COMPLIANCE_GATE_BLOCKED"

            page.fields["g-recaptcha-response"] = TOKEN
            assert (await harness.observe(ENV))[2]["compliance_gate"] == "clear", "must not ask for the same check twice"
        finally:
            await harness.shutdown()


@_async_test
async def test_an_open_picture_challenge_pauses_input_until_it_is_solved() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            page.show(RECAPTCHA.replace("size=normal", "size=invisible"), [1020, 700, 256, 60])
            page.show(RECAPTCHA_POPUP, [1, -9999, 300, 150], visibility="hidden")
            page.show(TURNSTILE, [0, 0, 1, 1])
            page.fields = {"g-recaptcha-response": "", "cf-turnstile-response": ""}
            text, _, meta = await harness.observe(ENV)
            assert meta["compliance_gate"] == "clear" and "NOTICE" not in text, "invisible widgets are not reported"

            page.iframes[1].update(box=[200, 100, 400, 580], visibility="visible")
            text, _, meta = await harness.observe(ENV)
            assert (meta["compliance_gate"], meta["compliance_reason"]) == ("handoff_required", "captcha_challenge")
            for step in ({"type": "click", "ref": "@e1"}, {"type": "press", "key": "Enter"}):
                _, _, meta = await harness.act(ENV, [step])
                assert meta["batch"]["steps"][0]["status"] == "blocked_by_compliance_gate"
            assert page.chrome.click_count == 0

            page.iframes[1].update(box=[1, -9999, 300, 150], visibility="hidden")
            page.fields["g-recaptcha-response"] = TOKEN
            assert (await harness.observe(ENV))[2]["compliance_gate"] == "clear"
            await harness.act(ENV, [{"type": "click", "ref": "@e1"}])
            assert page.chrome.click_count == 1
        finally:
            await harness.shutdown()


@_async_test
async def test_an_unreadable_result_is_not_reported_as_failed() -> None:
    async with ClusterTestEnv() as env:
        harness, page = await _open(env)
        try:
            # 只读模式下网关会清空隐藏字段，已经通过的 Turnstile 看起来和没通过一样
            page.show(TURNSTILE, [100, 300, 300, 65])
            page.fields["cf-turnstile-response"] = TOKEN
            text, _, meta = await harness.verify_readonly(ENV, mode="compact")
            assert meta["compliance_gate"] == "clear"
            assert "cannot be read here" in text and TOKEN not in text

            page.fields.clear()  # 网站可以选择不放结果字段
            text, _, meta = await harness.observe(ENV)
            assert meta["compliance_gate"] == "clear" and "cannot be read here" in text
            with pytest.raises(env.harness_mod.HarnessError):
                await harness.act(ENV, _click(120, 330))
        finally:
            await harness.shutdown()
