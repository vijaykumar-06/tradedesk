"""In-process event bus (ADR-0001). Swap for Redis/NATS later behind the same API."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from tradedesk.domain.models import utcnow

log = logging.getLogger(__name__)


class Event(BaseModel):
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    ts: datetime = Field(default_factory=utcnow)


Handler = Callable[[Event], None]


class EventBus:
    """Synchronous publish/subscribe. A failing handler never stops the others."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: Handler) -> None:
        """Subscribe to one event type, or "*" for every event."""
        self._handlers[event_type].append(handler)

    def publish(self, event_type: str, **payload: Any) -> Event:
        event = Event(type=event_type, payload=payload)
        for handler in [*self._handlers.get(event_type, []), *self._handlers.get("*", [])]:
            try:
                handler(event)
            except Exception:
                log.exception("Event handler failed for %s", event_type)
        return event
