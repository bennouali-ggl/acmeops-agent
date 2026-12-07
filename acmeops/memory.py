"""Session persistence and long-term memory helpers for AcmeOps."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.memory import BaseMemoryService, InMemoryMemoryService
from google.adk.plugins import BasePlugin
from google.adk.sessions import BaseSessionService, InMemorySessionService

logger = logging.getLogger("acmeops.memory")


def build_session_service(db_url: str | None = None) -> BaseSessionService:
    """Create a persistent SQLite/SQLAlchemy session service when configured.

    Falls back to InMemorySessionService when no database URL is provided or when
    optional SQLAlchemy asyncio dependencies are not installed.
    """
    if db_url and db_url.strip():
        try:
            from google.adk.sessions import DatabaseSessionService

            logger.info("Using DatabaseSessionService", extra={"event": "session_backend_init"})
            return DatabaseSessionService(db_url=db_url.strip())
        except ImportError:
            logger.warning(
                "DatabaseSessionService unavailable (install sqlalchemy[asyncio]); "
                "falling back to InMemorySessionService",
                extra={"event": "session_backend_fallback"},
            )
    logger.info("Using InMemorySessionService", extra={"event": "session_backend_init"})
    return InMemorySessionService()


def build_memory_service() -> BaseMemoryService:
    """Create the long-term memory backend for cross-session incident recall.

    Swappable for VertexAiMemoryBankService when deploying to Vertex AI Agent Engine.
    """
    return InMemoryMemoryService()


async def _persist_session_to_memory(memory_service: Any, session: Any) -> bool:
    """Safely persist a session into memory_service, returning True on success."""
    if memory_service is None or session is None:
        return False
    try:
        result = memory_service.add_session_to_memory(session)
        if inspect.isawaitable(result):
            await result
        return True
    except Exception:
        logger.warning(
            "Skipping memory persistence after unexpected backend error",
            exc_info=True,
            extra={"event": "memory_save_failed"},
        )
        return False


async def auto_save_session_to_memory(callback_context: CallbackContext) -> None:
    """Persist completed session events to MemoryService via CallbackContext."""
    add_fn = getattr(callback_context, "add_session_to_memory", None)
    if callable(add_fn):
        try:
            result = add_fn()
            if inspect.isawaitable(result):
                await result
            return
        except ValueError:
            # No memory_service configured on the active runner (e.g., unit tests).
            return
        except Exception:
            logger.warning(
                "Skipping memory persistence after unexpected backend error",
                exc_info=True,
                extra={"event": "memory_save_failed"},
            )
            return

    invocation_context = getattr(callback_context, "_invocation_context", None)
    if invocation_context is None:
        return
    await _persist_session_to_memory(
        getattr(invocation_context, "memory_service", None),
        getattr(invocation_context, "session", None),
    )


class MemoryPersistencePlugin(BasePlugin):
    """Global ADK plugin persisting each completed invocation to MemoryService.

    Using after_run_callback guarantees memory capture even when the root
    coordinator transfers control to a sub-agent workflow.
    """

    def __init__(self, name: str = "acmeops_memory_persistence") -> None:
        super().__init__(name=name)

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        memory_service = getattr(invocation_context, "memory_service", None)
        session = getattr(invocation_context, "session", None)
        if await _persist_session_to_memory(memory_service, session):
            logger.info(
                "Persisted completed session to MemoryService",
                extra={"event": "memory_saved"},
            )
