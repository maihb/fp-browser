"""Spot human verification widgets embedded in an ordinary page (Turnstile, reCAPTCHA, hCaptcha).

整页拦截由 observation.detect_passive_compliance_gate 识别。嵌在登录页、表单里的组件是跨域 iframe，里面的
文字读不到，但 iframe 的网址、大小，以及验证结果字段有没有值，都在主页面的 DOMSnapshot 里，靠这三样判断。
只看不碰：不点组件，也不把验证结果的内容带出去。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import constants as const

PENDING = "verification_pending"
AUTO_PASS_SEC = 10.0  # Turnstile 多半几秒内自己通过，这段时间内只让调用方等
MIN_SIZE_PX = 30.0  # 隐形组件的 iframe 是 0x0 或 1x1

TURNSTILE, RECAPTCHA, HCAPTCHA = "Cloudflare Turnstile", "reCAPTCHA", "hCaptcha"
_RESULT_FIELDS = {
    "cf-turnstile-response": TURNSTILE,
    "g-recaptcha-response": RECAPTCHA,
    "h-captcha-response": HCAPTCHA,
}


@dataclass(frozen=True)
class Widget:
    vendor: str
    is_challenge: bool  # True = 弹出来的选图题，False = 嵌在页面里的勾选框
    backend_node_id: int


@dataclass
class State:
    """Per-page state kept on the CDP session; replaced on navigation."""

    unsolved: list[Widget] = field(default_factory=list)
    since_mono: float = 0.0


def classify(url: str) -> tuple[str, bool] | None:
    """(vendor, is_challenge) for a widget the visitor may have to solve, None for anything else."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if host == "challenges.cloudflare.com" and "/turnstile/" in parts.path:
        return TURNSTILE, False
    if host in ("www.google.com", "google.com", "www.recaptcha.net", "recaptcha.net") and parts.path.startswith("/recaptcha/"):
        if parts.path.endswith("/bframe"):
            return RECAPTCHA, True
        if parts.path.endswith("/anchor") and parse_qs(parts.query).get("size") != ["invisible"]:
            return RECAPTCHA, False
    if host == "hcaptcha.com" or host.endswith(".hcaptcha.com"):
        frame = parse_qs(parts.fragment).get("frame")
        if frame in (["checkbox"], ["challenge"]):
            return HCAPTCHA, frame == ["challenge"]
    return None


def scan(snap_res: dict[str, Any], *, readonly: bool = False) -> tuple[list[Widget], set[str]]:
    """Return (visible widgets not known to be solved, vendors whose result cannot be read)."""
    strings = snap_res.get("strings") or []

    def text(idx: Any) -> str:
        return str(strings[idx]) if isinstance(idx, int) and 0 <= idx < len(strings) else ""

    widgets: list[Widget] = []
    fields: dict[str, int] = {}
    solved: dict[str, int] = {}
    for doc in snap_res.get("documents") or []:
        nodes, layout = doc.get("nodes") or {}, doc.get("layout") or {}
        attributes, backend_ids = nodes.get("attributes") or [], nodes.get("backendNodeId") or []
        bounds, styles = layout.get("bounds") or [], layout.get("styles") or []
        layout_of = {node: i for i, node in enumerate(layout.get("nodeIndex") or [])}
        values: dict[int, str] = {}
        for key in ("inputValue", "textValue"):
            rare = nodes.get(key) or {}
            values.update((i, text(v)) for i, v in zip(rare.get("index") or [], rare.get("value") or []))

        for i, name_idx in enumerate(nodes.get("nodeName") or []):
            tag = text(name_idx).upper()
            if tag not in ("IFRAME", "INPUT", "TEXTAREA") or i >= len(attributes):
                continue
            raw = attributes[i] or []
            attrs = {text(raw[j]).lower(): text(raw[j + 1]) for j in range(0, len(raw) - 1, 2)}
            if tag != "IFRAME":
                vendor = _RESULT_FIELDS.get(attrs.get("name", ""))
                if vendor:
                    fields[vendor] = fields.get(vendor, 0) + 1
                    solved[vendor] = solved.get(vendor, 0) + bool(values.get(i))
                continue
            found = classify(attrs.get("src", ""))
            pos = layout_of.get(i)
            if not found or pos is None or pos >= len(bounds) or i >= len(backend_ids):
                continue
            # 样式顺序与 harness 里 captureSnapshot 的 computedStyles 一致：display、visibility、opacity
            style = [text(s) for s in (styles[pos] if pos < len(styles) else [])]
            if min(bounds[pos][2:4]) >= MIN_SIZE_PX and (len(style) < 2 or style[1] == "visible"):
                widgets.append(Widget(*found, int(backend_ids[i])))

    shown: dict[str, int] = {}
    for w in widgets:
        if not w.is_challenge:
            shown[w.vendor] = shown.get(w.vendor, 0) + 1
    passed = {v for v, n in shown.items() if solved.get(v, 0) >= n}
    # 只读模式下网关会清空隐藏字段，Turnstile 的结果正好放在隐藏字段里
    unknown = {v for v in shown if v not in passed and (v not in fields or (readonly and v == TURNSTILE))}
    return [w for w in widgets if w.is_challenge or w.vendor not in passed], unknown


