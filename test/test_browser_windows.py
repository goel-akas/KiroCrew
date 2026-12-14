"""Chat windows: each chat browses in a window of its own, many chats at once.

Pinned here, without a browser: every chat window has its own daemon owner and
helper worker (``HarnessSupervisor.call(owner=)``), and calls of two windows run at
the same time while one window's calls stay one at a time; a new tab is opened by
the relay in the window's context, never by the daemon; the window cap waits and
then answers ``browser_busy`` with what frees a slot; a closed or idle window frees
everything it held; a parent chat lists its sub-agents' tabs but cannot drive them.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import supervisor, windows
from kiro_crew.browser_harness.supervisor import BrowserRestarted, HarnessSupervisor
from kiro_crew.dashboard.handlers import browser_live, browser_ops, browser_windows
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh() -> Any:
    hub_mod.reset_live_hub()
    windows._reset_for_tests()
    yield
    hub_mod.reset_live_hub()
    windows._reset_for_tests()


# ── owners ──


async def test_each_chat_window_has_its_own_owner_that_names_no_chat() -> None:
    a, b = windows.owner_for("dashboard_chat-a"), windows.owner_for("cron_job-1")
    assert a != b and a.startswith(windows.OWNER_PREFIX) and b.startswith(windows.OWNER_PREFIX)
    assert "chat" not in a and "cron" not in b
    assert windows.owner_for("dashboard_chat-a") == a
    assert windows.owner_for("") == ""


async def test_the_window_settings_are_held_to_their_range() -> None:
    from kiro_crew.config.sections_browser import BrowserWindowsConfig

    assert BrowserWindowsConfig.from_raw(None) == BrowserWindowsConfig(4, 15)
    assert BrowserWindowsConfig.from_raw({"max_open": 0, "idle_minutes": 99999}) == (
        BrowserWindowsConfig(1, 24 * 60)
    )
    assert BrowserWindowsConfig.from_raw({"max_open": "x", "idle_minutes": True}) == (
        BrowserWindowsConfig(4, 15)
    )


# ── per-owner workers in the supervisor ──


class _Proc:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdin: Any = None


def _supervisor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    sup = HarnessSupervisor(tmp_path)
    relay = SimpleNamespace(url="http://127.0.0.1:1/s", closed=False)
    handle = supervisor.HarnessHandle(
        choice=SimpleNamespace(kind="kiro_chromium"),  # type: ignore[arg-type]
        relay=relay,  # type: ignore[arg-type]
        daemon=None,
        worker=None,
        browser=None,
    )
    sup._handle = handle
    seen: dict[str, Any] = {"started": [], "stopped": [], "parked": {}, "gate": asyncio.Event()}

    async def _ensure() -> Any:
        return handle

    async def _start_worker(_handle: Any, owner: str = "") -> Any:
        proc = _Proc()
        proc.owner = owner  # type: ignore[attr-defined]
        seen["started"].append(owner)
        return proc

    async def _request(proc: Any, body: dict[str, Any], _timeout: float) -> dict[str, Any]:
        owner = proc.owner
        if owner in seen["parked"]:
            seen["parked"][owner].set()
            await await_until(seen["gate"], what="release the parked worker")
        return {"id": body["id"], "ok": True, "result": owner}

    async def _stop(proc: Any) -> None:
        if proc is not None:
            seen["stopped"].append(proc.owner)
            proc.returncode = 0

    async def _allowed(*_a: Any, **_k: Any) -> bool:
        return False

    sup.ensure = _ensure  # type: ignore[method-assign]
    sup._start_worker = _start_worker  # type: ignore[method-assign]
    monkeypatch.setattr(supervisor, "_worker_request", _request)
    monkeypatch.setattr(supervisor, "_stop_process", _stop)
    monkeypatch.setattr(supervisor.browse_governance, "browse_denied_async", _allowed)
    return sup, seen


async def test_two_windows_run_their_helpers_at_once_on_their_own_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    seen["parked"]["kc-a"] = asyncio.Event()
    first = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await await_until(seen["parked"]["kc-a"], what="window A's helper parks")
    # Window B's helper runs to the end while A's is still in its worker.
    assert await sup.owner_call("kc-b")("page_info") == "kc-b"
    assert not first.done()
    seen["gate"].set()
    assert await first == "kc-a"
    assert seen["started"] == ["kc-a", "kc-b"]
    assert set(sup._handle.workers) == {"kc-a", "kc-b"} and sup._handle.worker is None


async def test_one_window_runs_its_helpers_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    seen["parked"]["kc-a"] = asyncio.Event()
    first = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await await_until(seen["parked"]["kc-a"], what="the first helper parks")
    del seen["parked"]["kc-a"]
    second = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await until_parked(sup._owner_locks["kc-a"], describe=lambda: "the second waits its turn")
    seen["gate"].set()
    assert await asyncio.gather(first, second) == ["kc-a", "kc-a"]
    assert seen["started"] == ["kc-a"], "one worker per window"


async def test_a_closed_window_s_worker_is_stopped_and_a_restart_stops_them_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    await sup.call("page_info", owner="kc-a")
    await sup.call("page_info", owner="kc-b")
    await sup.release_owner("kc-a")
    assert seen["stopped"] == ["kc-a"] and set(sup._handle.workers) == {"kc-b"}
    assert "kc-a" not in sup._owner_locks
    await sup.release_owner("kc-never")  # nothing to stop
    assert seen["stopped"] == ["kc-a"]


async def test_a_window_s_worker_is_started_as_that_window_s_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup = HarnessSupervisor(tmp_path)
    spawned: list[dict[str, str]] = []

    async def _spawn(_argv: Any, *, env: dict[str, str], pipes: bool) -> Any:
        spawned.append(env)
        raise RuntimeError("stop here")

    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda _home: SimpleNamespace(python=Path("/venv/bin/python")),
    )
    monkeypatch.setattr(sup, "_daemon_env", lambda _url: {"BH_OWNER": "kirocrew"})
    monkeypatch.setattr(sup, "_spawn_venv_python", _spawn)
    handle = SimpleNamespace(relay=SimpleNamespace(url="http://127.0.0.1:1/s"))
    for owner in ("kc-a", ""):
        with pytest.raises(RuntimeError):
            await sup._start_worker(handle, owner)  # type: ignore[arg-type]
    assert [e["BH_OWNER"] for e in spawned] == ["kc-a", "kirocrew"]


# ── the window call ──


async def _open_gate() -> None:
    """The caller's ceiling, allowing: ``caller_checked_call`` passes the real one."""


