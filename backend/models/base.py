"""SQLAlchemy base and cross-dialect helpers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, mapped_column

#: JSONB on Postgres (indexable, binary) and plain JSON elsewhere so the same
#: models run against SQLite in tests and CI.
JSONType = JSON().with_variant(JSONB, "postgresql")

#: Timezone-aware timestamps everywhere. SQLite does not store the offset, so
#: the service layer normalises to UTC on read.
TimestampType = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


def id_column():
    return mapped_column(String(36), primary_key=True, default=new_id)
