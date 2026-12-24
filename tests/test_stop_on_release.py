#!/usr/bin/env python3
"""fp_release_env(stop_browser=true): the browser goes away with the lease, and never under someone else."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "server"
for _p in (str(SERVER_DIR), str(SERVER_DIR / "gateway"), str(REPO_ROOT / "mcp"), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_security_and_concurrency import ClusterTestEnv, _async_test  # noqa: E402

ENV = "env-02"


def _quits_when_asked(env: ClusterTestEnv) -> list[str]:
    """Like Chromium: Browser.close ends the process. Returns the log of requests it received."""
    port = env.mgr.find_profile(ENV)["cdp_port"]
    proc, asked = env.chrome_procs[port], []

    async def respond(_ws: Any, pkt: dict[str, Any]) -> bool:
        if pkt.get("method") != "Browser.close":
            return False
        asked.append("alive" if proc.returncode is None else "gone")
        proc.terminate()
        return True

    env.chromes[port].custom_ws_responder = respond
    return asked


def _running(env: ClusterTestEnv) -> bool:
    rt = env.mgr.runtimes.get(ENV)
    return bool(rt and rt.proc.returncode is None)


@_async_test
async def test_browser_is_only_closed_on_request_and_comes_back_on_claim() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile(ENV, {"agent_enabled": True})
        harness = env.new_harness()
        try:
            await harness.claim_env(ENV)
            await harness.observe(ENV)
            await harness.release_env(ENV)
            assert _running(env), "the operator may still be looking at the window"

            await harness.claim_env(ENV)
            asked = _quits_when_asked(env)
            res = await harness.release_env(ENV, stop_browser=True)
            assert asked == ["alive"], "killing the process would lose sign-ins from the last half minute"
            assert res == {"ok": True, "env_id": ENV, "released": True, "browser_running": False}
            assert not _running(env)
            assert ENV not in env.mgr.exclusive_leases and not harness._leases

            assert (await harness.release_env(ENV, stop_browser=True))["ok"], "stopping twice is harmless"

            await harness.claim_env(ENV)
            await harness.observe(ENV)
            assert _running(env)
        finally:
            await harness.shutdown()


@_async_test
async def test_controlled_tab_believes_it_is_in_front_but_nothing_else_is_emulated() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile(ENV, {"agent_enabled": True})
        harness = env.new_harness()
        sent: list[tuple[str, Any]] = []

        async def record(_ws: Any, pkt: dict[str, Any]) -> bool:
            sent.append((str(pkt.get("method")), pkt.get("params")))
            return False

        try:
            await harness.claim_env(ENV)
            env.chromes[env.mgr.find_profile(ENV)["cdp_port"]].custom_ws_responder = record
            await harness.observe(ENV)
            assert ("Emulation.setFocusEmulationEnabled", {"enabled": True}) in sent
            assert not [m for m, _ in sent if m in ("Target.activateTarget", "Page.bringToFront")]
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness._sessions[ENV].send("Emulation.setTimezoneOverride", {"timezoneId": "UTC"})
            assert exc.value.error_code == "FORBIDDEN_CDP_METHOD"
        finally:
            await harness.shutdown()


@_async_test
async def test_hung_or_already_stopped_browser() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile(ENV, {"agent_enabled": True})
        harness = env.new_harness()
        sys.modules["fp_harness_pkg.lease_mixin"].BROWSER_EXIT_WAIT_SEC = 0.3
        try:
            await harness.claim_env(ENV)
            await harness.release_env(ENV, stop_browser=True)
            assert not _running(env), "a browser that ignores the request is ended by the server"

            await harness.claim_env(ENV)
            await harness.observe(ENV)
            await env.mgr.stop_profile(ENV)
            assert (await harness.release_env(ENV, stop_browser=True))["ok"], "the operator stopped it first"
            assert not _running(env) and not harness._leases
        finally:
            await harness.shutdown()


@_async_test
async def test_stop_works_after_own_lease_expired_but_not_while_others_hold_it() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile(ENV, {"agent_enabled": True})
        first, second = env.new_harness("first"), env.new_harness("second")
        try:
            await first.claim_env(ENV)
            env.mgr.exclusive_leases[ENV]["expires_mono"] = 0
            await second.claim_env(ENV)
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await first.release_env(ENV, stop_browser=True)
            assert exc.value.error_code == "ENV_LEASED"
            assert _running(env)

            env.mgr.exclusive_leases[ENV]["expires_mono"] = 0
            _quits_when_asked(env)
            await second.release_env(ENV, stop_browser=True)
            assert not _running(env)
        finally:
            await first.shutdown()
            await second.shutdown()


@_async_test
async def test_stop_is_refused_while_the_operator_is_taking_over() -> None:
    async with ClusterTestEnv() as env:
        await env.mgr.update_profile(ENV, {"agent_enabled": True})
        harness = env.new_harness()
        try:
            await harness.claim_env(ENV)
            await harness.request_handoff(ENV, reason="2fa_required")
            with pytest.raises(env.harness_mod.HarnessError) as exc:
                await harness.release_env(ENV, stop_browser=True)
            assert exc.value.error_code == "ENV_HANDOFF_PENDING"
            assert _running(env)
            assert (ENV, "exclusive") in harness._leases, "the task continues after the operator is done"
        finally:
            await harness.shutdown()
