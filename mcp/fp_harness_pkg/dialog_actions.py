"""Answer a page's own alert / confirm / prompt / "leave this page?" dialog.

对话框开着的时候页面的主线程是停住的，读页面、点击、跳转都会一直等到超时。
所以一弹出来就让等待中的命令立刻失败，把对话框内容告诉调用方，由它决定确认还是取消。
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

from . import constants as const

OPEN_CODE = "PAGE_DIALOG_OPEN"
ACTIONS = ("accept_dialog", "dismiss_dialog")


def open_error() -> const.HarnessError:
    return const.HarnessError("A page dialog is open and has paused the page.", OPEN_CODE, 409)


def receipt(cdp: Any) -> str:
    dialog = cdp.open_dialogs[-1] if cdp.open_dialogs else {"type": "unknown", "message": ""}
    hint = (
        "accept_dialog leaves the page and discards unsaved input, dismiss_dialog stays"
        if dialog["type"] == "beforeunload"
        else "accept_dialog = OK, dismiss_dialog = Cancel"
    )
    return (
        f"[JS_DIALOG_OPEN: type={dialog['type']} message={json.dumps(dialog['message'], ensure_ascii=False)} | "
        f"URL: {cdp.active_url[:140]}]\n"
        f"The page is paused until this is answered with fp_act: {hint}."
    )


async def resolve(cdp: Any, kind: str, step: dict[str, Any]) -> dict[str, Any]:
    if not cdp.open_dialogs:
        raise const.HarnessError("No page dialog is open.", "NO_PAGE_DIALOG", 409)
    dialog = cdp.open_dialogs[-1]
    params: dict[str, Any] = {"accept": kind == "accept_dialog"}
    if step.get("text") is not None and dialog["type"] == "prompt":
        params["promptText"] = str(step["text"])
    cdp.open_dialogs.clear()  # 先清掉：应答后页面可能马上弹出下一个，不能把新的一起清了
    await cdp.send("Page.handleJavaScriptDialog", params, session_id=cdp.active_session_id, timeout=6.0)
    await cdp.micro_settle(base_wait_ms=200, max_settle_ms=2500)
    return {"dialog": dialog["type"], "message": dialog["message"]}


async def cancel_leftover(cdp: Any) -> None:
    """弹窗只能由看到它弹出来的那个会话应答，会话结束前不处理掉，下一个会话就只能看着页面卡住。"""
    if cdp.open_dialogs and cdp.is_open:
        with contextlib.suppress(Exception):
            await cdp.send("Page.handleJavaScriptDialog", {"accept": False}, session_id=cdp.active_session_id, timeout=3.0)


async def raise_if_page_stuck(cdp: Any) -> None:
    """Call after a page command timed out: a live connection with a silent page is not a network problem."""
    if cdp is None or not cdp.is_open:
        return
    try:
        await cdp.send("Browser.getVersion", timeout=2.5)
    except Exception:
        return
    raise const.HarnessError(
        "The connection is fine but the page is not responding. Either it is very busy (observe once more), or an earlier "
        "session left a page dialog open. To recover, navigate to the page again with fp_act (unsaved input is lost), or "
        "call fp_request_handoff so the operator can answer the dialog on the remote desktop.",
        "PAGE_UNRESPONSIVE",
        409,
    )