class _Relay:
    def __init__(self) -> None:
        self.opened: list[str] = []
        self.tags: list[str] = []
        self.closed = False

    async def open_agent_tab(self, context: str = "", tag: str = "") -> str:
        self.opened.append(context)
        self.tags.append(tag)
        return f"T{len(self.opened)}"

    def agent_targets(self) -> list[str]:
        return [f"T{n}" for n in range(1, len(self.opened) + 1)]


class _Sup:
    def __init__(self) -> None:
        self.relay = _Relay()
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, helper: str, **kwargs: Any) -> Any:
        self.calls.append(("", helper, kwargs))
        return None

    def owner_call(self, owner: str) -> Any:
        async def call(helper: str, **kwargs: Any) -> Any:
            self.calls.append((owner, helper, kwargs))
            return None

        return call


async def test_a_window_s_new_tab_opens_through_the_relay_in_its_context_and_window() -> None:
    sup = _Sup()
    hub = hub_mod.get_live_hub()
    hub.bind_context("chat-a", "CTX-a", sup.relay)
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    assert await call("new_tab", url="https://example.com/") == "T1"
    owner = windows.owner_for("chat-a")
    assert sup.relay.opened == ["CTX-a"]
    assert sup.calls == [
        (owner, "switch_tab", {"target": "T1", "activate": False, "relay": sup.relay}),
        (owner, "goto", {"url": "https://example.com/", "relay": sup.relay}),
    ]
    # No helper of the window ever reaches the gateway's own worker.
    assert all(o == owner for o, _h, _k in sup.calls)


