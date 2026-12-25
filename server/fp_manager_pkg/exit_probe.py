"""Exit-IP lookup: running workspaces use their own relay, stopped ones a short-lived relay (or go direct)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import secrets
import time
from typing import Any
import urllib.request
import zoneinfo

from . import config as cfg
from . import singbox_relay

# ip-api 免费档只提供 HTTP；查询经由环境自己的出口发出，对方看到的就是要展示的那个 IP。
GEO_URL = "http://ip-api.com/json/?fields=status,message,country,countryCode,city,timezone,isp,query&lang=zh-CN"
IP_ONLY_URLS = ("http://api.ipify.org/", "http://checkip.amazonaws.com/")

OK_TTL_SEC = 600.0
ERROR_TTL_SEC = 60.0
# 停着的环境每查一次都要临时起一个代理进程，所以查得慢一些，同时进行的数量也有上限。
IDLE_OK_TTL_SEC = 1800.0
IDLE_ERROR_TTL_SEC = 300.0
IDLE_CONCURRENCY = 3


def _fetch(opener: urllib.request.OpenerDirector, url: str, timeout: float) -> tuple[str, int]:
    t0 = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0", "Connection": "close"})
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(16384).decode("utf-8", "replace").strip()
    return raw, max(1, round((time.monotonic() - t0) * 1000))


def probe_exit_info(relay_port: int | None, timeout: float = 9.0) -> dict:
    """Blocking lookup. `relay_port=None` means the workspace has no proxy and goes out directly."""
    proxies: dict[str, str] = {}
    if relay_port is not None:
        local = f"http://127.0.0.1:{int(relay_port)}"
        proxies = {"http": local, "https": local}
    # 显式传 ProxyHandler（哪怕是空的），避免误用容器环境变量里的代理。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    deadline = time.monotonic() + max(1.0, float(timeout))
    last_err = "连接超时或无响应"

    try:
        raw, elapsed = _fetch(opener, GEO_URL, max(0.5, timeout * 0.5))
        data = json.loads(raw)
        ip_val = str(data.get("query") or "").strip()
        if data.get("status") == "success" and ip_val:
            return {
                "ip": ip_val,
                "country": str(data.get("country") or ""),
                "country_code": str(data.get("countryCode") or ""),
                "city": str(data.get("city") or ""),
                "isp": str(data.get("isp") or ""),
                "timezone": str(data.get("timezone") or ""),
                "latency_ms": elapsed,
            }
        last_err = str(data.get("message") or "归属地接口返回异常")
    except Exception as exc:
        last_err = str(exc) or type(exc).__name__

    # 归属地接口不可用时至少给出 IP，不让整列变成“失败”。
    for url in IP_ONLY_URLS:
        rem = deadline - time.monotonic()
        if rem <= 0.3:
            break
        try:
            raw, elapsed = _fetch(opener, url, min(rem, 3.0))
            ip_val = raw.splitlines()[0].strip() if raw else ""
            if ip_val and len(ip_val) <= 45:
                return {
                    "ip": ip_val,
                    "country": "",
                    "country_code": "",
                    "city": "",
                    "isp": "",
                    "timezone": "",
                    "latency_ms": elapsed,
                }
        except Exception as exc:
            last_err = str(exc) or type(exc).__name__
    raise ConnectionError(last_err)


def timezones_equivalent(tz_a: str, tz_b: str) -> bool | None:
    """Same UTC offset in both winter and summer. None when it cannot be determined."""
    a, b = (tz_a or "").strip(), (tz_b or "").strip()
    if not a or not b:
        return None
    if a == b:
        return True
    try:
        za, zb = zoneinfo.ZoneInfo(a), zoneinfo.ZoneInfo(b)
    except Exception:
        return None
    year = datetime.now(timezone.utc).year
    for month in (1, 7):
        moment = datetime(year, month, 1, 12, tzinfo=timezone.utc)
        if moment.astimezone(za).utcoffset() != moment.astimezone(zb).utcoffset():
            return False
    return True


class IdleExit:
    """停着的环境最近一次的出口检测结果。字段名与 ProfileRuntime 相同，判旧和展示共用一套代码。"""

    def __init__(self, proxy: str) -> None:
        self.launched_proxy = proxy
        self.launched_timezone = ""
        self.exit_info: dict | None = None
        self.exit_error = ""
        self.exit_proxy: str | None = None
        self.exit_checked_at = ""
        self.exit_checked_mono = 0.0
        self.exit_task: asyncio.Task | None = None


class ExitInfoMixin:
    """Caches exits: on the ProfileRuntime while a workspace runs, in `idle_exits` while it is stopped."""

    def _init_exit_state(self) -> None:
        self.idle_exits: dict[str, IdleExit] = {}
        self._idle_exit_slots = asyncio.Semaphore(IDLE_CONCURRENCY)

    def _running_runtime(self, env_id: str) -> Any:
        rt = self.runtimes.get(env_id)
        return rt if rt is not None and rt.proc.returncode is None else None

    def _idle_exit(self, prof: dict) -> IdleExit:
        proxy = (prof.get("proxy") or "").strip()
        cur = self.idle_exits.get(prof["id"])
        if cur is None or cur.launched_proxy != proxy:
            # 换了代理就从头来，正在跑的旧查询写进旧对象，不会污染新结果。
            cur = self.idle_exits[prof["id"]] = IdleExit(proxy)
        cur.launched_timezone = str(prof.get("timezone") or "")
        return cur

    async def _probe_idle(self, proxy_url: str) -> dict:
        """不启动浏览器查出口。用随机的临时端口，不占环境自己的代理端口，和同时启动互不影响。"""
        async with self._idle_exit_slots:
            if not proxy_url:
                return await asyncio.to_thread(probe_exit_info, None, 8.0)
            relay = singbox_relay.SingBoxRelay(
                singbox_relay._allocate_ephemeral_loopback_port(),
                proxy_url,
                config_path=cfg.SINGBOX_TMP_DIR / f"fp-sb-exit-{secrets.token_hex(8)}.json",
            )
            try:
                await relay.start()
                return await asyncio.to_thread(probe_exit_info, relay.listen_port, 8.0)
            finally:
                await relay.stop()

    @staticmethod
    def _exit_cache_current(rt: Any) -> bool:
        """Cached result belongs to the proxy node currently in use."""
        return bool(rt.exit_checked_mono and rt.exit_proxy == rt.launched_proxy)

    def _ensure_exit_probe(self, env_id: str, rt: Any) -> asyncio.Task | None:
        """Start (or join) an exit lookup. `rt` is a ProfileRuntime or, for a stopped workspace, an IdleExit."""
        if rt.exit_task is not None and not rt.exit_task.done():
            return rt.exit_task
        if self.shutting_down:
            return None
        if not isinstance(rt, IdleExit):
            if rt.proc.returncode is not None or (rt.relay is not None and not rt.relay.is_alive()):
                return None
        rt.exit_task = asyncio.create_task(self._run_exit_probe(env_id, rt))
        return rt.exit_task

    async def _run_exit_probe(self, env_id: str, rt: Any) -> None:
        proxy_used = rt.launched_proxy
        info: dict | None = None
        err = ""
        try:
            if isinstance(rt, IdleExit):
                info = await self._probe_idle(proxy_used)
            else:
                info = await asyncio.to_thread(
                    probe_exit_info, rt.relay.listen_port if rt.relay is not None else None, 8.0
                )
        except Exception as exc:
            err = str(exc) or type(exc).__name__
        if rt.launched_proxy != proxy_used:
            # 查询期间切换了节点，这个结果属于旧节点，丢弃后由下一次轮询重查。
            return
        rt.exit_info = info
        rt.exit_error = err
        rt.exit_proxy = proxy_used
        rt.exit_checked_at = cfg.utc_now_iso()
        rt.exit_checked_mono = time.monotonic()
        if err:
            cfg.log(f"工作区 {env_id} 出口 IP 查询失败: {err}")

    def refresh_stale_exit_info(self) -> None:
        """Kick off background lookups for workspaces whose cached exit is missing or old."""
        now_mono = time.monotonic()
        profiles = {p["id"]: p for p in self.state.get("profiles", [])}
        for env_id in self.idle_exits.keys() - profiles.keys():
            del self.idle_exits[env_id]
        for env_id, prof in profiles.items():
            rt = self._running_runtime(env_id)
            ok_ttl, error_ttl = OK_TTL_SEC, ERROR_TTL_SEC
            if rt is None:
                rt, ok_ttl, error_ttl = self._idle_exit(prof), IDLE_OK_TTL_SEC, IDLE_ERROR_TTL_SEC
            if self._exit_cache_current(rt):
                if now_mono - rt.exit_checked_mono < (error_ttl if rt.exit_error else ok_ttl):
                    continue
            self._ensure_exit_probe(env_id, rt)

    async def check_exit(self, env_id: str) -> dict:
        """Force a lookup now and wait for the result. Works whether or not the browser is running."""
        async with self.state_lock:
            prof = self.find_profile(env_id)
            if not prof:
                raise KeyError(f"工作区 '{env_id}' 不存在")
            rt = self._running_runtime(env_id) or self._idle_exit(prof)
        task = self._ensure_exit_probe(env_id, rt)
        if task is None:
            raise ValueError("代理进程异常，无法查询出口 IP")
        await task
        return self._public_exit(rt)

    def public_exit_of(self, prof: dict) -> dict:
        """Exit shown in the console, whether or not the browser is running."""
        return self._public_exit(self._running_runtime(prof["id"]) or self._idle_exit(prof))

    def _public_exit(self, rt: Any) -> dict:
        checking = rt.exit_task is not None and not rt.exit_task.done()
        out: dict = {"state": "checking" if checking else "idle", "checking": checking, "error": "", "checked_at": ""}
        if not self._exit_cache_current(rt):
            return out
        out["checked_at"] = rt.exit_checked_at
        if rt.exit_info is None:
            out["state"] = "error"
            out["error"] = rt.exit_error or "未知错误"
            return out
        out.update(rt.exit_info)
        out["state"] = "ok"
        out["timezone_match"] = timezones_equivalent(rt.launched_timezone, rt.exit_info["timezone"])
        return out
