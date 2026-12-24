"""Ask Chromium to quit over CDP, so that it writes cookies and tabs to disk before the process ends.

直接发 SIGTERM 时 Chromium 会立刻退出，最近约 30 秒写入的 Cookie 还没落盘：刚登录的账号，再打开就掉线了。
"""

from __future__ import annotations

import asyncio
import base64
import os
import urllib.parse

from . import config as cfg

EXIT_WAIT_SEC = 6.0
_REQUEST = b'{"id":1,"method":"Browser.close"}'


async def _send_close(cdp_port: int) -> None:
    version = await asyncio.to_thread(cfg._http_json_sync, f"http://127.0.0.1:{cdp_port}/json/version", timeout=1.5)
    path = urllib.parse.urlsplit(str(version["webSocketDebuggerUrl"])).path
    reader, writer = await asyncio.open_connection("127.0.0.1", cdp_port)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        writer.write(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{cdp_port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode("ascii")
        )
        head = await reader.readuntil(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("浏览器拒绝了调试连接")
        # 只发这一条短消息，不值得为它引入 WebSocket 依赖：单帧文本，客户端必须加掩码。
        mask = os.urandom(4)
        writer.write(
            bytes((0x81, 0x80 | len(_REQUEST))) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(_REQUEST))
        )
        await writer.drain()
        await reader.read(1)  # 等它回应或断开，太早关连接这条命令可能还没被处理
    finally:
        writer.close()


async def quit_gracefully(proc: asyncio.subprocess.Process, cdp_port: int) -> bool:
    """False means the browser did not go away in time and the caller has to end the process."""
    async def _quit() -> None:
        await _send_close(cdp_port)
        await proc.wait()

    try:
        await asyncio.wait_for(_quit(), timeout=EXIT_WAIT_SEC)
    except Exception as exc:
        cfg.log(f"浏览器没有自行退出，改为直接结束进程 (pid={proc.pid}): {type(exc).__name__}")
        return proc.returncode is not None
    return True
