#!/usr/bin/env python3
"""/profile holds only what must be backed up; caches and downloads live on separate mounts."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fp_manager_pkg import storage_layout  # noqa: E402
from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _assert_linked(user_dir: Path, cache: Path) -> None:
    for rel in storage_layout.CACHE_DIRS:
        assert os.readlink(user_dir / rel) == str(cache / rel), rel
        assert (user_dir / rel).is_dir(), f"{rel} must point at a usable folder"


@_async_test
async def test_old_caches_move_out_and_account_data_stays() -> None:
    async with ClusterTestEnv() as env:
        user_dir = Path(env.mgr.find_profile("env-02")["user_data_dir"])
        cache = env.tmp_dir / "cache/env-02"
        _write(user_dir / "Default/Cache/Cache_Data/f1", "cached")
        _write(user_dir / "Default/Service Worker/Database/f2", "worker")
        _write(user_dir / "Default/Cookies", "login")
        _write(user_dir / "Default/IndexedDB/site/db", "site data")
        _write(cache / "Default/Cache/leftover", "half-moved earlier")

        await env.mgr.start_profile("env-02", focus_window=False)
        _assert_linked(user_dir, cache)
        assert (cache / "Default/Cache/Cache_Data/f1").read_text() == "cached"
        assert (cache / "Default/Service Worker/Database/f2").read_text() == "worker"
        assert not (cache / "Default/Cache/leftover").exists()
        for rel, text in (("Default/Cookies", "login"), ("Default/IndexedDB/site/db", "site data")):
            assert (user_dir / rel).read_text() == text and not (user_dir / rel).is_symlink()

        await env.mgr.restart_profile("env-02")
        assert (cache / "Default/Cache/Cache_Data/f1").read_text() == "cached", "restart must keep the cache"


@_async_test
async def test_profile_restored_without_cache_still_starts() -> None:
    """A backup of /profile alone carries links into a /cache that no longer exists, or that used another path."""
    async with ClusterTestEnv() as env:
        user_dir = Path(env.mgr.find_profile("env-02")["user_data_dir"])
        cache = env.tmp_dir / "cache/env-02"
        await env.mgr.start_profile("env-02", focus_window=False)
        await env.mgr.stop_profile("env-02")
        shutil.rmtree(env.tmp_dir / "cache")
        (user_dir / "Default/Cache").unlink()
        (user_dir / "Default/Cache").symlink_to("/nonexistent/old/place")

        await env.mgr.start_profile("env-02", focus_window=False)
        _assert_linked(user_dir, cache)


@_async_test
async def test_unusable_cache_mount_does_not_block_startup() -> None:
    async with ClusterTestEnv() as env:
        user_dir = Path(env.mgr.find_profile("env-02")["user_data_dir"])
        _write(user_dir / "Default/Cache/f1", "cached")
        (env.tmp_dir / "cache").write_text("not a folder", encoding="utf-8")
        await env.mgr.start_profile("env-02", focus_window=False)
        assert (user_dir / "Default/Cache/f1").read_text() == "cached"
        assert not any((user_dir / rel).is_symlink() for rel in storage_layout.CACHE_DIRS)


@_async_test
async def test_deleting_a_workspace_removes_its_cache_and_downloads() -> None:
    async with ClusterTestEnv() as env:
        for env_id in ("env-02", "env-03"):
            await env.mgr.start_profile(env_id, focus_window=False)
            _write(env.tmp_dir / "downloads" / env_id / "a.txt")
        await env.mgr.delete_profile("env-02")
        for root in ("cache", "downloads"):
            assert not (env.tmp_dir / root / "env-02").exists()
            assert (env.tmp_dir / root / "env-03").is_dir()


def test_compose_mounts_every_root_and_keeps_them_out_of_the_image() -> None:
    volumes = yaml.safe_load((SERVER_DIR / "compose.yaml").read_text(encoding="utf-8"))["services"]["fp-browser"]["volumes"]
    assert volumes == ["./profile:/profile", "./downloads:/downloads", "./cache:/cache"]
    ignored = (SERVER_DIR / ".dockerignore").read_text(encoding="utf-8").split()
    assert {"profile/", "downloads/", "cache/"} <= set(ignored)


def test_boot_cleans_every_workspace_and_reports_missing_download_mount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    logs: list[str] = []
    monkeypatch.setattr(storage_layout.cfg, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(storage_layout.cfg, "DOWNLOADS_ROOT", tmp_path)
    monkeypatch.setattr(storage_layout.cfg, "log", logs.append)
    # env-01 的账号目录就是 /profile 本身，其他环境在它下面。
    profiles = [{"id": "env-01", "user_data_dir": str(tmp_path / "profile")},
                {"id": "b", "user_data_dir": str(tmp_path / "profile/_fp_manager/envs/b")}]
    for prof in profiles:
        _write(Path(prof["user_data_dir"]) / "Default/Cache/f", prof["id"])
        _write(Path(prof["user_data_dir"]) / "Default/Cookies", "login")

    storage_layout.prepare_on_boot(profiles, None)
    for prof in profiles:
        _assert_linked(Path(prof["user_data_dir"]), tmp_path / "cache" / prof["id"])
        assert (tmp_path / "cache" / prof["id"] / "Default/Cache/f").read_text() == prof["id"]
    left = [p.name for p in (tmp_path / "profile").rglob("*") if p.is_file() and not p.is_symlink() and "Cache" not in p.parts]
    assert left == ["Cookies", "Cookies"]
    assert len(logs) == 1 and "没有挂载" in logs[0]
