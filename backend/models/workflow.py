"""Workflow persistence model."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.models.base import Base, JSONType, TimestampType, id_column, utcnow


class Workflow(Base):
    __tablename__ = "workflows"

    id: Mapped[str] = id_column()
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: The whole {nodes, edges, settings} document, validated against
    #: WorkflowGraph before it is ever written.
    graph: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    #: Bumped on every graph change so an execution can record which revision
    #: of the workflow it actually ran.
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TimestampType, default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TimestampType, default=utcnow, onupdate=utcnow, nullable=False
    )

    executions: Mapped[list[Execution]] = relationship(  # noqa: F821
        back_populates="workflow",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def node_count(self) -> int:
        return len(self.graph.get("nodes", [])) if self.graph else 0

    @property
    def edge_count(self) -> int:
        return len(self.graph.get("edges", [])) if self.graph else 0

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Workflow {self.id} {self.name!r} v{self.version}>"
