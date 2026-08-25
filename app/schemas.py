from datetime import datetime
from math import isfinite
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Older channel names → the vocabulary the judge prompt routes on.
CHECK_TYPE_ALIASES = {"state_diff": "state_change", "console_errors": "console_error",
                      "input": "interaction", "keyboard": "interaction", "mouse": "interaction",
                      "state_monitoring": "state_change", "state_transition": "state_change",
                      "state_comparison": "state_change"}


class HarnessPair(BaseModel):
    harness_id: str
    display_name: str
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    concurrency: int = Field(default=1, ge=1, le=20)


class CreateEvalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str | None = None
    authoring_export_version_id: str | None = None
    harness_pairs: list[HarnessPair]
    judge_model: str = "qwen3.7-plus"
    judge_harness: str = "qwencli+qwen3.7-plus"
    cli_timeout: int | None = None
    judge_timeout: int | None = None


class CriterionSchema(BaseModel):
    """One evaluation criterion.

    `check_type` names the evidence channel the judge must decide from. Five suites were authored
    with the field called `evidence_channel` instead, which made GET /api/eval/tasks/{id} fail
    validation for every task built from them, so both spellings are accepted here and normalised
    to `check_type`. New criteria should use `check_type`.
    """

    id: str
    description: str
    check_type: str = ""
    verification_hint: str = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_evidence_channel(cls, data):
        if isinstance(data, dict) and not data.get("check_type"):
            alt = data.get("evidence_channel")
            if alt:
                data = {**data, "check_type": CHECK_TYPE_ALIASES.get(alt, alt)}
        return data


class ApproveCriteriaRequest(BaseModel):
    criteria: list[CriterionSchema]


class JudgeResultSchema(BaseModel):
    criterion_id: str
    criterion_description: str = ""
    passed: bool
    confidence: float | None = None
    evidence_type: str
    evidence_text: str | None = None
    judge_reasoning: str | None = None
    # Fusion audit surface (NULL when the deterministic channel never touched the row):
    # disputed = det channel and LLM disagreed; deterministic_verdict = PASS/FAIL/UNVERIFIED;
    # fusion = the full trimmed fusion payload (judge_opinion, telemetry_mismatches, ...).
    disputed: bool | None = None
    deterministic_verdict: str | None = None
    fusion: dict | None = None


class RunMetrics(BaseModel):
    tool_calls: int = 0
    stdout_lines: int = 0
    stderr_lines: int = 0
    # Advisory visual-floor axis (sub-floor / normal / anchor-class). Display only —
    # never part of the score. None for runs judged before the axis existed.
    visual_floor: dict | None = None


class ModelRunResult(BaseModel):
    id: str
    model: str
    display_name: str
    status: str
    score: float | None = None
    generation_time_ms: int | None = None
    error: str | None = None
    files_created: list[str] | None = None
    generation_config: dict | None = None
    metrics: RunMetrics | None = None
    judge_results: list[JudgeResultSchema] = []


class EvalTaskResponse(BaseModel):
    id: str
    prompt: str
    display_title: str | None = None
    judge_model: str
    judge_harness: str = "qwencli+qwen3.7-plus"
    status: str
    criteria: list[CriterionSchema] | None = None
    created_at: datetime
    runs: list[ModelRunResult] = []


class EvalTaskListItem(BaseModel):
    id: str
    prompt: str
    display_title: str | None = None
    status: str
    created_at: datetime
    run_count: int
    completed_count: int


class HarnessInfo(BaseModel):
    id: str
    display_name: str
    binary: str
    available: bool = True
    generation_parameters: dict[str, dict[str, float | int]] = Field(default_factory=dict)


class DraftDocumentPayload(BaseModel):
    title: str = ""
    rounds: list["DraftRoundPayload"] = Field(default_factory=list)


class DraftScoringPointPayload(BaseModel):
    id: str | None = None
    point_id: str = ""
    category: str | None = None
    operation: str = ""
    expected_result: str = ""


DraftCategory = Literal["new", "regression", "absence"]


class DraftSaveScoringPointPayload(DraftScoringPointPayload):
    category: DraftCategory | None = None


class DraftRoundPayload(BaseModel):
    id: str | None = None
    turn_type: str = "build"
    prompt: str = ""
    scoring_points: list[DraftScoringPointPayload] = Field(default_factory=list)


class DraftSaveRoundPayload(DraftRoundPayload):
    scoring_points: list[DraftSaveScoringPointPayload] = Field(default_factory=list)


class DraftSnapshotPayload(DraftDocumentPayload):
    base_revision: int
    rounds: list[DraftSaveRoundPayload] = Field(default_factory=list)


class AuthoringImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: int = Field(ge=1)
    adapter_id: str = Field(min_length=1, max_length=200)
    source_text: str = Field(min_length=1, max_length=500_000)


class AuthoringImportScoringPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point_id: str = Field(min_length=1, max_length=200)
    category: DraftCategory
    operation: str = Field(min_length=1, max_length=20_000)
    expected_result: str = Field(min_length=1, max_length=20_000)


class AuthoringImportRound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_type: Literal["build", "add", "modify", "remove"]
    prompt: str = Field(min_length=1, max_length=200_000)
    scoring_points: list[AuthoringImportScoringPoint] = Field(min_length=1, max_length=200)


class AuthoringImportDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    rounds: list[AuthoringImportRound] = Field(min_length=5, max_length=12)


class AuthoringImportResponse(AuthoringImportDocument):
    adapter_id: str
    adapter_version: str


class AuthoringBatchScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_path: str = Field(min_length=1, max_length=4096)


class AuthoringBatchScanGameResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_key: str
    source_fingerprint: str
    round_count: int
    prompt_files: list[str]
    context_files: list[str]
    payload_file_count: int
    payload_bytes: int
    warnings: list[str] = Field(default_factory=list)
    source_id: str | None = None
    draft_id: str | None = None


class AuthoringBatchScanResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_path: str
    collection_key: str
    game_count: int
    round_count: int
    games: list[AuthoringBatchScanGameResponse]


class AuthoringBatchStartRequest(AuthoringBatchScanRequest):
    parser_adapter_id: str = Field(min_length=1, max_length=200)
    target_adapter_ids: list[str] = Field(min_length=1, max_length=10)
    game_keys: list[str] = Field(default_factory=list, max_length=200)
    concurrency: int = Field(default=2, ge=1)
    through_round: int | None = Field(default=None, ge=1)


class AuthoringDraftBatchStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: int = Field(ge=1)
    target_adapter_ids: list[str] = Field(min_length=1, max_length=10)
    concurrency: int | None = Field(default=None, ge=1)
    through_round: int | None = Field(default=None, ge=1)


class AuthoringBatchTargetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    game_key: str
    source_fingerprint: str
    adapter_id: str
    status: str
    draft_id: str | None = None
    lane_set_id: str | None = None
    lane_id: str | None = None
    current_round: int
    total_rounds: int
    error_code: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AuthoringBatchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source_root: str
    parser_adapter_id: str
    target_adapter_ids: list[str]
    concurrency: int
    status: str
    cancel_requested: bool
    error_code: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    targets: list[AuthoringBatchTargetResponse]


class DraftRevisionPayload(BaseModel):
    base_revision: int


class DuplicateDraftRequest(DraftRevisionPayload):
    pass


class DraftIssueResponse(BaseModel):
    code: str
    severity: str = "error"
    message: str
    location: str
    field: str
    round_id: str | None = None
    round_position: int | None = None
    scoring_point_id: str | None = None
    scoring_point_position: int | None = None
    visible_point_id: str | None = None
    locations: list[dict] = Field(default_factory=list)


class DraftSummaryResponse(BaseModel):
    id: str
    title: str
    revision: int
    validation_status: str
    round_count: int
    created_at: datetime
    updated_at: datetime


class DraftHistoryEventResponse(BaseModel):
    id: str
    revision: int
    action: str
    detail_json: dict
    created_at: datetime


class DraftHistoryPageResponse(BaseModel):
    items: list[DraftHistoryEventResponse]
    has_more: bool


class DraftSnapshotResponse(DraftSummaryResponse):
    rounds: list[DraftRoundPayload]
    issues: list[DraftIssueResponse]


class AuthoringAdapterSetupGuideResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    harness_label: str
    install_commands: list[str] = Field(default_factory=list)
    configuration_steps: list[str] = Field(default_factory=list)
    verification_commands: list[str] = Field(default_factory=list)
    docs_url: str | None = None
    notes: list[str] = Field(default_factory=list)


class AuthoringAdapterStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    kind: str
    checked: bool = True
    available: bool
    eligible: bool = False
    execution_eligible: bool = False
    unavailable_reason_code: str | None = None
    reason: str | None = None
    version: str | None = None
    capabilities: dict[str, bool] = Field(default_factory=dict)
    setup: AuthoringAdapterSetupGuideResponse


class AuthoringAdapterDiscoveryResponse(BaseModel):
    registry_status: Literal["available", "empty", "unavailable"]
    adapters: list[AuthoringAdapterStatusResponse]


class AuthoringLaneSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter_id: str
    generation_parameters: dict[str, float | int] = Field(default_factory=dict)

    @field_validator("generation_parameters", mode="before")
    @classmethod
    def generation_parameters_are_finite_numbers(cls, values: object) -> object:
        if not isinstance(values, dict) or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
            for value in values.values()
        ):
            raise ValueError("generation parameters must be finite numbers")
        return values


class AuthoringLaneSetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: int
    selections: list[AuthoringLaneSelection] = Field(min_length=1, max_length=10)


class AuthoringHarnessBuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: int
    selection: AuthoringLaneSelection


class AuthoringLaneAdapterResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    kind: str
    version: str
    capabilities: dict[str, bool] = Field(default_factory=dict)
    execution_eligible: bool = False
    unavailable_reason_code: str | None = None
    unavailable_reason: str | None = None


class AuthoringLaneResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    ordinal: int
    label: str
    adapter: AuthoringLaneAdapterResponse
    namespaces: dict[str, str]
    created_at: datetime


class AuthoringLaneSetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    draft_id: str
    draft_revision: int
    frozen_snapshot: dict
    initialization_state: str
    expected_lane_count: int
    lanes: list[AuthoringLaneResponse]
    created_at: datetime


class AuthoringStartAttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_revision: int = Field(ge=1)
    expected_state_generation: int = Field(ge=0)


class AuthoringAttemptCommandRequest(AuthoringStartAttemptRequest):
    pass


class AuthoringResumeLaneRequest(AuthoringStartAttemptRequest):
    pass


class AuthoringRebuildRoundRequest(AuthoringStartAttemptRequest):
    predecessor_checkpoint_id: str | None = None


class AuthoringExecutionReadQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthoringExecutionEventsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    after_event_sequence: int | None = Field(default=None, ge=0)


class AuthoringBoundedLogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_count: int
    byte_count: int
    truncated: bool


class AuthoringCheckpointResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    attempt_id: str
    round_position: int
    prompt_sha256: str
    manifest_sha256: str
    artifact_sha256: str
    entry_path: str
    file_count: int
    publish_state: str
    published_at: datetime
    preview_url: str | None = None


class AuthoringRoundAttemptResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    round_position: int
    attempt_ordinal: int
    status: str
    prompt_sha256: str
    exit_code: int | None = None
    terminal_reason: str | None = None
    bounded_log: AuthoringBoundedLogResponse
    log_tail: list[str] = Field(default_factory=list)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AuthoringAttemptEventResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sequence: int
    event_type: str
    reason_code: str | None = None
    state_generation: int
    occurred_at: datetime


class AuthoringLaneExecutionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lane_id: str
    status: str
    next_round_position: int
    state_generation: int
    active_attempt_id: str | None = None
    attempts: list[AuthoringRoundAttemptResponse]
    checkpoints: list[AuthoringCheckpointResponse]
    available_actions: list[str]
    blocking_reason: dict | None = None
    preview_url: str | None = None


class AuthoringExecutionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lane_set_id: str
    draft_id: str
    draft_revision: int
    lanes: list[AuthoringLaneExecutionResponse]


class AuthoringWorkspaceOpenResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opened: bool


class AuthoringReviewReadQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lane_id: str | None = None
    round_position: int | None = Field(default=None, ge=1)
    checkpoint_id: str | None = None

    @model_validator(mode="after")
    def selected_target_is_complete(self):
        values = (self.lane_id, self.round_position, self.checkpoint_id)
        if any(value is not None for value in values) and any(value is None for value in values):
            raise ValueError("lane_id, round_position, and checkpoint_id must be supplied together")
        return self


class AuthoringManualVerdictWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_display_name: str = Field(max_length=120)
    verdict: Literal["pass", "fail", "untested"]
    note: str = Field(default="", max_length=2000)
    expected_generation: int = Field(ge=0)


class AuthoringManualReviewRevisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    generation: int
    reviewer_display_name: str
    verdict: Literal["pass", "fail", "untested"]
    note: str
    server_recorded_at: datetime


