"""Files sent over from the AI client's machine, so a page's file chooser can pick them up.

放在 /downloads/.uploads/<env_id>/<摘要>/<文件名>：
- 目录和文件都归 root，浏览器用户只能读。否则浏览器被攻破后放一个链接，就能让 root 把文件写到别处。
- 按内容摘要分目录：网页看到的是原文件名，重试时又不用把同一个视频再传一遍。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import time
import urllib.parse

from . import config as cfg
from . import storage_layout
from .downloads import _check_name

MAX_UPLOAD_BYTES = 4 * 1024**3
KEEP_SEC = 7 * 86400
LEASE_TOUCH_SEC = 20.0
_FREE_SPACE_RESERVE = 2 * 1024**3
_FLUSH_BYTES = 1024 * 1024
_ROUTE_RE = re.compile(r"/api/agent/profiles/([^/]+)/uploads/([0-9a-f]{64})/([^/]+)")


def is_upload_path(path: str) -> bool:
    return _ROUTE_RE.fullmatch(path) is not None


def _target(env_id: str, digest: str, name: str) -> Path:
    _check_name(name)
    if len(name.encode("utf-8")) > 200:
        raise ValueError("文件名太长（最多 200 字节）")
    return storage_layout.uploads_dir(env_id) / digest[:16] / name


def purge_expired(env_id: str) -> None:
    try:
        batches = list(storage_layout.uploads_dir(env_id).iterdir())
    except OSError:
        return
    deadline = time.time() - KEEP_SEC
    for batch in batches:
        try:
            expired = batch.stat().st_mtime < deadline
        except OSError:
            continue
        if expired:
            shutil.rmtree(batch, ignore_errors=True)


def _find_existing(target: Path) -> int | None:
    try:
        size = target.stat().st_size
        os.utime(target.parent)  # 还在用的文件重新计算保留期
    except OSError:
        return None
    return size


def _open_partial(target: Path, size: int) -> tuple[Path, int]:
    # 逐级建目录并固定权限，不受进程 umask 影响，保证浏览器用户能读到。
    for folder in (target.parents[2], target.parents[1], target.parent):
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o755)
    if shutil.disk_usage(target.parent).free - size < _FREE_SPACE_RESERVE:
        raise ValueError("服务器磁盘空间不足，放不下这个文件")
    partial = target.parent / f".part-{secrets.token_hex(8)}"
    return partial, os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)


def _write(fd: int, sha: "hashlib._Hash", data: bytes) -> None:
    sha.update(data)
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _commit(partial: Path, target: Path) -> None:
    os.chmod(partial, 0o644)
    os.replace(partial, target)


class UploadsMixin:
    async def _require_upload_lease(self, env_id: str, lease_id: str) -> None:
        """Also slides the lease, so a transfer longer than the TTL does not lose the workspace halfway."""
        res = await self.agent_authorize_cdp(env_id, lease_id, write_intent=True)
        if res["mode"] != "exclusive":
            raise cfg.LockedError("传文件需要先领取工作区", "LEASE_REQUIRED", {"env_id": env_id})

    async def receive_upload(
        self,
        env_id: str,
        lease_id: str,
        digest: str,
        name: str,
        size: int,
        reader: asyncio.StreamReader,
        buffered: bytes,
    ) -> dict:
        target = _target(env_id, digest, name)
        if not 0 < size <= MAX_UPLOAD_BYTES:
            raise ValueError(f"文件大小必须在 1 字节到 {MAX_UPLOAD_BYTES // 1024**3} GB 之间")
        await self._require_upload_lease(env_id, lease_id)
        await asyncio.to_thread(purge_expired, env_id)
        partial, fd = await asyncio.to_thread(_open_partial, target, size)
        try:
            try:
                sha = hashlib.sha256()
                pending = bytearray(buffered[:size])
                left = size - len(pending)
                touched = time.monotonic()
                while left or pending:
                    if left:
                        chunk = await asyncio.wait_for(reader.read(min(65536, left)), timeout=60.0)
                        if not chunk:
                            raise ValueError("文件没有传完，连接已断开")
                        pending += chunk
                        left -= len(chunk)
                    if len(pending) >= _FLUSH_BYTES or not left:
                        await asyncio.to_thread(_write, fd, sha, bytes(pending))
                        pending.clear()
                    if time.monotonic() - touched > LEASE_TOUCH_SEC:
                        await self._require_upload_lease(env_id, lease_id)
                        touched = time.monotonic()
            finally:
                os.close(fd)
            if sha.hexdigest() != digest:
                raise ValueError("文件内容校验不一致，请重新上传")
            await asyncio.to_thread(_commit, partial, target)
        finally:
            partial.unlink(missing_ok=True)
        cfg.log(f"已接收 {env_id} 的一个待上传文件（{size} 字节）")
        return {"ok": True, "exists": True, "path": str(target), "size": size}

    async def find_upload(self, env_id: str, lease_id: str, digest: str, name: str) -> dict:
        target = _target(env_id, digest, name)
        await self._require_upload_lease(env_id, lease_id)
        size = await asyncio.to_thread(_find_existing, target)
        return {"ok": True, "exists": size is not None, "path": str(target), "size": size or 0}


async def handle(
    mgr: UploadsMixin,
    method: str,
    path: str,
    headers: dict[str, str],
    size: int,
    reader: asyncio.StreamReader,
    buffered: bytes,
) -> dict:
    """The caller has already verified X-Internal-Token."""
    env_id, digest, name = (urllib.parse.unquote(seg) for seg in _ROUTE_RE.fullmatch(path).groups())
    if not cfg.ENV_ID_RE.fullmatch(env_id):
        raise ValueError("工作区 ID 格式无效")
    lease_id = headers.get("x-lease-id") or ""
    if method == "GET":
        return await mgr.find_upload(env_id, lease_id, digest, name)
    if method == "PUT":
        return await mgr.receive_upload(env_id, lease_id, digest, name, size, reader, buffered)
    raise ValueError("不支持的请求方法")
