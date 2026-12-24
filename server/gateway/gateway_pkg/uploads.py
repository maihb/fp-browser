"""Streams files from the MCP client to the manager. Bodies can be gigabytes, so nothing is buffered here."""

from __future__ import annotations

import json
import urllib.parse

import aiohttp
from aiohttp import web

from . import config as cfg
from . import manager_client as mgr_client
from . import security as sec

ROUTE = "/{token}/profiles/{env_id}/uploads/{digest:[0-9a-f]{64}}/{name}"


def _bad_request(message: str) -> web.HTTPBadRequest:
    return web.HTTPBadRequest(
        text=json.dumps({"ok": False, "error": message, "error_code": "BAD_REQUEST"}, ensure_ascii=False),
        content_type="application/json",
    )


async def api_upload(request: web.Request) -> web.Response:
    sec.check_token(request)
    env_id = cfg.validate_env_id(request.match_info["env_id"])
    lease_id = sec.extract_lease_id(request)
    name = urllib.parse.quote(request.match_info["name"], safe="")
    url = f"{mgr_client._mgr_base(request.app)}/api/agent/profiles/{env_id}/uploads/{request.match_info['digest']}/{name}"
    headers = {**mgr_client._mgr_headers(request.app), "X-Lease-Id": lease_id}
    session: aiohttp.ClientSession = request.app["session"]

    if request.method == "PUT":
        if not request.content_length:
            raise _bad_request("缺少 Content-Length，或文件是空的")
        # 先验租约再收内容：传到一半才拒绝的话，客户端只会看到连接被重置，不知道原因。
        await mgr_client.authorize_cdp_target(request.app, env_id, lease_id, write_intent=True)
        headers["Content-Length"] = str(request.content_length)
        call = session.put(
            url,
            data=request.content,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
        )
    else:
        call = session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=25))
    async with call as resp:
        raw = await resp.text()
        if resp.status >= 400:
            mgr_client._raise_for_manager_error(resp.status, raw)
        return web.json_response(json.loads(raw))
