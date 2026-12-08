"""A worker's permission gate has to exist and be reachable from outside it (issue #131).

`AgentLoop.run` only consults a permission manager when it was given one
(`devagent/agent/loop.py:381`), so a worker that passes none runs ungated, and
`POST /api/v1/sessions/<id>/approve` has nothing in `perm_registry` to resolve. These tests
drive `Worker.run()` with the loop and the session manager stubbed, and look at the gate from
inside the run and after it.
"""

from __future__ import annotations

import sys
import types
from contextlib import ExitStack
from unittest import mock

from devagent.agent import permissions as perm_registry
from devagent.agent.worker import Worker

SESSION_ID = "worker-session-1"


class _FakeRegistry:
    """Stands in for ToolRegistry; Worker.run assigns get_definitions on the instance."""

    def get_definitions(self) -> list:
        return []

    def get_restricted_definitions(self, names) -> list:
        return []


class _FakeSessionManager:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def new(self, **kwargs) -> str:
        return SESSION_ID

    def get_events(self, session_id: str) -> list:
        return []


def _cfg():
    return types.SimpleNamespace(
        llm=types.SimpleNamespace(model="m", provider="p"),
        agent=types.SimpleNamespace(max_repair_iterations=2),
        github=types.SimpleNamespace(token=""),
    )


def _task():
    return types.SimpleNamespace(
        id="t1", worker_type="implementer", description="do the thing", assigned_session=""
    )


def _agent_tools_stub():
    return types.SimpleNamespace(
        register_agent_tools=lambda *a, **k: None,
        register_orchestration_tools=lambda *a, **k: None,
    )


def _run_worker(loop_cls):
    """Run one Worker with the loop, session manager and model stubbed; return the loop's kwargs."""
    seen: dict = {}

    class _Recording:  # wraps the caller's loop so its constructor kwargs are visible
        def __init__(self, **kwargs) -> None:
            seen.update(kwargs)
            self._inner = loop_cls(**kwargs)

        def run(self, message):
            return self._inner.run(message)

    patchers = [
        ("devagent.session.manager.SessionManager", _FakeSessionManager),
        ("devagent.core.llm.LLMClient", lambda cfg: object()),
        ("devagent.session.budget.TokenBudget", lambda *a, **k: object()),
        ("devagent.session.memory.MemoryBlock", lambda sid: object()),
        ("devagent.tools.registry.build_registry", lambda **k: _FakeRegistry()),
        ("devagent.agent.system_prompt.build_worker_system_prompt", lambda **k: "sys"),
        ("devagent.agent.loop.AgentLoop", _Recording),
        ("devagent.agent.loop.ErrorEvent", type("ErrorEvent", (Exception,), {})),
        ("devagent.agent.loop.FinalAnswerEvent", type("FinalAnswerEvent", (Exception,), {})),
    ]
    with ExitStack() as stack:
        for target, replacement in patchers:
            stack.enter_context(mock.patch(target, replacement))
        stack.enter_context(
            mock.patch.dict(sys.modules, {"devagent.tools.agent_tools": _agent_tools_stub()})
        )
        result = Worker(_task(), _cfg(), "/tmp/project", "coordinator-1").run()
    return result, seen


def test_the_worker_hands_the_loop_a_manager_and_registers_it() -> None:
    seen_registered: dict = {}

    class _Loop:
        def __init__(self, **kwargs) -> None:
            pass

        def run(self, message):
            seen_registered["mgr"] = perm_registry.get(SESSION_ID)
            return iter(())

    result, kwargs = _run_worker(_Loop)

    assert result.success is True, result.error
    manager = kwargs.get("permission_mgr")
    assert manager is not None, "the loop was built without a permission manager"
    assert seen_registered["mgr"] is manager, "the manager was not registered while the worker ran"
    assert perm_registry.get(SESSION_ID) is None, "the manager was left in the registry"


def test_a_worker_with_no_rules_decides_as_it_did_when_the_gate_was_skipped() -> None:
    class _Loop:
        def __init__(self, **kwargs) -> None:
            pass

        def run(self, message):
            return iter(())

    _result, kwargs = _run_worker(_Loop)

    manager = kwargs["permission_mgr"]
    # no rules and interactive=False: an unmatched call is allowed, which is what happened before,
    # when a worker that was given no manager did not gate calls at all
    assert manager.check("write_file", {"path": "a.txt"}) == "allow"


def test_an_ask_rule_now_asks_and_the_gate_is_reachable() -> None:
    from devagent.agent.permissions import parse_rule

    class _Loop:
        def __init__(self, **kwargs) -> None:
            pass

        def run(self, message):
            return iter(())

    _result, kwargs = _run_worker(_Loop)
    manager = kwargs["permission_mgr"]
    manager._rules.append(parse_rule("write_file", "ask"))

    assert manager.check("write_file", {"path": "a.txt"}) == "ask"
    assert perm_registry.get(SESSION_ID) is None
    # a manager in the registry is what /approve resolves against; the rule itself asks either way
    assert manager.check("read_file", {"path": "a.txt"}) == "allow"


def test_the_gate_is_unregistered_even_when_the_loop_raises() -> None:
    class _Loop:
        def __init__(self, **kwargs) -> None:
            pass

        def run(self, message):
            raise RuntimeError("the model went away")

    result, _kwargs = _run_worker(_Loop)

    assert result.success is False
    assert "the model went away" in result.error
    assert perm_registry.get(SESSION_ID) is None, "the manager was left behind after a failed run"
