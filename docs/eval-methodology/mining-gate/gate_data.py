"""Read-only input helpers for Stage 1 structural checks."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_DATASET_DIRNAME = "3DGameAgentBench_DataSet"
DEFAULT_SUGGESTIONS_FILENAME = "挖掘评分点_逐题建议_20261026.md"

GROUP_DIR_RE = re.compile(r"^\d+组$")
TASK_RE = re.compile(r"^[A-Z]\d{3}$")

EVIDENCE_VALUES = {
    "state",
    "event",
    "geometry",
    "image",
    "video",
    "audio",
    "console",
    "hud",
    "code",
    "source",
    "other",
}

CATEGORY_ALIASES = {
    "adversarial": "adversarial",
    "adversarial_probe": "adversarial",
    "adversariality": "adversarial",
    "对抗": "adversarial",
    "对抗性": "adversarial",
    "implicit_consistency": "implicit_consistency",
    "implicit_consistency_check": "implicit_consistency",
    "consistency": "implicit_consistency",
    "隐含一致性": "implicit_consistency",
    "regression_break": "regression_break",
    "regression": "regression_break",
    "destructive_regression": "regression_break",
    "回归破坏": "regression_break",
    "回归": "regression_break",
    "implicit_common_sense": "implicit_common_sense",
    "implicit_commonsense": "implicit_common_sense",
    "common_sense": "implicit_common_sense",
    "commonsense": "implicit_common_sense",
    "隐含常识": "implicit_common_sense",
    "常识": "implicit_common_sense",
}


class DataError(Exception):
    """Raised when JSON is readable but has an unsupported top-level shape."""


def _lookup(config: Any, dotted: str) -> tuple[bool, Any]:
    if not isinstance(config, dict):
        return False, None
    if dotted in config:
        return True, config[dotted]
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def config_get(config: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        found, value = _lookup(config, key)
        if found and value is not None:
            return value
    return default


def _as_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def default_dataset_root() -> Path:
    return (Path(__file__).resolve().parent.parent / DEFAULT_DATASET_DIRNAME).resolve()


def _resolve_input_path(raw: Any, base: Path) -> Path:
    path = Path(str(raw)).expanduser()
    if path.is_absolute():
        return path.resolve()
    candidate = Path.cwd() / path
    if candidate.exists():
        return candidate.resolve()
    return (base / path).resolve()


@dataclass(frozen=True)
class GateConfig:
    dataset_root: Path
    suggestions_path: Path
    validator_path: Path | None = None
    validator_enabled: bool = False
    validator_timeout: float = 120.0
    similarity_threshold: float = 0.90

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> "GateConfig":
        config = config or {}
        root_raw = config_get(
            config,
            "dataset_root",
            "dataset.root",
            "paths.dataset_root",
            "stage1.dataset_root",
            default=None,
        )
        root = (
            Path(str(root_raw)).expanduser().resolve()
            if root_raw
            else default_dataset_root()
        )
        suggestions_raw = config_get(
            config,
            "suggestions_path",
            "suggestions.path",
            "paths.suggestions_path",
            "stage1.suggestions_path",
            default=None,
        )
        suggestions = (
            _resolve_input_path(suggestions_raw, root)
            if suggestions_raw
            else (root / DEFAULT_SUGGESTIONS_FILENAME).resolve()
        )
        validator_raw = config_get(
            config,
            "stage1.validator.path",
            "s1_7.validator_path",
            "validator_path",
            "submission_tools_path",
            "validate_submission_path",
            "validate_submission_relpath",
            "paths.validator",
            default=None,
        )
        validator = (
            _resolve_input_path(validator_raw, root)
            if validator_raw
            else (root / "提交规范" / "tools" / "validate_submission.py").resolve()
        )
        threshold = _as_float(
            config_get(
                config,
                "stage1.dedup.similarity_threshold",
                "s1_4.similarity_threshold",
                "similarity_threshold",
                default=0.90,
            ),
            0.90,
        )
        return cls(
            dataset_root=root,
            suggestions_path=suggestions,
            validator_path=validator,
            validator_enabled=_as_bool(
                config_get(
                    config,
                    "stage1.validator.enabled",
                    "s1_7.enabled",
                    "validator_enabled",
                    default=False,
                ),
                False,
            ),
            validator_timeout=_as_float(
                config_get(
                    config,
                    "stage1.validator.timeout_seconds",
                    "s1_7.timeout_seconds",
                    "validator_timeout_seconds",
                    default=120.0,
                ),
                120.0,
            ),
            similarity_threshold=min(1.0, max(0.0, threshold)),
        )


@dataclass
class SuggestionRow:
    group: str
    task: str
    suggested: int | None


@dataclass
class Suggestions:
    rows: dict[tuple[str, str], SuggestionRow] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _strip_cell(value: str) -> str:
    return value.strip().strip("*` ").strip()


def _cell_int(value: str) -> int | None:
    cleaned = _strip_cell(value).replace(",", "")
    if cleaned in {"", "-", "—", "–", "n/a", "N/A", "None"}:
        return None
    match = re.search(r"-?\d+", cleaned)
    return int(match.group(0)) if match else None


def load_suggestions(path: str | Path) -> Suggestions:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(str(file_path))
    text = file_path.read_text(encoding="utf-8")
    result = Suggestions()
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 7:
            continue
        group = _strip_cell(cells[0])
        task = _strip_cell(cells[1]).upper()
        if not GROUP_DIR_RE.match(group) and group != "golden20":
            continue
        if not TASK_RE.match(task):
            continue
        suggested = _cell_int(cells[6])
        if suggested is None:
            result.warnings.append(
                f"suggestions line {line_no}: no suggested count for {group}/{task}"
            )
        row = SuggestionRow(group=group, task=task, suggested=suggested)
        key = (group, task)
        existing = result.rows.get(key)
        if existing is None:
            result.rows[key] = row
        elif existing.suggested != row.suggested:
            result.warnings.append(
                f"conflicting suggested counts for {group}/{task}: "
                f"{existing.suggested} vs {row.suggested}; treated as unavailable"
            )
            existing.suggested = None
    return result


def get_suggestion(
    suggestions: Suggestions, group: str, task: str
) -> SuggestionRow | None:
    return suggestions.rows.get((group.strip(), task.strip().upper()))


def normalize_category(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    key = re.sub(r"[\s\-]+", "_", value.strip().lower())
    return CATEGORY_ALIASES.get(key)


@dataclass
class MinedParent:
    parent_id: str
    name: str
    text: str
    category: str | None
    category_raw: Any
    atoms: list[dict[str, Any]]
    refs: list[dict[str, str]]
    would_fail_raw: Any
    source_round: int | None
    raw: dict[str, Any]
    origin_checkpoint: int | None = None
    verify_checkpoints: list[int] = field(default_factory=list)
    track: str | None = None

    def composite_text(self) -> str:
        return " ".join(part for part in (self.name, self.text) if part).strip()


@dataclass
class MinedSpec:
    path: Path
    schema_version: str | None
    task_key: str | None
    group: str | None
    parents: list[MinedParent]
    misplaced: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    markers_present: bool = False
    raw: Any = None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DataError(f"invalid JSON in {path}: {exc}") from exc


def load_decomposition(path: str | Path) -> dict[str, Any]:
    data = _read_json(Path(path))
    if not isinstance(data, dict):
        raise DataError(f"{path}: decomposition must be a JSON object")
    return data


def _is_mined_marked(parent: dict[str, Any]) -> bool:
    if parent.get("mined") is True or parent.get("source") == "mined":
        return True
    for key in ("mined_track", "track", "mined_category", "category"):
        if parent.get(key):
            return True
    if isinstance(parent.get("would_fail"), dict):
        return True
    hidden_source = parent.get("hidden_source")
    if isinstance(hidden_source, dict):
        return bool(
            hidden_source.get("mined_track")
            or hidden_source.get("category")
            or isinstance(hidden_source.get("would_fail"), dict)
        )
    return False


def _parent_name(parent: dict[str, Any]) -> str:
    for key in ("parent_name", "name", "title"):
        value = parent.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _parent_text(parent: dict[str, Any]) -> str:
    for key in ("parent_text", "text", "description", "criteria", "detail"):
        value = parent.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _extract_refs(parent: dict[str, Any]) -> list[dict[str, str]]:
    sources: list[list[Any]] = []

    def add_from(would_fail: Any) -> None:
        if isinstance(would_fail, dict):
            for key in ("evidence_refs", "refs", "citations"):
                if isinstance(would_fail.get(key), list):
                    sources.append(would_fail[key])
        elif isinstance(would_fail, list):
            sources.append(would_fail)

    add_from(parent.get("would_fail"))
    for key in ("evidence_refs", "would_fail_refs", "citations"):
        if isinstance(parent.get(key), list):
            sources.append(parent[key])
    hidden_source = parent.get("hidden_source")
    if isinstance(hidden_source, dict):
        add_from(hidden_source.get("would_fail"))
        for key in ("evidence_refs", "would_fail_refs"):
            if isinstance(hidden_source.get(key), list):
                sources.append(hidden_source[key])

    refs: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for source in sources:
        for item in source:
            if not isinstance(item, dict):
                continue
            file_value = item.get("file") or item.get("path") or item.get("source_file")
            quote_value = (
                item.get("quote")
                or item.get("text")
                or item.get("excerpt")
                or item.get("content")
                or item.get("evidence")
            )
            file_text = str(file_value).strip() if file_value is not None else ""
            quote_text = str(quote_value).strip() if quote_value is not None else ""
            if not file_text or not quote_text:
                continue
            key = (file_text, quote_text)
            if key not in seen:
                seen.add(key)
                refs.append({"file": file_text, "quote": quote_text})
    return refs


def _normalize_atom(atom: Any) -> dict[str, Any]:
    if not isinstance(atom, dict):
        return {}
    normalized = dict(atom)
    if not normalized.get("atom_id") and normalized.get("id"):
        normalized["atom_id"] = normalized["id"]
    if not normalized.get("expect") and normalized.get("expected"):
        normalized["expect"] = normalized["expected"]
    return normalized


def _parent_track(parent: dict[str, Any]) -> str | None:
    value = parent.get("mined_track") or parent.get("track")
    if value is None and isinstance(parent.get("hidden_source"), dict):
        value = parent["hidden_source"].get("mined_track")
    if value is None:
        return None
    track = str(value).strip()
    return track or None


def _normalize_parent(
    raw: dict[str, Any], source_round: int | None
) -> tuple[MinedParent, list[str], list[str]]:
    warnings: list[str] = []
    problems: list[str] = []
    parent_id_raw = raw.get("parent_id") or raw.get("id") or raw.get("parentId")
    parent_id = str(parent_id_raw).strip() if parent_id_raw is not None else ""

    category_raw = raw.get("category")
    if category_raw is None:
        category_raw = raw.get("mined_category")
    if category_raw is None and isinstance(raw.get("hidden_source"), dict):
        category_raw = raw["hidden_source"].get("category")
    category = normalize_category(category_raw)
    if category_raw not in (None, "") and category is None:
        warnings.append(
            f"parent {parent_id or '?'}: unrecognized category {category_raw!r}"
        )

    atoms_raw = raw.get("atoms")
    atoms: list[dict[str, Any]] = []
    if isinstance(atoms_raw, list):
        for atom in atoms_raw:
            normalized = _normalize_atom(atom)
            if normalized:
                atoms.append(normalized)
            else:
                problems.append(f"parent {parent_id or '?'}: non-object atom")
    elif atoms_raw is not None:
        problems.append(f"parent {parent_id or '?'}: atoms must be an array")

    origin_raw = raw.get("origin_checkpoint")
    origin_checkpoint = (
        source_round
        if origin_raw is None
        else _as_round_number(origin_raw, None)
    )
    if origin_raw is not None and origin_checkpoint is None:
        problems.append(
            f"parent {parent_id or '?'}: origin_checkpoint must be an integer checkpoint"
        )

    verify_raw = raw.get("verify_checkpoints")
    verify_checkpoints: list[int] = []
    if verify_raw is None:
        verify_checkpoints = [source_round] if source_round is not None else []
        warnings.append(
            f"parent {parent_id or '?'}: verify_checkpoints missing; "
            "defaulted to [source_round], with no cross-round regression comparison"
        )
    elif isinstance(verify_raw, list):
        for index, value in enumerate(verify_raw):
            checkpoint = _as_round_number(value, None)
            if checkpoint is None:
                problems.append(
                    f"parent {parent_id or '?'}: verify_checkpoints[{index}] "
                    "must be an integer checkpoint"
                )
            else:
                verify_checkpoints.append(checkpoint)
        if len(verify_checkpoints) < 2:
            warnings.append(
                f"parent {parent_id or '?'}: verify_checkpoints has fewer than "
                "two checkpoints; no cross-round regression comparison"
            )
    else:
        problems.append(
            f"parent {parent_id or '?'}: verify_checkpoints must be an array"
        )

    refs = _extract_refs(raw)
    if not refs:
        problems.append(
            f"parent {parent_id or '?'}: missing would_fail evidence_refs with file+quote"
        )
    parent = MinedParent(
        parent_id=parent_id,
        name=_parent_name(raw),
        text=_parent_text(raw),
        category=category,
        category_raw=category_raw,
        atoms=atoms,
        refs=refs,
        would_fail_raw=raw.get("would_fail"),
        source_round=source_round,
        raw=raw,
        origin_checkpoint=origin_checkpoint,
        verify_checkpoints=verify_checkpoints,
        track=_parent_track(raw),
    )
    return parent, warnings, problems


def _as_round_number(value: Any, fallback: int | None) -> int | None:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return fallback


def load_mined_spec(path: str | Path) -> MinedSpec:
    """Load mined parents from a full decomposition, wrapper object, or bare list."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(str(file_path))
    raw = _read_json(file_path)
    warnings: list[str] = []
    problems: list[str] = []
    schema_version: str | None = None
    task_key: str | None = None
    group_value: str | None = None
    misplaced: list[dict[str, Any]] = []
    candidates: list[tuple[dict[str, Any], int | None, str]] = []
    has_rounds = False
    last_declared: int | None = None

    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                candidates.append((item, _as_round_number(item.get("round"), None), "root"))
            else:
                problems.append("mined parent must be a JSON object")
        warnings.append(
            "mined spec is a bare list; assuming all entries belong to the last round"
        )
    elif isinstance(raw, dict):
        schema_version = raw.get("schema_version")
        task_key = raw.get("task_key") or raw.get("task")
        group_value = raw.get("group")
        rounds = raw.get("rounds")
        if isinstance(rounds, list) and rounds:
            has_rounds = True
            last_round = rounds[-1]
            last_declared = (
                _as_round_number(last_round.get("round"), len(rounds))
                if isinstance(last_round, dict)
                else len(rounds)
            )
            for index, rnd in enumerate(rounds):
                if not isinstance(rnd, dict):
                    problems.append(f"round {index + 1} is not an object")
                    continue
                declared = _as_round_number(rnd.get("round"), index + 1)
                for bucket in ("hidden_parents", "parents", "mined_parents"):
                    values = rnd.get(bucket)
                    if not isinstance(values, list):
                        continue
                    for item in values:
                        if not isinstance(item, dict):
                            problems.append(
                                f"round {declared} {bucket} entry is not an object"
                            )
                            continue
                        candidates.append((item, declared, bucket))
        else:
            for key in ("mined_parents", "hidden_parents", "parents"):
                values = raw.get(key)
                if not isinstance(values, list):
                    continue
                for item in values:
                    if not isinstance(item, dict):
                        problems.append(f"{key} entry is not an object")
                        continue
                    candidates.append(
                        (item, _as_round_number(item.get("round"), None), key)
                    )
            if not candidates and not any(
                isinstance(raw.get(key), list)
                for key in ("mined_parents", "hidden_parents", "parents")
            ):
                problems.append("mined spec contains no parents/hidden_parents/rounds")
    else:
        raise DataError(f"{file_path}: mined spec must be an object or array")

    if isinstance(raw, dict) and not has_rounds and candidates:
        warnings.append(
            "mined spec has no rounds wrapper; treating parents as last-round entries"
        )

    markers_present = any(_is_mined_marked(item) for item, _, _ in candidates)
    selected: list[tuple[dict[str, Any], int | None, str]] = []
    skipped = 0
    for item, round_no, bucket in candidates:
        marked = _is_mined_marked(item)
        if has_rounds and bucket == "parents" and not marked:
            skipped += 1
            continue
        if markers_present and not marked:
            skipped += 1
            continue
        selected.append((item, round_no, bucket))
    if skipped:
        warnings.append(
            f"skipped {skipped} unmarked parent(s) that look like original rubric entries"
        )
    if candidates and not markers_present:
        warnings.append(
            "mined spec has no category/mined_track/would_fail markers; "
            "all candidate parents were treated as mined"
        )

    if has_rounds and last_declared is not None:
        for item, round_no, _ in selected:
            if (
                round_no is not None
                and round_no != last_declared
                and _parent_track(item) == "hidden_implicit"
            ):
                misplaced.append(
                    {
                        "round": round_no,
                        "parent_id": item.get("parent_id") or item.get("id"),
                    }
                )

    parents: list[MinedParent] = []
    for item, round_no, _ in selected:
        parent, parent_warnings, parent_problems = _normalize_parent(item, round_no)
        parents.append(parent)
        warnings.extend(parent_warnings)
        problems.extend(parent_problems)

    if not parents:
        problems.append("no mined parents found in submission")
    if not schema_version:
        warnings.append("mined spec has no schema_version; expected rubric-mined/v1")
    elif schema_version != "rubric-mined/v1":
        warnings.append(
            f"mined spec schema_version is {schema_version!r}, expected rubric-mined/v1"
        )

    return MinedSpec(
        path=file_path,
        schema_version=schema_version,
        task_key=task_key,
        group=group_value,
        parents=parents,
        misplaced=misplaced,
        warnings=warnings,
        problems=problems,
        markers_present=markers_present,
        raw=raw,
    )


def normalize_text(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(ch for ch in value if ch.isalnum())
