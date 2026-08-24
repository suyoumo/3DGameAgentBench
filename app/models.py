import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class EvalTask(Base):
    __tablename__ = "eval_tasks"
    __table_args__ = (
        Index("ix_eval_tasks_suite_status_created", "suite_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    judge_model: Mapped[str] = mapped_column(String(100), nullable=False)
    judge_harness: Mapped[str] = mapped_column(String(100), default="qwencli+qwen3.7-plus")
    cli_timeout: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_timeout: Mapped[int | None] = mapped_column(Integer, nullable=True)
    suite_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    prompt_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    display_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    criteria_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    runs: Mapped[list["ModelRun"]] = relationship(back_populates="task", cascade="all, delete-orphan")
    authoring_source: Mapped["EvalTaskAuthoringSource | None"] = relationship(
        back_populates="eval_task", uselist=False, cascade="all, delete-orphan",
    )


class EvalTaskAuthoringSource(Base):
    __tablename__ = "eval_task_authoring_sources"
    __table_args__ = (
        UniqueConstraint("eval_task_id", name="uq_eval_task_authoring_source"),
        Index("ix_eval_task_authoring_source_version", "authoring_export_version_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    eval_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("eval_tasks.id"), nullable=False)
    authoring_export_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("authoring_export_versions.id"), nullable=False,
    )
    source_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_contract_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_contract_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    eval_task: Mapped["EvalTask"] = relationship(back_populates="authoring_source")


class ModelRun(Base):
    __tablename__ = "model_runs"
    __table_args__ = (
        Index("ix_model_runs_task_status", "task_id", "status"),
        Index("ix_model_runs_model_status", "model", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("eval_tasks.id"), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # pending | running | completed | failed | cancelled | unmeasurable
    # `unmeasurable` = the judge could not measure this run (auth, timeout, service error,
    # page never loaded). score stays NULL and the run is excluded from the leaderboard;
    # it is NOT a 0.0 the model earned. See app/services/scoring.py.
    status: Mapped[str] = mapped_column(String(30), default="pending")
    generated_html_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    generation_time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Machine-readable cause when status == "unmeasurable" (auth / quota / timeout /
    # service / page_load / no_verdict / partial_verdict / binary_missing / cancelled).
    unmeasurable_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    files_created: Mapped[list | None] = mapped_column(JSON, nullable=True)
    metrics_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    task: Mapped["EvalTask"] = relationship(back_populates="runs")
    judge_results: Mapped[list["JudgeResult"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class JudgeResult(Base):
    __tablename__ = "judge_results"
    # One row per criterion per run. Duplicate rows previously let a second scoring path
    # inflate denominators (pyramids_giza had 16 rows for 8 criteria).
    __table_args__ = (
        UniqueConstraint("run_id", "criterion_id", name="uq_judge_run_criterion"),
        Index("ix_judge_results_run_evidence", "run_id", "evidence_type"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_runs.id"), nullable=False)
    criterion_id: Mapped[str] = mapped_column(String(50), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # "agent_judgment" = a real verdict. "not_evaluated" = the judge never returned this
    # criterion; kept for traceability but excluded from the score denominator.
    evidence_type: Mapped[str] = mapped_column(String(30), default="log")
    evidence_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Provenance: which judge produced this verdict. NULL for rows written before the
    # judgever migration. judge_model is the model identifier the judge CLI ran with
    # (the harness preset's -m value, else the harness id); judge_prompt_hash is
    # sha1[:12] of the exact prompt text sent, so verdicts can be grouped by prompt version.
    judge_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    judge_prompt_hash: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Structured fusion evidence: deterministic_verdict, disputed, the LLM's original
    # opinion, telemetry mismatches, trimmed assertion results. NULL for rows written
    # before the fusion-persistence migration and for rows with no fusion data.
    # Audit/display only — never re-enters scoring.
    fusion_metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    run: Mapped["ModelRun"] = relationship(back_populates="judge_results")


class DraftTask(Base):
    __tablename__ = "draft_tasks"
    __table_args__ = (Index("ix_draft_tasks_status_updated", "validation_status", "updated_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    validation_status: Mapped[str] = mapped_column(String(30), nullable=False, default="incomplete")
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    rounds: Mapped[list["DraftRound"]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="DraftRound.position",
    )
    edit_events: Mapped[list["DraftEditEvent"]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="DraftEditEvent.created_at",
    )
    lane_sets: Mapped[list["AuthoringLaneSet"]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="AuthoringLaneSet.created_at",
    )


class DraftRound(Base):
    __tablename__ = "draft_rounds"
    __table_args__ = (Index("ix_draft_rounds_draft_position", "draft_id", "position"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_tasks.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    turn_type: Mapped[str] = mapped_column(String(20), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")

    draft: Mapped["DraftTask"] = relationship(back_populates="rounds")
    scoring_points: Mapped[list["DraftScoringPoint"]] = relationship(
        back_populates="round",
        cascade="all, delete-orphan",
        order_by="DraftScoringPoint.position",
    )


class DraftScoringPoint(Base):
    __tablename__ = "draft_scoring_points"
    __table_args__ = (Index("ix_draft_points_round_position", "round_id", "position"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    round_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_rounds.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    point_id: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="new")
    operation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expected_result: Mapped[str] = mapped_column(Text, nullable=False, default="")

    round: Mapped["DraftRound"] = relationship(back_populates="scoring_points")


class DraftEditEvent(Base):
    __tablename__ = "draft_edit_events"
    __table_args__ = (Index("ix_draft_events_draft_revision", "draft_id", "revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_tasks.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    detail_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    draft: Mapped["DraftTask"] = relationship(back_populates="edit_events")


class AuthoringLaneSet(Base):
    __tablename__ = "authoring_lane_sets"
    __table_args__ = (UniqueConstraint("draft_id", "draft_revision", name="uq_lane_set_draft_revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_tasks.id"), nullable=False)
    draft_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    initialization_state: Mapped[str] = mapped_column(String(30), nullable=False, default="ready")
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    draft: Mapped["DraftTask"] = relationship(back_populates="lane_sets")
    lanes: Mapped[list["AuthoringLane"]] = relationship(
        back_populates="lane_set",
        cascade="all, delete-orphan",
        order_by="AuthoringLane.ordinal",
    )
    export_versions: Mapped[list["AuthoringExportVersion"]] = relationship(
        back_populates="lane_set", cascade="all, delete-orphan", order_by="AuthoringExportVersion.created_at",
    )


class AuthoringLane(Base):
    __tablename__ = "authoring_lanes"
    __table_args__ = (
        UniqueConstraint("lane_set_id", "ordinal", name="uq_authoring_lane_ordinal"),
        UniqueConstraint("lane_set_id", "adapter_id", name="uq_authoring_lane_adapter"),
        UniqueConstraint("workspace_namespace", name="uq_authoring_lane_workspace_namespace"),
        UniqueConstraint("state_namespace", name="uq_authoring_lane_state_namespace"),
        UniqueConstraint("log_namespace", name="uq_authoring_lane_log_namespace"),
        UniqueConstraint("checkpoint_namespace", name="uq_authoring_lane_checkpoint_namespace"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    lane_set_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lane_sets.id"), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(40), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(120), nullable=False)
    adapter_version: Mapped[str] = mapped_column(String(300), nullable=False)
    adapter_snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    generation_parameters_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    environment_policy_id: Mapped[str] = mapped_column(String(120), nullable=False)
    workspace_namespace: Mapped[str] = mapped_column(String(36), nullable=False)
    state_namespace: Mapped[str] = mapped_column(String(36), nullable=False)
    log_namespace: Mapped[str] = mapped_column(String(36), nullable=False)
    checkpoint_namespace: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    lane_set: Mapped["AuthoringLaneSet"] = relationship(back_populates="lanes")
    execution: Mapped["AuthoringLaneExecution | None"] = relationship(
        back_populates="lane", cascade="all, delete-orphan", uselist=False,
    )
    attempts: Mapped[list["AuthoringRoundAttempt"]] = relationship(
        back_populates="lane", cascade="all, delete-orphan", order_by="AuthoringRoundAttempt.created_at",
    )
    checkpoints: Mapped[list["AuthoringCheckpoint"]] = relationship(
        back_populates="lane", cascade="all, delete-orphan", order_by="AuthoringCheckpoint.round_position",
    )
    manual_review_cells: Mapped[list["AuthoringManualReviewCell"]] = relationship(
        back_populates="lane", cascade="all, delete-orphan",
    )


class AuthoringLaneExecution(Base):
    __tablename__ = "authoring_lane_executions"
    __table_args__ = (UniqueConstraint("lane_id", name="uq_authoring_lane_execution_lane"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    lane_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lanes.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="ready")
    next_round_position: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    active_attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    blocking_reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    state_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    lane: Mapped["AuthoringLane"] = relationship(back_populates="execution")


class AuthoringRoundAttempt(Base):
    __tablename__ = "authoring_round_attempts"
    __table_args__ = (
        UniqueConstraint("lane_id", "round_position", "attempt_ordinal", name="uq_authoring_attempt_ordinal"),
        Index("ix_authoring_attempt_lane_status", "lane_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    lane_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lanes.id"), nullable=False)
    round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    predecessor_checkpoint_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(120), nullable=False)
    adapter_version: Mapped[str] = mapped_column(String(300), nullable=False)
    generation_parameters_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    environment_policy_id: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_token: Mapped[str] = mapped_column(String(64), nullable=False)
    log_tail_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    log_line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    log_byte_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    log_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    terminal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)

    lane: Mapped["AuthoringLane"] = relationship(back_populates="attempts")
    checkpoint: Mapped["AuthoringCheckpoint | None"] = relationship(back_populates="attempt", uselist=False)
    events: Mapped[list["AuthoringAttemptEvent"]] = relationship(
        back_populates="attempt", cascade="all, delete-orphan", order_by="AuthoringAttemptEvent.sequence",
    )


class AuthoringAttemptEvent(Base):
    __tablename__ = "authoring_attempt_events"
    __table_args__ = (
        UniqueConstraint("attempt_id", "sequence", name="uq_authoring_attempt_event_sequence"),
        Index("ix_authoring_attempt_events_attempt_sequence", "attempt_id", "sequence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_round_attempts.id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    state_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(default=_now)

    attempt: Mapped["AuthoringRoundAttempt"] = relationship(back_populates="events")


class AuthoringCheckpoint(Base):
    __tablename__ = "authoring_checkpoints"
    __table_args__ = (
        UniqueConstraint("lane_id", "round_position", name="uq_authoring_checkpoint_round"),
        UniqueConstraint("attempt_id", name="uq_authoring_checkpoint_attempt"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    lane_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lanes.id"), nullable=False)
    round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_round_attempts.id"), nullable=False)
    predecessor_checkpoint_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_path: Mapped[str] = mapped_column(String(300), nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    publish_state: Mapped[str] = mapped_column(String(30), nullable=False, default="published")
    published_at: Mapped[datetime] = mapped_column(default=_now)

    lane: Mapped["AuthoringLane"] = relationship(back_populates="checkpoints")
    attempt: Mapped["AuthoringRoundAttempt"] = relationship(back_populates="checkpoint")
    manual_review_cells: Mapped[list["AuthoringManualReviewCell"]] = relationship(
        back_populates="checkpoint", cascade="all, delete-orphan",
    )


class AuthoringManualReviewCell(Base):
    __tablename__ = "authoring_manual_review_cells"
    __table_args__ = (
        UniqueConstraint(
            "draft_id", "lane_set_id", "frozen_revision", "lane_id", "original_round_id",
            "checkpoint_id", "artifact_sha256", "scoring_point_id", "scoring_point_content_sha256",
            "review_scope", name="uq_authoring_manual_review_cell_identity",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_tasks.id"), nullable=False)
    lane_set_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lane_sets.id"), nullable=False)
    frozen_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    lane_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lanes.id"), nullable=False)
    original_round_id: Mapped[str] = mapped_column(String(36), nullable=False)
    original_round_position: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_checkpoints.id"), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    scoring_point_id: Mapped[str] = mapped_column(String(36), nullable=False)
    scoring_point_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    review_scope: Mapped[str] = mapped_column(String(30), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    lane: Mapped["AuthoringLane"] = relationship(back_populates="manual_review_cells")
    checkpoint: Mapped["AuthoringCheckpoint"] = relationship(back_populates="manual_review_cells")
    revisions: Mapped[list["AuthoringManualReviewRevision"]] = relationship(
        back_populates="cell", cascade="all, delete-orphan", order_by="AuthoringManualReviewRevision.generation",
    )


class AuthoringManualReviewRevision(Base):
    __tablename__ = "authoring_manual_review_revisions"
    __table_args__ = (UniqueConstraint("cell_id", "generation", name="uq_authoring_manual_review_revision_generation"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    cell_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_manual_review_cells.id"), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    reviewer_display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    verdict: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    server_recorded_at: Mapped[datetime] = mapped_column(default=_now)

    cell: Mapped["AuthoringManualReviewCell"] = relationship(back_populates="revisions")


class AuthoringExportVersion(Base):
    __tablename__ = "authoring_export_versions"
    __table_args__ = (UniqueConstraint("lane_set_id", "source_fingerprint_sha256", name="uq_authoring_export_fingerprint"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("draft_tasks.id"), nullable=False)
    lane_set_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_lane_sets.id"), nullable=False)
    draft_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    selected_lane_ids_json: Mapped[list] = mapped_column(JSON, nullable=False)
    frozen_source_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="frozen")
    state_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    archive_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    archive_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    download_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)
    ready_at: Mapped[datetime | None] = mapped_column(nullable=True)

    lane_set: Mapped["AuthoringLaneSet"] = relationship(back_populates="export_versions")
    events: Mapped[list["AuthoringExportEvent"]] = relationship(
        back_populates="export_version", cascade="all, delete-orphan", order_by="AuthoringExportEvent.sequence",
    )


class AuthoringExportEvent(Base):
    __tablename__ = "authoring_export_events"
    __table_args__ = (UniqueConstraint("export_version_id", "sequence", name="uq_authoring_export_event_sequence"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    export_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("authoring_export_versions.id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reason_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    state_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(default=_now)

    export_version: Mapped["AuthoringExportVersion"] = relationship(back_populates="events")


class AuthoringBatchSource(Base):
    """One immutable snapshot of a game folder admitted by the batch scanner."""

    __tablename__ = "authoring_batch_sources"
    __table_args__ = (
        UniqueConstraint(
            "collection_key", "game_key", "source_fingerprint",
            name="uq_authoring_batch_source_version",
        ),
        Index("ix_authoring_batch_sources_game", "collection_key", "game_key", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    collection_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_root: Mapped[str] = mapped_column(Text, nullable=False)
    game_key: Mapped[str] = mapped_column(String(300), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    bundle_path: Mapped[str] = mapped_column(Text, nullable=False)
    draft_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    draft_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class AuthoringBatch(Base):
    """Durable user intent for importing games and running selected Harnesses."""

    __tablename__ = "authoring_batches"
    __table_args__ = (Index("ix_authoring_batches_status_updated", "status", "updated_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    source_root: Mapped[str] = mapped_column(Text, nullable=False)
    collection_key: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_adapter_id: Mapped[str] = mapped_column(String(200), nullable=False)
    target_adapter_ids_json: Mapped[list] = mapped_column(JSON, nullable=False)
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class AuthoringBatchTarget(Base):
    """One independently resumable game x Harness cell in a batch matrix."""

    __tablename__ = "authoring_batch_targets"
    __table_args__ = (
        UniqueConstraint("batch_id", "game_key", "adapter_id", name="uq_authoring_batch_target"),
        Index("ix_authoring_batch_targets_batch_status", "batch_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    game_key: Mapped[str] = mapped_column(String(300), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    draft_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lane_set_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lane_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    current_round: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_rounds: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)