async def test_a_new_tab_after_a_browser_restart_is_refused_before_it_opens() -> None:
    sup = _Sup()
    hub = hub_mod.get_live_hub()
    hub.bind_context("chat-a", "CTX-a", _Relay())  # bound on the browser before the restart
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    with pytest.raises(BrowserRestarted):
        await call("new_tab", url="about:blank")
    assert sup.relay.opened == [] and sup.calls == []


async def test_a_new_tab_keeps_the_pin_of_the_browser_its_gate_judged() -> None:
    sup = _Sup()
    call = browser_windows.window_call(sup, "chat-a", hub_mod.get_live_hub(), tag="dashboard:x")
    # The gate judged this browser's mapped names: every helper of the open carries it.
    assert await call("new_tab", url="https://example.com/", relay=sup.relay) == "T1"
    assert [k.get("relay") for _o, _h, k in sup.calls] == [sup.relay, sup.relay]
    # The gate judged a browser that has since restarted: nothing opens on the new one.
    stale = browser_windows.window_call(sup, "chat-b", hub_mod.get_live_hub())
    with pytest.raises(BrowserRestarted):
        await stale("new_tab", url="https://example.com/", relay=_Relay())
    assert sup.relay.opened == [""]


async def test_the_relay_refuses_a_tab_the_daemon_would_open_for_a_fresh_window() -> None:
    # Covered on the wire in test_browser_harness_relay; here, the bind's answer to it:
    # a fresh window has no current tab, so the chat opens its own rather than fail.
    class _Fresh(_Sup):
        def owner_call(self, owner: str) -> Any:
            async def call(helper: str, **kwargs: Any) -> Any:
                self.calls.append((owner, helper, kwargs))
                if helper == "current_tab":
                    raise browser_ops.HelperError("Target.createTarget: refused")
                return None

            return call

    sup = _Fresh()
    hub = hub_mod.get_live_hub()
    assert await browser_ops._bind_target(hub, "chat-a", sup) == "T1"
    assert hub.target_of("chat-a") == "T1" and sup.relay.opened == [""]


# ── the cap ──


async def test_past_the_cap_an_op_waits_for_a_window_to_close_then_is_admitted() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    far = loop.time() + 60
    assert await windows.admit("a", relay, far, 2) is None
    assert await windows.admit("b", relay, far, 2) is None
    third = asyncio.ensure_future(windows.admit("c", relay, far, 2))
    await async_wait_until(lambda: bool(windows._WAITERS), describe=lambda: "the third waits")
    assert not third.done()
    windows.closed("a")
    assert await await_until(third, what="the third is admitted") is None
    assert windows.open_keys(relay) == ["b", "c"]
    # A window already open is admitted at once, cap or not.
    assert await windows.admit("b", relay, loop.time(), 2) is None


async def test_past_the_deadline_the_cap_answers_browser_busy_with_what_frees_a_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    monkeypatch.setattr(windows, "limits", lambda: (1, 900.0))
    assert await browser_windows.enter("a", sup) is None
    browser_windows.leave("a")
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.01)  # flake-ok: the slot is never freed
    busy = await browser_windows.enter("b", sup)
    assert busy == {
        "ok": False,
        "code": "browser_busy",
        "error": windows.FULL_TEXT.format(n=1),
    }
    assert "browser.windows.max_open" in busy["error"]
    # A refused op has no ``leave``, so it left no idle timeout behind.
    assert "b" not in browser_windows._IDLE_S


async def test_a_window_of_a_browser_that_went_away_no_longer_counts() -> None:
    old, new = _Relay(), _Relay()
    loop = asyncio.get_running_loop()
    assert await windows.admit("a", old, loop.time() + 60, 1) is None
    assert await windows.admit("b", new, loop.time(), 1) is None
    assert windows.open_keys(new) == ["b"]


