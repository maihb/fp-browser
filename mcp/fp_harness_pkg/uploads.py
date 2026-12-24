"""fp_upload_files: send local files to the browser host, then hand them to the page's file chooser."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import mimetypes
from pathlib import Path
import time
from typing import Any
import unicodedata
import urllib.parse

try:
    import aiohttp  # type: ignore[import-not-found]
except ImportError:
    aiohttp = None  # type: ignore[assignment]

from . import cdp_session
from . import config as cfg
from . import constants as const
from . import input_dispatch as inp

CHOOSER_WAIT_SEC = 6.0
MAX_FILES = 35
_TARGET_KEYS = ("ref", "mark", "x", "y", "coord_space")

TOOL_SPEC: dict[str, Any] = {
    "name": "fp_upload_files",
    "description": (
        "Attach local files (images, videos, documents) to the current page of env_id. Files are read from "
        "the machine running this MCP server, streamed to the browser host, then given to the page's file chooser. "
        "Preferred: pass the page's upload button as ref='@eN' / mark=N / (x, y, coord_space); it is clicked and the "
        "chooser is answered without any OS dialog. Never click an upload button with fp_act, that opens a dialog "
        "nobody can answer. Without a target, the page's own <input type=file> is used directly. "
        "Returning means the page received the files, not that the site finished processing them: keep observing "
        "until the preview or progress is done before publishing. Safe to retry, unchanged files are not sent twice."
    ),
    "annotations": {"readOnlyHint": False, "destructiveHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "env_id": {"type": "string", "description": "Target workspace ID (e.g. 'env-01')."},
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Absolute local file paths ('~' allowed), in the order the page should receive them.",
            },
            "ref": {"type": "string", "description": "Upload button reference from fp_observe (e.g. '@e5')."},
            "mark": {"type": "integer", "description": "Upload button tag number [N] from a mode='som' screenshot."},
            "x": {"type": "number", "description": "Upload button horizontal coordinate (requires y and coord_space)."},
            "y": {"type": "number", "description": "Upload button vertical coordinate (requires x and coord_space)."},
            "coord_space": {
                "type": "string",
                "enum": ["norm_1000", "image_px", "viewport_css"],
                "description": "Required coordinate space whenever x and y are used.",
            },
            "input_index": {
                "type": "integer",
                "description": "Only without a target, when the page has several file inputs: 0-based index from the error message.",
            },
            "observe_after": {
                "type": "string",
                "enum": ["compact", "som", "raw", "none"],
                "default": "compact",
                "description": "Observation mode to return afterwards.",
            },
        },
        "required": ["env_id", "paths"],
    },
}


def _bad_request(message: str) -> const.HarnessError:
    return const.HarnessError(message, "BAD_REQUEST", 400)


def resolve_local_files(paths: Any) -> list[Path]:
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list) or not paths:
        raise _bad_request("'paths' must be a non-empty list of local file paths.")
    if len(paths) > MAX_FILES:
        raise _bad_request(f"At most {MAX_FILES} files per call.")
    files: list[Path] = []
    for raw in paths:
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            raise _bad_request(f"Path must be absolute: {raw}")
        if not path.is_file():
            raise _bad_request(f"File not found on this machine: {raw}")
        if path.stat().st_size == 0:
            raise _bad_request(f"File is empty: {raw}")
        files.append(path)
    return files


def _sha256(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(4 * 1024 * 1024):
            sha.update(chunk)
    return sha.hexdigest()


def _file_inputs(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Every <input type=file> below a DOM.getDocument node, including shadow roots and same-process frames."""
    found: list[dict[str, Any]] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if str(cur.get("nodeName") or "").upper() == "INPUT":
            raw = cur.get("attributes") or []
            attrs = {str(k).lower(): str(v) for k, v in zip(raw[::2], raw[1::2])}
            if attrs.get("type", "").lower() == "file" and "disabled" not in attrs:
                found.append({"node": int(cur["backendNodeId"]), "attrs": attrs})
        below = [*(cur.get("shadowRoots") or []), *(cur.get("children") or [])]
        if isinstance(cur.get("contentDocument"), dict):
            below.append(cur["contentDocument"])
        stack.extend(reversed(below))
    return found


def _accepts(accept: str, files: list[Path]) -> bool:
    rules = [r.strip().lower() for r in accept.split(",") if r.strip()]
    if not rules:
        return True
    for path in files:
        mime = (mimetypes.guess_type(path.name)[0] or "").lower()
        if not any(
            path.name.lower().endswith(rule)
            if rule.startswith(".")
            else rule in ("*", "*/*", mime) or (rule.endswith("/*") and mime.startswith(rule[:-1]))
            for rule in rules
        ):
            return False
    return True


