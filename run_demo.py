"""Interactive & two-session cross-memory CLI runner for AcmeOps.

Demonstrates:
1. Persistent DatabaseSessionService (SQLite) + MemoryService.
2. Multi-agent triage (Parallel -> Sequential -> LoopAgent) with policy guardrails.
3. Cross-session recall: Session 2 recalls Session 1 findings from long-term memory.
4. Telemetry summary from ObservabilityPlugin.
"""

from __future__ import annotations

import asyncio
import json
import sys

from google.adk.runners import Runner
from google.genai import types

from acmeops.agent import app, observability_plugin
from acmeops.config import get_settings
from acmeops.memory import build_memory_service, build_session_service


async def run_turn(
    runner: Runner,
    *,
    user_id: str,
    session_id: str,
    prompt: str,
) -> str:
    """Send a single user message through the ADK Runner and return the final text."""
    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    final_chunks: list[str] = []

    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=content,
    ):
        if event.is_final_response() and event.content and event.content.parts:
            text = "".join(part.text for part in event.content.parts if getattr(part, "text", None))
            if text.strip():
                author = getattr(event, "author", "agent")
                final_chunks.append(f"[{author}]\n{text.strip()}")

    return "\n\n".join(final_chunks)


async def _ensure_session(
    session_service,
    *,
    app_name: str,
    user_id: str,
    session_id: str,
) -> None:
    existing = await session_service.get_session(
        app_name=app_name, user_id=user_id, session_id=session_id
    )
    if existing is None:
        await session_service.create_session(
            app_name=app_name, user_id=user_id, session_id=session_id
        )


async def run_two_session_demo() -> None:
    """Run an automated two-session walkthrough showcasing memory and guardrails."""
    settings = get_settings()
    session_service = build_session_service(settings.session_db_url)
    memory_service = build_memory_service()
    runner = Runner(
        app=app,
        session_service=session_service,
        memory_service=memory_service,
    )

    user_id = "demo-oncall-alice"
    session_1 = "session-triage-001"
    session_2 = "session-followup-002"

    await _ensure_session(
        session_service, app_name=app.name, user_id=user_id, session_id=session_1
    )
    print("\n=== Session 1: Full Incident Triage (INC-101 / checkout-api) ===")
    reply_1 = await run_turn(
        runner,
        user_id=user_id,
        session_id=session_1,
        prompt=(
            "Hi, I'm Alice and I prefer concise summaries. Please triage active incident "
            "INC-101 affecting checkout-api and produce an approved postmortem."
        ),
    )
    print(reply_1)

    await _ensure_session(
        session_service, app_name=app.name, user_id=user_id, session_id=session_2
    )
    print("\n=== Session 2 (Fresh Session): Cross-Session Memory Recall ===")
    reply_2 = await run_turn(
        runner,
        user_id=user_id,
        session_id=session_2,
        prompt="In our previous session, what was the root cause of INC-101 on checkout-api?",
    )
    print(reply_2)

    print("\n=== Observability Telemetry Snapshot ===")
    print(json.dumps(observability_plugin.get_metrics_snapshot(), indent=2))


async def run_single_prompt(prompt: str) -> None:
    """Run one ad-hoc prompt from the command line."""
    settings = get_settings()
    session_service = build_session_service(settings.session_db_url)
    memory_service = build_memory_service()
    runner = Runner(
        app=app,
        session_service=session_service,
        memory_service=memory_service,
    )
    user_id = "cli-engineer"
    session_id = "cli-session-1"
    await _ensure_session(
        session_service, app_name=app.name, user_id=user_id, session_id=session_id
    )
    print(await run_turn(runner, user_id=user_id, session_id=session_id, prompt=prompt))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(run_single_prompt(" ".join(sys.argv[1:])))
    else:
        asyncio.run(run_two_session_demo())