async def test_a_waiter_from_before_a_restart_keeps_the_new_browsers_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    old, new = sup.relay, _Relay()
    monkeypatch.setattr(windows, "limits", lambda: (1, 900.0))
    assert await browser_windows.enter("a", sup) is None
    browser_windows.leave("a", old)
    # B waits for A's slot on the old browser.
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.3)  # flake-ok: B is refused, never freed
    waiter = asyncio.ensure_future(browser_windows.enter("b", sup))
    await until_parked_on_waiters()
    # The browser restarts; C enters on the new one, which frees A's stale slot.
    sup.relay = new
    assert await windows.admit("c", new, asyncio.get_running_loop().time(), 1) is None
    # B judges against the new browser: C's window stays, and B stays out.
    busy = await asyncio.wait_for(waiter, 10)
    assert busy is not None and busy["code"] == "browser_busy"
    assert windows.open_keys(new) == ["c"]


async def until_parked_on_waiters() -> None:
    """Until an admit waits for a slot (it parks on a future in ``windows._WAITERS``)."""
    await async_wait_until(lambda: bool(windows._WAITERS), describe=lambda: "no waiter")


async def test_a_window_admitted_before_the_browser_was_up_is_kept_on_it() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    assert await windows.admit("early", None, loop.time(), 2) is None
    # Its op started the browser: the window is recorded there, so it counts.
    windows.touch("early", relay)
    assert await windows.admit("b", relay, loop.time(), 2) is None
    assert windows.open_keys(relay) == ["early", "b"]
    # One the op never touched is recorded on the browser the next admit sees.
    windows._reset_for_tests()
    assert await windows.admit("early", None, loop.time(), 2) is None
    assert await windows.admit("b", relay, loop.time(), 2) is None
    assert windows.open_keys(relay) == ["early", "b"]


async def test_two_windows_admitted_before_the_browser_was_up_both_count() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    # Two chats start before the browser is up: neither drops the other.
    assert await windows.admit("a", None, loop.time(), 2) is None
    assert await windows.admit("b", None, loop.time(), 2) is None
    assert await windows.admit("c", None, loop.time(), 2) == 2
    windows.touch("a", relay)
    windows.touch("b", relay)
    assert windows.open_keys(relay) == ["a", "b"]


async def test_an_op_whose_window_closed_while_it_waited_is_admitted_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    monkeypatch.setattr(windows, "limits", lambda: (2, 900.0))
    assert await browser_windows.enter("a", sup) is None
    second = asyncio.ensure_future(browser_windows.enter("a", sup))
    await until_parked(windows.window_lock("a"))
    windows.closed("a")  # a close took the window while the second op waited
    browser_windows.leave("a", sup.relay)
    assert await await_until(second, what="the second op") is None
    assert windows.is_open("a", sup.relay)
    browser_windows.leave("a", sup.relay)


def _run_state(running: dict[str, str]) -> Any:
    """Sub-agent runs in flight: run id -> the conversation it runs on ('' for its own)."""
    infos = [SimpleNamespace(id=i, conversation_key=c, done=False) for i, c in running.items()]
    return SimpleNamespace(subagents=SimpleNamespace(running=infos))


def test_the_run_double_has_the_managers_shape() -> None:
    from kiro_crew.subagent_parts.manager import SubagentManager

    # The manager's ``running`` is a list-valued property, as ``_run_state`` builds it.
    assert isinstance(inspect.getattr_static(SubagentManager, "running"), property)
    assert callable(getattr(SubagentManager, "get", None))


async def test_an_ended_sub_agent_or_cron_run_frees_its_window_at_the_next_admit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (10, 900.0))
    key = browser_ops.live_session_key
    running_cron = frozenset({key("cron:job-live")})
    monkeypatch.setattr(browser_windows, "_running_cron_keys", lambda: running_cron)
    sup = _Sup()
    loop = asyncio.get_running_loop()
    kept = [
        key("subagent:s-live"),
        key("subagent:s-old"),  # a continuation in flight runs on the run it continues
        key("cron:job-live"),
        key("cron:job-live:run-7"),  # a cron run on a session of its own
        key("cron:job-live:helper"),  # an agent-sequence step
        key("cron:" + "x" * 300),  # shortened by the fold: never matched, left to idle
    ]
    ended = [key("subagent:s-done"), key("subagent:s-gone"), key("cron:job-done")]
    for k in kept + ended:
        assert await windows.admit(k, sup.relay, loop.time(), 10) is None
    state = _run_state({"s-live": "", "s-cont": "subagent:s-old"})
    # A person's chat is admitted at once: the ended runs' slots are free.
    assert await browser_windows.enter("chat-a", sup, state) is None
    browser_windows.leave("chat-a", sup.relay)
    assert sorted(shut) == sorted(ended)
    assert windows.open_keys(sup.relay) == [*kept, "chat-a"]