class AuthoringAutomatedEvidenceResponse(BaseModel):
    """Read-only automated evidence, deliberately separate from author verdicts."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["automated_evidence"]
    status: Literal["暂无已关联证据"]
    items: list[dict] = Field(default_factory=list)


class AuthoringManualReviewCellResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None
    generation: int
    draft_id: str
    lane_set_id: str
    frozen_revision: int
    lane_id: str
    lane_ordinal: int
    original_round_id: str
    original_round_position: int
    checkpoint_id: str
    manifest_sha256: str
    artifact_sha256: str
    scoring_point_id: str
    scoring_point_content_sha256: str
    review_scope: Literal["original_round", "final_regression"]
    adapter_id: str
    adapter_version: str
    evidence: AuthoringAutomatedEvidenceResponse
    latest_revision: AuthoringManualReviewRevisionResponse | None
    history: list[AuthoringManualReviewRevisionResponse] = Field(default_factory=list)


class AuthoringReviewLaneResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    ordinal: int
    adapter_id: str
    adapter_version: str
    cells: list[AuthoringManualReviewCellResponse] = Field(default_factory=list)


class AuthoringReviewActiveKeyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str
    lane_set_id: str
    frozen_revision: int
    lane_id: str
    round_position: int
    checkpoint_id: str
    artifact_sha256: str
    entry_path: str
    generation: int


class AuthoringReviewBlockingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    recovery_actions: list[Literal["refresh", "return_to_execution"]]


class AuthoringReviewPointResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    point_id: str
    category: str
    operation: str
    expected_result: str
    content_sha256: str
    original_round_id: str
    original_round_position: int


class AuthoringReviewLaneCellResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lane_id: str
    lane_ordinal: int
    checkpoint_id: str | None = None
    manifest_sha256: str | None = None
    artifact_sha256: str | None = None
    review_scope: Literal["original_round", "final_regression"]
    writable: bool
    blocking: AuthoringReviewBlockingResponse | None = None
    cell: AuthoringManualReviewCellResponse | None = None


class AuthoringReviewRowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point: AuthoringReviewPointResponse
    cells: list[AuthoringReviewLaneCellResponse] = Field(default_factory=list)


class AuthoringReviewProjectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str
    lane_set_id: str
    draft_revision: int
    lanes: list[AuthoringReviewLaneResponse]
    active_key: AuthoringReviewActiveKeyResponse | None = None
    selected_preview_url: str | None = None
    ordinary_rows: list[AuthoringReviewRowResponse] = Field(default_factory=list)
    final_regression_rows: list[AuthoringReviewRowResponse] = Field(default_factory=list)


class AuthoringExportPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected_lane_ids: list[str]


class AuthoringExportFreezeRequest(AuthoringExportPreflightRequest):
    expected_source_fingerprint: str = Field(min_length=64, max_length=64)


class AuthoringExportIssueResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    location: dict
    recovery_actions: list[str]


class AuthoringExportCandidateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lane_id: str
    ordinal: int
    adapter_id: str
    adapter_version: str | None = None
    ready_round_positions: list[int] = Field(default_factory=list)
    total_rounds: int
    selectable: bool
    reason: str | None = None
    return_action: str | None = None


class AuthoringExportCandidatesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[AuthoringExportCandidateResponse] = Field(default_factory=list)


class AuthoringExportPreflightResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["blocked", "ready_to_freeze"]
    source_fingerprint_sha256: str
    blockers: list[AuthoringExportIssueResponse] = Field(default_factory=list)
    warnings: list[AuthoringExportIssueResponse] = Field(default_factory=list)


class AuthoringExportVersionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    draft_id: str
    lane_set_id: str
    draft_revision: int
    source_fingerprint_sha256: str
    selected_lane_ids: list[str]
    frozen_source: dict
    state: Literal["frozen", "building", "ready", "failed"]
    state_generation: int
    frozen_at: str
    ready_at: str | None = None
    archive_sha256: str | None = None
    archive_size_bytes: int | None = None
    manifest_sha256: str | None = None
    manifest_entry_count: int | None = None
    download_name: str | None = None
    failure_code: str | None = None


class AuthoringExportHandoffRoundResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int
    prompt: str
    scoring_point_count: int


class AuthoringExportHandoffTaskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    rounds: list[AuthoringExportHandoffRoundResponse]


class AuthoringExportHandoffLaneResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ordinal: int
    adapter_id: str
    adapter_version: str
    generation_parameters: dict


class AuthoringExportHandoffResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str
    source_fingerprint_sha256: str
    task: AuthoringExportHandoffTaskResponse
    lanes: list[AuthoringExportHandoffLaneResponse]


class AuthoringTaskPackageExportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_id: str
    draft_id: str
    folder_path: str
    zip_name: str
    zip_size_bytes: int
    build_count: int
    checkpoint_count: int
    manifest_sha256: str
    file_count: int
    total_bytes: int


class AuthoringTaskPackageFolderImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder_path: str = Field(min_length=1, max_length=4096)


class AuthoringTaskPackageImportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_id: str
    draft_id: str
    title: str
    build_count: int
    checkpoint_count: int