def check(cdp: Any, snap_res: dict[str, Any], env_id: str, status: str, reason: str) -> tuple[str, str, str]:
    """Combine the page-level gate with embedded widgets: (gate status, reason, extra notice for the caller)."""
    state: State = cdp.captcha
    state.unsolved, unknown = scan(snap_res, readonly=cdp.mode == "readonly")
    if not state.unsolved:
        state.since_mono = 0.0
        return status, reason, ""
    now = time.monotonic()
    state.since_mono = state.since_mono or now
    if status != "clear":
        return status, reason, ""
    if any(w.is_challenge for w in state.unsolved):
        return "handoff_required", "captcha_challenge", ""

    vendors = {w.vendor for w in state.unsolved}
    names = " and ".join(sorted(vendors))
    handoff = f"fp_request_handoff(env_id='{env_id}', reason='captcha_challenge')"
    if vendors <= unknown:
        return status, reason, (
            f"NOTICE: This page embeds a {names} widget, but whether it has passed cannot be read here; check a "
            f"screenshot. Never click it. If it has not passed and your task needs this form, call {handoff}."
        )
    if vendors == {TURNSTILE} and now - state.since_mono < AUTO_PASS_SEC:
        return PENDING, "captcha_challenge", (
            f"NOTICE: The embedded {names} widget is still checking and often passes by itself. Never click it. You may "
            'fill in the rest of the form, then {"type": "wait", "ms": 5000} and observe again before submitting.'
        )
    return PENDING, "captcha_challenge", (
        f"NOTICE: The embedded {names} widget needs a person. Never click it. If your task needs this form, fill in the "
        f"rest first, then call {handoff} instead of submitting, and ask the operator to submit too: a passed check "
        "expires within minutes. The rest of the page can be used normally."
    )


async def refuse_click(cdp: Any, act: dict[str, Any], x: float, y: float) -> None:
    """Raise if a click at viewport point (x, y) would land on an unsolved widget, wherever it has scrolled to."""
    state = getattr(cdp, "captcha", None)
    kind = str(act.get("type") or act.get("action") or "").strip().lower()
    if state is None or kind in ("hover", "scroll"):
        return
    for widget in state.unsolved:
        try:
            res = await cdp.send(
                "DOM.getContentQuads",
                {"backendNodeId": widget.backend_node_id},
                session_id=cdp.active_session_id,
                timeout=4.0,
            )
        except const.HarnessError as exc:
            if exc.error_code != "CDP_ERROR":
                raise
            continue  # 组件已经不在页面上了
        for quad in res.get("quads") or []:
            if min(quad[0::2]) <= x <= max(quad[0::2]) and min(quad[1::2]) <= y <= max(quad[1::2]):
                raise const.HarnessError(
                    f"Compliance gate blocked a click on the {widget.vendor} human verification widget. "
                    "Call fp_request_handoff to delegate verification to the human operator.",
                    error_code="COMPLIANCE_GATE_BLOCKED",
                    status=400,
                )