async def test_no_run_window_is_reaped_when_the_runs_cannot_be_read() -> None:
    sup = _Sup()
    loop = asyncio.get_running_loop()
    k = browser_ops.live_session_key("subagent:s-any")
    assert await windows.admit(k, sup.relay, loop.time(), 4) is None
    assert await browser_windows.reap_ended(None, sup.relay) == []
    assert windows.is_open(k, sup.relay)


async def test_a_run_window_in_use_is_not_reaped() -> None:
    sup = _Sup()
    loop = asyncio.get_running_loop()
    k = browser_ops.live_session_key("subagent:s-gone")
    assert await windows.admit(k, sup.relay, loop.time(), 4) is None
    lock = windows.window_lock(k)
    await lock.acquire()
    try:
        assert await browser_windows.reap_ended(_run_state({}), sup.relay) == []
    finally:
        lock.release()
    assert windows.is_open(k, sup.relay)


# ── closing ──


async def test_a_closed_window_frees_its_tabs_context_worker_and_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = MagicMock()
    closed: list[Any] = []

    async def _close(targets: Any = None) -> None:
        closed.append(set(targets))

    async def _dispose(key: str) -> None:
        closed.append(("dispose", key))

    relay.close_agent_targets = _close
    relay.dispose_session_context = _dispose
    relay.agent_targets.return_value = ["T1"]
    relay.opener_of.return_value = ""
    released: list[str] = []

    async def _release(owner: str) -> None:
        released.append(owner)

    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(
        browser_windows, "running_supervisor", lambda: SimpleNamespace(release_owner=_release)
    )
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    await browser_windows.close_window("chat-a")
    assert closed == [{"T1"}, ("dispose", "chat-a")]
    assert released == [windows.owner_for("chat-a")]
    assert windows.open_keys(relay) == []


def _closing_relay(monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event) -> MagicMock:
    """A relay whose tab close waits on *gate*, so a test can act mid-close."""
    relay = MagicMock()
    started = asyncio.Event()

    async def _close(targets: Any = None) -> None:
        started.set()
        await asyncio.wait_for(gate.wait(), 10)

    async def _dispose(_key: str) -> None:
        return None

    relay.close_agent_targets = _close
    relay.dispose_session_context = _dispose
    relay.agent_targets.return_value = ["T1"]
    relay.opener_of.return_value = ""
    relay.closed = False
    relay.started = started
    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(browser_windows, "running_supervisor", lambda: None)
    return relay


async def test_a_claim_that_lands_while_its_window_closes_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    relay = _closing_relay(monkeypatch, gate)
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    close = asyncio.create_task(browser_windows.close_window("chat-a"))
    await await_until(relay.started, what="the tab close")
    claim = asyncio.create_task(hub.claim("chat-a"))
    await until_parked(hub.op_fence("chat-a"))
    gate.set()
    assert await asyncio.wait_for(close, 10) is True
    with pytest.raises(LookupError, match="turn_over"):
        await asyncio.wait_for(claim, 10)
    assert not hub.in_control("chat-a")
    # The next op binds a tab again: a person can take that one.
    hub.bind_target("chat-a", "T2")
    assert await hub.claim("chat-a") is True


async def test_an_idle_close_keeps_a_window_the_person_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    gate.set()
    relay = _closing_relay(monkeypatch, gate)
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    assert await hub.claim("chat-a") is True
    assert await browser_windows.close_window("chat-a", unless_in_control=True) is False
    assert windows.is_open("chat-a", relay) and not relay.started.is_set()


