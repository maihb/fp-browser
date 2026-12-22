"""Remembers which workspaces are running, so a container restart brings the same ones back."""

from __future__ import annotations

import json
from pathlib import Path

from . import config as cfg


class SessionResumeMixin:
    """Persists the running set in `running.json`, separate from profiles.json (runtime state, not configuration)."""

    def _init_resume_state(self) -> None:
        self._resume_pending: set[str] = set()
        self._running_saved: list[str] | None = None

    @staticmethod
    def _running_file() -> Path:
        return cfg.MANAGER_DIR / "running.json"

    def remember_running(self) -> None:
        # 关闭容器时会逐个停掉浏览器，那不是用户想停，记录要保持关闭前的样子。
        if self.shutting_down:
            return
        ids = {eid for eid, rt in self.runtimes.items() if rt.proc.returncode is None}
        cur = sorted(ids | self._resume_pending)
        if cur == self._running_saved:
            return
        try:
            cfg._atomic_write_json(self._running_file(), {"running": cur})
            self._running_saved = cur
        except OSError as exc:
            cfg.log(f"记录运行中的工作区失败: {exc}")

    def take_startup_ids(self) -> list[str]:
        """Workspaces to launch on boot: marked auto_start, or running when the container went down."""
        previous: set[str] = set()
        try:
            data = json.loads(self._running_file().read_text(encoding="utf-8"))
            previous = {str(eid) for eid in data.get("running", [])}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            cfg.log(f"读取上次运行的工作区失败，仅按自动启动处理: {exc}")
        ids = [p["id"] for p in self.state.get("profiles", []) if p.get("auto_start") or p["id"] in previous]
        # 逐个启动期间如果再次中断，还没轮到的也不能从记录里丢掉。
        self._resume_pending = set(ids)
        return ids

    async def launch_startup_profiles(self) -> None:
        for env_id in self.take_startup_ids():
            if self.shutting_down:
                return
            try:
                await self.start_profile(env_id, focus_window=(env_id == self.state.get("agent_active_id")))
            except Exception as exc:
                cfg.log(f"自动启动工作区 {env_id} 失败: {exc}")
            finally:
                if not self.shutting_down:
                    self._resume_pending.discard(env_id)
                    self.remember_running()
