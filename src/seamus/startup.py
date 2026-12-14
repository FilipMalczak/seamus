"""Process-wide readiness gate for startup recovery.

The FastAPI lifespan returns as soon as startup recovery is armed, so HTTP serving
does not wait for schema init, outbox recovery, or hydration. API routes await
:func:`wait_until_ready` so they observe a fully recovered harness store.

Readiness defaults to READY (``_ready_event is None``): only :func:`begin_startup`,
called from the lifespan, clears it. Tests that build the app without running the
lifespan therefore keep serving API routes without waiting.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

DEFAULT_READY_TIMEOUT_S = 60.0

_ready_event: asyncio.Event | None = None


def begin_startup() -> None:
    """Clear readiness. Called from the lifespan, so the event binds to the serving loop."""
    global _ready_event
    _ready_event = asyncio.Event()


def mark_ready() -> None:
    """Release the readiness gate. Idempotent and safe when readiness is already default."""
    if _ready_event is not None:
        _ready_event.set()


def is_ready() -> bool:
    """Return True when startup recovery has finished or was never armed."""
    return _ready_event is None or _ready_event.is_set()


async def wait_until_ready(timeout_s: float = DEFAULT_READY_TIMEOUT_S) -> None:
    """Await startup recovery, giving up after ``timeout_s`` so a wedged startup cannot brick it."""
    event = _ready_event
    if event is None or event.is_set():
        return
    try:
        await asyncio.wait_for(event.wait(), timeout_s)
    except TimeoutError:
        logger.warning("Startup recovery did not finish within %.0fs; serving anyway", timeout_s)


def reset_startup_state() -> None:
    """Restore the default-ready state (test isolation)."""
    global _ready_event
    _ready_event = None


async def require_ready() -> None:
    """FastAPI dependency form of the gate.

    Wrapping the bounded wait keeps ``timeout_s`` out of the generated OpenAPI query
    parameters of every API route.
    """
    await wait_until_ready()
