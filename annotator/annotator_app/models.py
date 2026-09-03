import uuid
from datetime import datetime, timezone

from sqlalchemy import ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AnnotationPack(Base):
    __tablename__ = "annotation_packs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    tasks: Mapped[list["AnnotationTask"]] = relationship(
        back_populates="pack", cascade="all, delete-orphan"
    )


class AnnotationTask(Base):
    __tablename__ = "annotation_tasks"
    __table_args__ = (UniqueConstraint("pack_id", "task_id", name="uq_annotation_pack_task"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pack_id: Mapped[str] = mapped_column(String(64), ForeignKey("annotation_packs.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    round_count: Mapped[int] = mapped_column(Integer, nullable=False)
    package_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    rounds_json: Mapped[list] = mapped_column(JSON, nullable=False)
    builds_json: Mapped[list] = mapped_column(JSON, nullable=False)

    pack: Mapped["AnnotationPack"] = relationship(back_populates="tasks")


class AnnotationVerdict(Base):
    __tablename__ = "annotation_verdicts"
    __table_args__ = (
        UniqueConstraint(
            "pack_id",
            "task_id",
            "model_build",
            "round_position",
            "scoring_point_id",
            "annotator_name",
            name="uq_annotation_verdict",
        ),
        Index("ix_annotation_verdict_pack_annotator", "pack_id", "annotator_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pack_id: Mapped[str] = mapped_column(String(64), ForeignKey("annotation_packs.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(200), nullable=False)
    model_build: Mapped[str] = mapped_column(String(300), nullable=False)
    round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    scoring_point_id: Mapped[str] = mapped_column(String(200), nullable=False)
    annotator_name: Mapped[str] = mapped_column(String(200), nullable=False)
    verdict: Mapped[str] = mapped_column(String(10), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    evidence: Mapped[list["AnnotationEvidence"]] = relationship(back_populates="verdict")


class AnnotationSubjective(Base):
    __tablename__ = "annotation_subjective"
    __table_args__ = (
        UniqueConstraint("pack_id", "task_id", "annotator_name", name="uq_annotation_subjective"),
        Index("ix_annotation_subjective_pack_annotator", "pack_id", "annotator_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pack_id: Mapped[str] = mapped_column(String(64), ForeignKey("annotation_packs.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(200), nullable=False)
    annotator_name: Mapped[str] = mapped_column(String(200), nullable=False)
    data_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class AnnotationClip(Base):
    __tablename__ = "annotation_clips"
    __table_args__ = (
        Index(
            "ix_annotation_clip_point",
            "pack_id",
            "task_id",
            "model_build",
            "round_position",
            "scoring_point_id",
            "annotator_name",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pack_id: Mapped[str] = mapped_column(String(64), ForeignKey("annotation_packs.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(200), nullable=False)
    model_build: Mapped[str] = mapped_column(String(300), nullable=False)
    round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    scoring_point_id: Mapped[str] = mapped_column(String(200), nullable=False)
    annotator_name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_evidence_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("annotation_evidence.id"), nullable=False
    )
    source_inputlog_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("annotation_evidence.id"), nullable=False
    )
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    inputlog_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    frame_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    frame_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class AnnotationEvidence(Base):
    __tablename__ = "annotation_evidence"
    __table_args__ = (
        Index(
            "ix_annotation_evidence_point",
            "pack_id",
            "task_id",
            "model_build",
            "round_position",
            "scoring_point_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    verdict_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("annotation_verdicts.id"), nullable=True
    )
    pack_id: Mapped[str] = mapped_column(String(64), ForeignKey("annotation_packs.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(200), nullable=False)
    model_build: Mapped[str] = mapped_column(String(300), nullable=False)
    round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    scoring_point_id: Mapped[str] = mapped_column(String(200), nullable=False)
    annotator_name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    verdict: Mapped["AnnotationVerdict | None"] = relationship(back_populates="evidence")
