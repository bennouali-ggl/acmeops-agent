"""Structural tests verifying the AcmeOps ADK multi-agent topology and memory hooks."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.apps import App

from acmeops.agent import build_agent_system
from acmeops.config import Settings
from acmeops.memory import (
    MemoryPersistencePlugin,
    auto_save_session_to_memory,
    build_memory_service,
    build_session_service,
)


def test_multi_agent_topology_and_tiered_model_routing() -> None:
    cfg = Settings(
        fast_model="gemini-3.5-flash-lite",
        reasoning_model="gemini-3.5-flash",
        enable_adk_logging_plugin=True,
    )
    coordinator, adk_app, obs_plugin = build_agent_system(cfg)

    assert isinstance(coordinator, LlmAgent)
    assert coordinator.model == "gemini-3.5-flash-lite"
    assert isinstance(adk_app, App)
    assert adk_app.name == "acmeops"
    assert adk_app.root_agent is coordinator
    assert adk_app.context_cache_config is not None
    assert adk_app.events_compaction_config is not None
    assert obs_plugin in adk_app.plugins

    assert coordinator.before_model_callback is not None
    assert coordinator.before_tool_callback is not None
    assert coordinator.after_tool_callback is not None
    assert coordinator.after_agent_callback is not None

    assert len(coordinator.sub_agents) == 1
    pipeline = coordinator.sub_agents[0]
    assert isinstance(pipeline, SequentialAgent)
    assert pipeline.name == "incident_triage_pipeline"
    assert len(pipeline.sub_agents) == 3

    parallel_stage, synthesis_stage, loop_stage = pipeline.sub_agents
    assert isinstance(parallel_stage, ParallelAgent)
    assert {a.name for a in parallel_stage.sub_agents} == {
        "log_analyst",
        "metrics_analyst",
        "runbook_researcher",
    }
    assert all(a.model == "gemini-3.5-flash-lite" for a in parallel_stage.sub_agents)

    assert isinstance(synthesis_stage, LlmAgent)
    assert synthesis_stage.name == "root_cause_synthesizer"
    assert synthesis_stage.model == "gemini-3.5-flash"
    assert synthesis_stage.before_tool_callback is not None

    assert isinstance(loop_stage, LoopAgent)
    assert loop_stage.max_iterations == 3
    assert [a.name for a in loop_stage.sub_agents] == [
        "postmortem_writer",
        "postmortem_critic",
    ]
    assert all(a.model == "gemini-3.5-flash" for a in loop_stage.sub_agents)
    assert coordinator.model != synthesis_stage.model


@pytest.mark.asyncio
async def test_auto_save_session_to_memory_invokes_memory_service() -> None:
    saved_sessions = []

    class FakeMemoryService:
        async def add_session_to_memory(self, session) -> None:
            saved_sessions.append(session)

    fake_session = SimpleNamespace(id="sess-42")
    callback_ctx = SimpleNamespace(
        _invocation_context=SimpleNamespace(
            memory_service=FakeMemoryService(),
            session=fake_session,
        )
    )

    await auto_save_session_to_memory(callback_ctx)
    assert saved_sessions == [fake_session]


def test_memory_and_session_service_builders() -> None:
    in_mem_sessions = build_session_service(None)
    assert in_mem_sessions is not None
    mem = build_memory_service()
    assert mem is not None


def test_adk_web_discovers_golden_eval_set() -> None:
    import json
    from pathlib import Path

    from google.adk.evaluation.eval_config import EvalConfig
    from google.adk.evaluation.local_eval_sets_manager import LocalEvalSetsManager

    repo_root = Path(__file__).resolve().parent.parent
    mgr = LocalEvalSetsManager(agents_dir=str(repo_root))
    eval_sets = mgr.list_eval_sets("acmeops")
    assert "incident_triage" in eval_sets

    loaded = mgr.get_eval_set("acmeops", "incident_triage")
    assert loaded is not None
    assert len(loaded.eval_cases) == 4

    cfg_data = json.loads((repo_root / "acmeops" / "test_config.json").read_text(encoding="utf-8"))
    eval_cfg = EvalConfig.model_validate(cfg_data)
    assert "tool_trajectory_avg_score" in eval_cfg.criteria
    assert "final_response_match_v2" in eval_cfg.criteria


@pytest.mark.asyncio
async def test_sqlite_database_session_service_roundtrip(tmp_path) -> None:
    db_file = tmp_path / "sessions.db"
    svc = build_session_service(f"sqlite+aiosqlite:///{db_file}")
    assert type(svc).__name__ == "DatabaseSessionService"

    await svc.create_session(
        app_name="acmeops",
        user_id="alice",
        session_id="sess-1",
        state={"user:oncall_engineer": "Alice", "user:preferred_verbosity": "concise"},
    )
    fetched = await svc.get_session(app_name="acmeops", user_id="alice", session_id="sess-1")
    assert fetched is not None
    assert fetched.state["user:oncall_engineer"] == "Alice"
    assert fetched.state["user:preferred_verbosity"] == "concise"


@pytest.mark.asyncio
async def test_memory_persistence_plugin_saves_and_recalls_session() -> None:
    from google.adk.events import Event
    from google.adk.sessions import Session
    from google.genai import types

    mem = build_memory_service()
    session = Session(
        id="sess-mem-1",
        app_name="acmeops",
        user_id="alice",
        events=[
            Event(
                author="root_cause_synthesizer",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text="INC-101 root cause: unclosed DB transactions in v2.14.0."
                        )
                    ],
                ),
            )
        ],
    )
    plugin = MemoryPersistencePlugin()
    await plugin.after_run_callback(
        invocation_context=SimpleNamespace(memory_service=mem, session=session)
    )

    resp = await mem.search_memory(
        app_name="acmeops", user_id="alice", query="INC-101 root cause"
    )
    assert len(resp.memories) == 1
    assert "unclosed DB transactions" in resp.memories[0].content.parts[0].text


def test_adk_web_fastapi_serves_acmeops_and_eval_set() -> None:
    from pathlib import Path

    from fastapi.testclient import TestClient
    from google.adk.cli.fast_api import get_fast_api_app

    repo_root = str(Path(__file__).resolve().parent.parent)
    api = get_fast_api_app(agents_dir=repo_root, web=True)
    with TestClient(api) as client:
        apps_resp = client.get("/list-apps")
        assert apps_resp.status_code == 200
        assert "acmeops" in apps_resp.json()

        sets_resp = client.get("/dev/apps/acmeops/eval_sets")
        assert sets_resp.status_code == 200
        assert "incident_triage" in sets_resp.json()

        cases_resp = client.get("/dev/apps/acmeops/eval_sets/incident_triage/evals")
        assert cases_resp.status_code == 200
        assert len(cases_resp.json()) == 4
