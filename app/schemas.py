from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class AuthoringPluginSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    draft_id: str
    lane_set_id: str
    version_id: str
    source_fingerprint_sha256: str


class CreateEvalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str | None = None
    authoring_source: AuthoringPluginSource | None = None
    harness_pairs: list[HarnessPair]
    scoring_mode: Literal["legacy"] | None = None
    judge_model: str = "qwen3.7-plus"
    judge_harness: str = "qwencli+qwen3.7-plus"
    cli_timeout: int | None = None
    judge_timeout: int | None = None
    record_video: bool = True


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
    status: str | None = None


class RunMetrics(BaseModel):
    tool_calls: int = 0
    stdout_lines: int = 0
    stderr_lines: int = 0
    # Advisory visual-floor axis (sub-floor / normal / anchor-class). Display only —
    # never part of the score. None for runs judged before the axis existed.
    visual_floor: dict | None = None
    scoring: dict | None = None
    scene_evidence: dict | None = None
    checkpoint_evidence: dict | None = None
    evaluation_attempt: dict | None = None
    scoring_mode: str | None = None
    judge_api_sha256: str | None = None
    evaluator_sha256: str | None = None
    checkpoint_binding: dict | None = None
    # The evaluation-method policy this run was bound to; absent for runs without one.
    evaluation_policy: dict | None = None


class ModelRunResult(BaseModel):
    entry_path: str = "index.html"
    imported: bool = False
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
    progress_harness: str | None = None
    record_video: bool = True
    status: str
    criteria: list[CriterionSchema] | None = None
    rubric_specification_sha256: str | None = None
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
