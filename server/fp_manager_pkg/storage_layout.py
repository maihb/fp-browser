"""Keeps account data apart from what needs no backup: caches and downloads live on their own mounts.

/profile    登录状态、标签页、环境配置、字体 —— 备份这一个目录就够
/downloads  浏览器下载的文件，按环境分目录；AI 要上传到网页的文件暂存在 .uploads/ 下
/cache      可以重新生成的缓存，随时可删
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil

try:
    import pwd  # type: ignore[import-not-found]
except ImportError:
    pwd = None  # type: ignore[assignment]

from . import config as cfg

# Chromium 不能单独指定这些目录的位置，所以原位置放符号链接，内容放到 /cache。
# 只列体积大或会持续增长的；漏掉的新缓存目录只会让备份变大一点，不影响使用。
CACHE_DIRS = (
    "GPUPersistentCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "component_crx_cache",
    "extensions_crx_cache",
    "Default/Cache",
    "Default/Code Cache",
    "Default/Service Worker",
    "Default/Shared Dictionary",
    "Default/GPUCache",
    "Default/DawnWebGPUCache",
    "Default/DawnGraphiteCache",
)


def cache_dir(env_id: str) -> Path:
    return cfg.CACHE_ROOT / env_id


def downloads_dir(env_id: str) -> Path:
    return cfg.DOWNLOADS_ROOT / env_id


def uploads_dir(env_id: str) -> Path:
    # 环境 ID 不会以点开头，不会和某个环境的下载目录撞名。
    return cfg.DOWNLOADS_ROOT / ".uploads" / env_id


def _chown(path: Path, browser_user: str | None, *, recursive: bool = False) -> None:
    if not browser_user or pwd is None:
        return
    pw = pwd.getpwnam(browser_user)
    os.chown(path, pw.pw_uid, pw.pw_gid, follow_symlinks=False)
    if recursive:
        for root, dirs, files in os.walk(path):
            for name in dirs + files:
                os.chown(os.path.join(root, name), pw.pw_uid, pw.pw_gid, follow_symlinks=False)


def make_env_dir(path: Path, browser_user: str | None) -> None:
    """Create a per-workspace folder the browser user can write to; its parent stays owned by the manager."""
    path.mkdir(parents=True, exist_ok=True)
    _chown(path, browser_user)


def _link_cache(link: Path, target: Path, browser_user: str | None) -> None:
    moved = False
    if link.is_symlink():
        if os.readlink(link) != str(target):
            link.unlink()
    elif link.is_dir():
        # 旧版本的缓存还在账号目录里：搬过去，不用重新下载。中途断了，下次启动会从头再搬。
        shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(link, target)
        moved = True
    # 只把最里层交给浏览器用户；上级归 root，浏览器就不能把目录换成指向别处的链接。
    target.mkdir(parents=True, exist_ok=True)
    _chown(target, browser_user, recursive=moved)
    if not link.is_symlink():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
        _chown(link, browser_user)


def relocate_caches(user_data_dir: Path, env_id: str, browser_user: str | None) -> None:
    """Must run while the browser is stopped. Also repairs links after /cache was wiped or never restored."""
    for rel in CACHE_DIRS:
        link = user_data_dir / rel
        try:
            _link_cache(link, cache_dir(env_id) / rel, browser_user)
        except OSError as exc:
            cfg.log(f"缓存目录 {rel} 没能移出 {env_id} 的账号目录，继续用原位置: {exc}")
            # 指向不可用位置的链接会让浏览器没有缓存可用，去掉后它会自己建普通目录。
            if link.is_symlink():
                link.unlink(missing_ok=True)


def remove_env_dirs(env_id: str) -> None:
    for path in (cache_dir(env_id), downloads_dir(env_id), uploads_dir(env_id)):
        shutil.rmtree(path, ignore_errors=True)


def prepare_on_boot(profiles: list[dict], browser_user: str | None) -> None:
    """Move every workspace at once, so /profile is clean even for workspaces nobody has started since the upgrade."""
    for prof in profiles:
        relocate_caches(Path(prof["user_data_dir"]), str(prof["id"]), browser_user)
    if not os.path.ismount(cfg.DOWNLOADS_ROOT):
        cfg.log(f"{cfg.DOWNLOADS_ROOT} 没有挂载到宿主机：重建容器会丢失浏览器下载的文件，请在 compose.yaml 里加上挂载")
