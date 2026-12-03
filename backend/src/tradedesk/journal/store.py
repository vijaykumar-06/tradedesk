"""SQLite journal: order intents plus an append-only audit log of every event."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import JSON, DateTime, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from tradedesk.core.events import Event
from tradedesk.domain.models import IntentStatus, OrderIntent, utcnow


class Base(DeclarativeBase):
    pass


class IntentRow(Base):
    __tablename__ = "order_intents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True)
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    type: Mapped[str] = mapped_column(String(48), index=True)
    payload: Mapped[dict] = mapped_column(JSON)


class Journal:
    def __init__(self, database_url: str) -> None:
        if database_url.startswith("sqlite:///") and not database_url.endswith(":memory:"):
            Path(database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self._engine = create_engine(database_url, future=True, connect_args=connect_args)
        Base.metadata.create_all(self._engine)
        self._session = sessionmaker(self._engine, expire_on_commit=False)

    # ---- Intents ----------------------------------------------------------
    def save_intent(self, intent: OrderIntent) -> None:
        data = intent.model_dump(mode="json")
        with self._session.begin() as s:
            row = s.get(IntentRow, intent.id)
            if row is None:
                s.add(IntentRow(id=intent.id, symbol=intent.symbol, status=intent.status.value,
                                data=data, created_at=intent.created_at, updated_at=utcnow()))
            else:
                row.status = intent.status.value
                row.data = data
                row.updated_at = utcnow()

    def get_intent(self, intent_id: str) -> OrderIntent | None:
        with self._session() as s:
            row = s.get(IntentRow, intent_id)
            return OrderIntent.model_validate(row.data) if row else None

    def list_intents(self, statuses: list[IntentStatus] | None = None,
                     limit: int = 200) -> list[OrderIntent]:
        stmt = select(IntentRow).order_by(IntentRow.created_at.desc()).limit(limit)
        if statuses:
            stmt = stmt.where(IntentRow.status.in_([st.value for st in statuses]))
        with self._session() as s:
            return [OrderIntent.model_validate(r.data) for r in s.scalars(stmt)]

    # ---- Audit log --------------------------------------------------------
    def record(self, event: Event) -> None:
        payload = json.loads(json.dumps(event.payload, default=str))
        with self._session.begin() as s:
            s.add(AuditRow(ts=event.ts, type=event.type, payload=payload))

    def audit(self, limit: int = 200) -> list[dict]:
        stmt = select(AuditRow).order_by(AuditRow.id.desc()).limit(limit)
        with self._session() as s:
            return [{"id": r.id, "ts": r.ts.isoformat(), "type": r.type, "payload": r.payload}
                    for r in s.scalars(stmt)]

    def session(self) -> Session:
        return self._session()
