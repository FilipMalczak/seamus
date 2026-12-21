"""Transport helpers that surface background daemon model answers as chat bubbles.

Daemons (naming, chat supervision, plan-execute supervision, health judge) consume
model output that users cannot otherwise audit. Their answers are emitted as
``system``-role AG-UI text messages carrying a ``metadata["daemon"]`` payload, so
aggregation can build a dedicated bubble kind without polluting the assistant
stream (which would corrupt ``inferenceStopped`` markers) or the user stream
(which naming/health/seeding logic treats as human input).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from ag_ui.core.events import EventType

DAEMON_LABELS: dict[str, str] = {
    "naming": "Thread Naming",
    "pr_description": "PR Description",
    "chat_prompt_prep": "Prompt Prep",
    "chat_supervisor": "Chat Supervisor",
    "plan_execute_supervisor": "Plan Execute Supervisor",
    "health_judge": "Health Judge",
}


def label_for(kind: str, scope: str = "thread") -> str:
    """Return the human-readable card label for a daemon kind and scope."""
    if kind == "naming" and scope == "session":
        return "Session Naming"
    return DAEMON_LABELS.get(kind, kind.replace("_", " ").title())


def daemon_info_from_event(ev: Any) -> dict[str, Any] | None:
    """Return the daemon bubble payload carried by an event's metadata, if any."""
    if isinstance(ev, Mapping):
        metadata = ev.get("metadata")
    else:
        metadata = getattr(ev, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    daemon = metadata.get("daemon")
    if isinstance(daemon, Mapping) and daemon:
        return dict(daemon)
    return None


def build_daemon_answer_events(
    *,
    text: str,
    kind: str,
    scope: str = "thread",
    name: str | None = None,
    model: str | None = None,
    prompt: str | None = None,
    reasoning: str | None = None,
    message_id: str | None = None,
) -> list[dict[str, Any]]:
    """Build START/CONTENT/END events that render ``text`` as a daemon bubble."""
    if not text or not text.strip():
        return []

    daemon: dict[str, Any] = {
        "kind": kind,
        "label": label_for(kind, scope),
        "scope": scope,
    }
    if name is not None:
        daemon["name"] = name
    if model is not None:
        daemon["model"] = model
    if prompt is not None and prompt.strip():
        daemon["prompt"] = prompt
    if reasoning is not None:
        daemon["reasoning"] = reasoning

    msg_id = message_id
    if msg_id is None:
        msg_id = f"daemon-{uuid4()}"

    metadata = {"daemon": daemon}
    return [
        {
            "type": EventType.TEXT_MESSAGE_START.value,
            "message_id": msg_id,
            "role": "system",
            "metadata": metadata,
        },
        {
            "type": EventType.TEXT_MESSAGE_CONTENT.value,
            "message_id": msg_id,
            "delta": text,
            "metadata": metadata,
        },
        {
            "type": EventType.TEXT_MESSAGE_END.value,
            "message_id": msg_id,
            "metadata": metadata,
        },
    ]
