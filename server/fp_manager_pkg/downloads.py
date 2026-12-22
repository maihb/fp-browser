"""Per-workspace download folder: lives on the data volume, listed / fetched / deleted from the console."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import stat
from typing import BinaryIO

from . import config as cfg

DIR_NAME = "Downloads"
PARTIAL_SUFFIX = ".crdownload"
_MISSING = "文件不存在或已删除"


def prepare_downloads(user_data_dir: Path, prefs: dict) -> None:
    """Point Chromium at the workspace's own folder instead of the $HOME/Downloads shared by all workspaces."""
    target = user_data_dir / DIR_NAME
    try:
        target.mkdir(exist_ok=True)
    except OSError as exc:
        # 只影响下载位置，不能连累同一份 Preferences 里的语言和媒体设备设置。
        cfg.log(f"准备下载目录失败，沿用浏览器默认位置 ({target}): {exc}")
        return
    prefs.setdefault("download", {})["default_directory"] = str(target)
    prefs.setdefault("savefile", {})["default_directory"] = str(target)


# 管理进程是 root，而这个目录归浏览器用户所有：目录和文件都不跟随符号链接，
# 否则浏览器一旦被攻破，放一个链接就能借管理台读到 root 才能看的文件。
def _open_dir(user_data_dir: str) -> int:
    try:
        return os.open(Path(user_data_dir) / DIR_NAME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise PermissionError(f"下载目录不是普通文件夹，已拒绝访问: {exc.strerror}") from exc


def _check_name(name: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ValueError("文件名无效")


def list_files(user_data_dir: str) -> list[dict]:
    """Regular files only, newest first. Sub-folders and Chromium's hidden temp files are left out."""
    try:
        dir_fd = _open_dir(user_data_dir)
    except FileNotFoundError:
        return []
    files: list[dict] = []
    try:
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    entry.name.encode("utf-8")
                    st = entry.stat(follow_symlinks=False)
                except (OSError, UnicodeEncodeError):
                    continue
                if stat.S_ISREG(st.st_mode):
                    files.append({
                        "name": entry.name,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                        "partial": entry.name.endswith(PARTIAL_SUFFIX),
                    })
    finally:
        os.close(dir_fd)
    files.sort(key=lambda f: (-f["mtime"], f["name"]))
    return files


def open_file(user_data_dir: str, name: str) -> tuple[BinaryIO, int]:
    _check_name(name)
    try:
        dir_fd = _open_dir(user_data_dir)
        try:
            # O_NONBLOCK：万一是命名管道，打开时不会一直卡住。
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    except PermissionError:
        raise
    except OSError as exc:
        raise KeyError(_MISSING) from exc
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise KeyError(_MISSING)
    return os.fdopen(fd, "rb"), st.st_size


def delete_file(user_data_dir: str, name: str) -> None:
    _check_name(name)
    try:
        dir_fd = _open_dir(user_data_dir)
        try:
            if not stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                raise KeyError(_MISSING)
            os.unlink(name, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    except FileNotFoundError as exc:
        raise KeyError(_MISSING) from exc


class DownloadsMixin:
    """Console-facing access. Works whether or not the workspace is running."""

    async def _downloads_owner_dir(self, env_id: str) -> str:
        async with self.state_lock:
            prof = self.find_profile(env_id)
            if not prof:
                raise KeyError(f"工作区 '{env_id}' 不存在")
            return str(prof["user_data_dir"])

    async def list_downloads(self, env_id: str) -> list[dict]:
        return await asyncio.to_thread(list_files, await self._downloads_owner_dir(env_id))

    async def open_download(self, env_id: str, name: str) -> tuple[BinaryIO, int]:
        return await asyncio.to_thread(open_file, await self._downloads_owner_dir(env_id), name)

    async def delete_download(self, env_id: str, name: str) -> None:
        await asyncio.to_thread(delete_file, await self._downloads_owner_dir(env_id), name)
        cfg.log(f"已删除 {env_id} 的一个下载文件")