async def test_an_idle_window_closes_and_one_in_use_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.0))
    relay = _Relay()
    loop = asyncio.get_running_loop()
    for key in ("idle", "busy"):
        assert await windows.admit(key, relay, loop.time(), 4) is None
    lock = windows.window_lock("busy")
    await lock.acquire()  # an op of this window is running
    try:
        await browser_windows._close_idle("busy")
        assert shut == [] and windows.is_open("busy", relay)
    finally:
        lock.release()
    await browser_windows._close_idle("idle")
    assert shut == ["idle"] and not windows.is_open("idle", relay)


async def test_the_idle_timer_fires_the_close(monkeypatch: pytest.MonkeyPatch) -> None:
    fired = asyncio.Event()

    async def _on_idle(key: str) -> None:
        assert key == "a"
        fired.set()

    relay = _Relay()
    assert await windows.admit("a", relay, asyncio.get_running_loop().time(), 4) is None
    windows.arm_idle("a", 0.0, _on_idle)
    await await_until(fired, what="the idle close")


# ── what a chat sees ──


async def test_a_parent_lists_its_sub_agents_tabs_and_cannot_drive_them() -> None:
    hub = hub_mod.get_live_hub()
    child_key = browser_ops.live_session_key("subagent:s1")
    hub.bind_target("chat-a", "T-own")
    hub.bind_target(child_key, "T-child")
    hub.bind_target("other", "T-other")
    relay = MagicMock()
    relay.agent_targets.return_value = ["T-own", "T-child", "T-other"]

    async def _send(method: str, _params: Any) -> Any:
        assert method == "Target.getTargets"
        return {
            "targetInfos": [
                {"targetId": t, "url": f"https://{t}.example/", "title": t}
                for t in ("T-own", "T-child", "T-other")
            ]
        }

    relay.send = _send
    state = SimpleNamespace(
        subagents=SimpleNamespace(
            running_agents_for=lambda key: [{"id": "s1"}] if key == "dashboard:chat-a" else []
        )
    )
    listed = await browser_windows.reporting_tabs(state, hub, "dashboard:chat-a", relay)
    assert listed == [
        {
            "target_id": "T-child",
            "url": "https://T-child.example/",
            "title": "T-child",
            "from": "subagent:s1",
        }
    ]
    # Another chat, a cron job say, sees no one's tabs but its own.
    assert await browser_windows.reporting_tabs(state, hub, "cron:job-1", relay) == []
    # A continuation browses on the conversation it continues, not its own run id.
    continued = SimpleNamespace(
        subagents=SimpleNamespace(
            running_agents_for=lambda key: [{"id": "s2"}] if key == "dashboard:chat-a" else [],
            get=lambda run_id: SimpleNamespace(conversation_key="subagent:s1"),
        )
    )
    listed = await browser_windows.reporting_tabs(continued, hub, "dashboard:chat-a", relay)
    assert [(t["target_id"], t["from"]) for t in listed] == [("T-child", "subagent:s2")]

    async def _helper(name: str, **_kw: Any) -> Any:
        if name == "list_tabs":
            return [{"targetId": "T-own", "url": "https://own.example/", "title": "own"}]
        if name == "current_tab":
            return {"targetId": "T-own", "url": "https://own.example/", "title": "own"}
        raise AssertionError(f"{name} must not run")

    ctx = harness_ops.OpContext(
        helper=_helper,
        agent_targets=lambda: ["T-own"],
        reporting_tabs=lambda: browser_windows.reporting_tabs(
            state, hub, "dashboard:chat-a", relay
        ),
    )
    answer = await harness_ops.run_op("tabs", {"action": "list"}, ctx)
    assert [t["target_id"] for t in answer["tabs"]] == ["T-own"]
    assert [t["target_id"] for t in answer["reporting"]] == ["T-child"]
    for action in ("switch", "close"):
        refused = await harness_ops.run_op("tabs", {"action": action, "target_id": "T-child"}, ctx)
        assert refused["code"] == "not_agent_tab"