def _frame_ids(tree: dict[str, Any]) -> set[str]:
    ids = {str((tree.get("frame") or {}).get("id") or "")}
    for child in tree.get("childFrames") or []:
        ids |= _frame_ids(child)
    return ids


async def _session_of_frame(cdp: cdp_session.NativeCDPSession, sessions: list[str], frame_id: str) -> str:
    """Node ids only mean something in the session that owns the frame, and any armed session may report the event."""
    for sid in sessions:
        with contextlib.suppress(const.HarnessError, TimeoutError):
            tree = await cdp.send("Page.getFrameTree", session_id=sid, timeout=4.0)
            if frame_id in _frame_ids(tree.get("frameTree") or {}):
                return sid
    return cdp.active_session_id


class HarnessUploadMixin:
    async def _send_file(self, env_id: str, lease: const.LeaseRecord, path: Path) -> str:
        """Returns the path as the browser sees it."""
        gw = self._get_gw()
        # macOS 可能把重音字母和韩文拆开存，统一成网页那边常用的写法，否则显示的文件名会变样。
        name = urllib.parse.quote(unicodedata.normalize("NFC", path.name), safe="")
        digest = await asyncio.to_thread(_sha256, path)
        url = f"{gw.http_base}/profiles/{urllib.parse.quote(env_id, safe='')}/uploads/{digest}/{name}"
        headers = {"X-Lease-Id": lease.lease_id}
        st, data = await self._http.request_json("GET", url, headers=headers, gw=gw, retries=2)
        if st == 200 and data.get("exists"):
            return str(data["path"])
        if st >= 400:
            self._raise_gateway_http_error(st, data, env_id)

        session = await self._http._ensure_aio()
        if session is None:
            raise const.HarnessError("Python 'aiohttp' package is required for uploads.", "DEPENDENCY_MISSING")
        for attempt in range(2):
            try:
                with path.open("rb") as fh:
                    async with session.put(
                        url,
                        data=fh,
                        headers=headers,
                        # 大视频传多久都正常，只限制连接时间；隧道断了连接会被关掉，不会一直等。
                        timeout=aiohttp.ClientTimeout(total=None, sock_connect=20),
                    ) as resp:
                        data = await resp.json(content_type=None)
                        if resp.status >= 400:
                            self._raise_gateway_http_error(resp.status, data if isinstance(data, dict) else {}, env_id)
                        return str(data["path"])
            except (aiohttp.ClientError, ConnectionError, TimeoutError, ValueError) as exc:
                if attempt == 1:
                    raise const.HarnessError(
                        f"Sending '{path.name}' to the browser host failed: {cfg.redact_secrets(exc, gw)}",
                        "UPLOAD_FAILED",
                        503,
                    ) from None
                await asyncio.sleep(const.BACKOFF_DELAYS[0])
        raise AssertionError("unreachable")

    async def _open_chooser(
        self, cdp: cdp_session.NativeCDPSession, target: dict[str, Any], file_count: int
    ) -> tuple[int, str]:
        opened: asyncio.Future = asyncio.get_running_loop().create_future()

        def on_event(method: str, params: dict[str, Any], _sid: str) -> None:
            if method == "Page.fileChooserOpened" and not opened.done():
                opened.set_result(params)

        # 上传按钮可能在跨域 iframe 里，它有自己的会话，要分别拦截。
        sessions = [cdp.active_session_id, *(s for s in cdp._session_to_target if s != cdp.active_session_id)]
        armed: list[str] = []
        cdp.event_listeners.append(on_event)
        try:
            for sid in sessions:
                try:
                    if sid != cdp.active_session_id:
                        await cdp.send("Page.enable", session_id=sid, timeout=4.0)
                    await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True}, session_id=sid, timeout=4.0)
                    armed.append(sid)
                except (const.HarnessError, TimeoutError):
                    if sid == cdp.active_session_id:
                        raise  # 没拦住就点下去，会在远程桌面上弹出没人能关的系统对话框
            qx, qy, _ = await self._resolve_action_target(cdp, target)
            await inp.dispatch_mouse_click_sequence(cdp, qx, qy, button="left", click_count=1)
            try:
                params = await asyncio.wait_for(opened, CHOOSER_WAIT_SEC)
            except asyncio.TimeoutError:
                raise const.HarnessError(
                    "The click did not open a file chooser. It may have opened a menu: call fp_observe, then retry with "
                    "the item that opens the chooser, or call again without a target to use the page's file input.",
                    "NO_FILE_CHOOSER",
                    409,
                ) from None
        finally:
            cdp.event_listeners.remove(on_event)
            for sid in armed:
                with contextlib.suppress(Exception):
                    await cdp.send(
                        "Page.setInterceptFileChooserDialog", {"enabled": False}, session_id=sid, timeout=4.0
                    )
        node = params.get("backendNodeId")
        if not node:
            raise const.HarnessError(
                "This page opens files through an API that cannot be answered remotely. Call again without a target, "
                "or use fp_request_handoff.",
                "FILE_CHOOSER_UNSUPPORTED",
                409,
            )
        if file_count > 1 and params.get("mode") == "selectSingle":
            raise _bad_request("This file chooser accepts only one file at a time.")
        return int(node), await _session_of_frame(cdp, armed, str(params.get("frameId") or ""))

    async def _find_file_input(
        self, cdp: cdp_session.NativeCDPSession, files: list[Path], input_index: Any
    ) -> tuple[int, str]:
        found: list[dict[str, Any]] = []
        for sid in [cdp.active_session_id, *(s for s in cdp._session_to_target if s != cdp.active_session_id)]:
            try:
                doc = await cdp.send("DOM.getDocument", {"depth": -1, "pierce": True}, session_id=sid, timeout=15.0)
            except (const.HarnessError, TimeoutError):
                if sid == cdp.active_session_id:
                    raise
                continue
            found += [{**item, "sid": sid} for item in _file_inputs(doc.get("root") or {})]
        if not found:
            raise const.HarnessError(
                "The page has no file input yet. Pass the upload button as ref, mark or (x, y, coord_space).",
                "NO_FILE_INPUT",
                409,
            )
        if input_index is not None:
            if not 0 <= int(input_index) < len(found):
                raise _bad_request(f"input_index must be between 0 and {len(found) - 1}.")
            usable = [found[int(input_index)]]
        else:
            usable = [
                item
                for item in found
                if _accepts(item["attrs"].get("accept", ""), files) and (len(files) == 1 or "multiple" in item["attrs"])
            ]
        if len(usable) != 1:
            listing = "; ".join(
                f"[{i}] accept={item['attrs'].get('accept') or 'any'} multiple={'multiple' in item['attrs']}"
                for i, item in enumerate(found)
            )
            raise const.HarnessError(
                f"{len(usable)} of {len(found)} file inputs match these files. Pass the upload button as a target, "
                f"or choose one with input_index: {listing}",
                "AMBIGUOUS_FILE_INPUT",
                409,
            )
        return usable[0]["node"], usable[0]["sid"]

    async def upload_files(self, env_id: str, args: dict[str, Any]) -> tuple[str, bytes | None, dict[str, Any]]:
        clean_eid = cfg._validate_env_id(env_id, allow_auto=False)
        files = resolve_local_files(args.get("paths"))
        target = {k: args[k] for k in _TARGET_KEYS if args.get(k) is not None}
        obs_mode = str(args.get("observe_after") or "compact").strip().lower()

        async with self._op_lock_for(clean_eid):
            lease = await self._ensure_exclusive_lease(clean_eid)
            started = time.monotonic()
            remote = [await self._send_file(clean_eid, lease, path) for path in files]
            sent_sec = time.monotonic() - started

            cdp, _ = await self._get_exclusive_session(clean_eid)
            if not cdp.active_session_id or not cdp.active_target_id:
                await cdp.ensure_active_page()
            if cdp.last_compliance_gate == "handoff_required" and cdp.last_compliance_reason == "captcha_challenge":
                raise const.HarnessError(
                    "The page shows a human verification challenge. Call fp_request_handoff first.",
                    "COMPLIANCE_GATE_BLOCKED",
                    400,
                )
            try:
                node, sid = (
                    await self._open_chooser(cdp, target, len(files))
                    if target
                    else await self._find_file_input(cdp, files, args.get("input_index"))
                )
                await cdp.send(
                    "DOM.setFileInputFiles", {"files": remote, "backendNodeId": node}, session_id=sid, timeout=20.0
                )
                await cdp.micro_settle(base_wait_ms=400, max_settle_ms=4000)
            except (ConnectionError, TimeoutError, OSError):
                self._sessions.pop(clean_eid, None)
                await cdp.close()
                raise

            total = sum(path.stat().st_size for path in files)
            summary = (
                f"[UPLOAD: {len(files)} file(s), {total / 1048576:.1f} MB handed to the page, transfer {sent_sec:.1f}s | "
                f"{', '.join(path.name for path in files)}]"
            )
            meta: dict[str, Any] = {"files": len(files), "bytes": total}
            if obs_mode == "none":
                return summary, None, meta
            text, img, obs_meta = await self._observe_unlocked(clean_eid, mode=obs_mode)
            return f"{text}\n{summary}", img, {**obs_meta, **meta}
