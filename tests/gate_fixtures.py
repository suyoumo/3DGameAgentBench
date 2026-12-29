"""Standard-library fixtures for synthetic mining-gate tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

MODELS = ["gpt5.6", "gpt6astra", "opus5.5", "opus5", "kimik3"]
VERDICT_VALUE = {"PASS": 1.0, "PARTIAL": 0.5, "FAIL": 0.0}
# S1-3 现在会把 would_fail 的 file+quote 拿到真实文件里核对，
# 夹具因此必须产出一份可读的证据文件；这里给出默认落点。
DEFAULT_EVIDENCE_FILE = "evidence/source.html"


def evidence_quote(parent_id: str) -> str:
    return f'<!-- would_fail: {parent_id} 的反例引文 -->'


def write_evidence_file(root: Path, parent_ids: Sequence[str], *, name: str = DEFAULT_EVIDENCE_FILE) -> Path:
    """Create the file that fixture would_fail refs point at."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(evidence_quote(pid) for pid in parent_ids)
    path.write_text(f"<!doctype html>\n<body>\n{body}\n</body>\n", encoding="utf-8")
    return path

SUGGESTION_HEADER = """# 挖掘评分点 · 逐题建议数量

| 组 | 题号 | 轮数 | 末pub | 末hid | opus5.5 | **建议挖掘** | 前置条件 | 说明 |
|---|---|---:|---:|---:|---:|---:|---|---|
"""


def write_json(path: str | Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def suggestion_markdown(counts: Mapping[tuple[str, str], int]) -> str:
    rows = [SUGGESTION_HEADER]
    for (group, task), suggested in counts.items():
        rows.append(f"| {group} | {task} | 7 | 12 | 3 | - | **{suggested}** | - | 合成夹具 |\n")
    return "".join(rows)


def atom_texts(parent_id: str) -> dict[str, str]:
    return {
        "text": f"{parent_id} 的可观察判定",
        "check": f"在末轮产物上核对 {parent_id}",
        "when": "末轮产物完成加载并进入可交互状态后",
        "do": "按普通键位输入触发目标行为，读取导出的状态字段与画面",
        "expect": f"{parent_id} 的状态值与规则一致",
        "tolerance": "原文未规定额外容差",
        "source_quote": f"{parent_id} 对应的末轮规则原文",
    }


def mined_atom(atom_id: str, parent_id: str, *, evidence: Sequence[str] = ("state", "event")) -> dict[str, Any]:
    return {
        "atom_id": atom_id,
        "parent_id": parent_id,
        **atom_texts(parent_id),
        "evidence": list(evidence),
        "notes": "合成夹具",
    }


def mined_parent(
    parent_id: str,
    *,
    name: str | None = None,
    text: str | None = None,
    category: str | None = "adversarial",
    track: str | None = "public_sharpened",
    weight: float = 1,
    evidence_refs: list[dict[str, str]] | None = None,
    atoms: list[dict[str, Any]] | None = None,
    round_no: int = 7,
    origin_checkpoint: int | None = None,
    verify_checkpoints: Sequence[int] | None = None,
    evidence_file: str | Path | None = None,
) -> dict[str, Any]:
    parent: dict[str, Any] = {
        "parent_id": parent_id,
        "source_point_id": parent_id,
        "parent_name": name or f"挖掘父项 {parent_id}",
        "parent_text": text or f"评分点：挖掘父项 {parent_id}\n判定标准：{parent_id} 的边界检查",
        "origin": "hidden",
        "weight": weight,
        "round": round_no,
        "source_round": round_no,
        "origin_checkpoint": round_no if origin_checkpoint is None else origin_checkpoint,
        "verify_checkpoints": list(verify_checkpoints or [round_no]),
        "would_fail": {
            "evidence_refs": evidence_refs
            if evidence_refs is not None
            else [
                {
                    "file": str(evidence_file) if evidence_file else DEFAULT_EVIDENCE_FILE,
                    "quote": evidence_quote(parent_id),
                }
            ]
        },
        "atoms": atoms
        if atoms is not None
        else [
            mined_atom(f"{parent_id}.a01", parent_id),
            mined_atom(f"{parent_id}.a02", parent_id, evidence=("state", "hud")),
        ],
    }
    if track is not None:
        parent["track"] = track
        parent["mined_track"] = track
    if category is not None:
        parent["category"] = category
    return parent


def materialize_evidence(root: Path, parents: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Point every generated would_fail ref at a real file under `root`.

    S1-3 verifies refs against the filesystem, so fixtures must ship evidence
    that actually exists. Refs already carrying an absolute path are left alone
    (tests use those to prove a fabricated quote is rejected).
    """
    rewritten: list[dict[str, Any]] = []
    generated: dict[str, list[str]] = {}
    for parent in parents:
        refs = ((parent.get("would_fail") or {}).get("evidence_refs") or [])
        new_refs = []
        for ref in refs:
            raw = str(ref.get("file") or "")
            if raw and Path(raw).is_absolute():
                new_refs.append(ref)
                continue
            generated.setdefault(raw or DEFAULT_EVIDENCE_FILE, []).append(str(ref.get("quote") or ""))
            parent = {**parent}
            new_refs.append({**ref, "file": str((root / (raw or DEFAULT_EVIDENCE_FILE)).resolve())})
        if new_refs:
            parent = {**parent, "would_fail": {**(parent.get("would_fail") or {}), "evidence_refs": new_refs}}
        rewritten.append(parent)
    for name, quotes in generated.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        body = "\n".join(quotes)
        path.write_text(f"{existing}\n{body}\n", encoding="utf-8")
    return rewritten


def mined_document(
    task: str,
    group: str,
    parents: Sequence[dict[str, Any]],
    *,
    round_no: int = 7,
) -> dict[str, Any]:
    rounds: dict[int, list[dict[str, Any]]] = {}
    for parent in parents:
        source_round = int(parent.get("source_round", parent.get("round", round_no)))
        rounds.setdefault(source_round, []).append(parent)
    return {
        "schema_version": "rubric-mined/v1",
        "task_key": task,
        "group": group,
        "rounds": [
            {"round": number, "hidden_parents": rounds[number]} for number in sorted(rounds)
        ],
        "notes": "synthetic fixture",
    }


def decomp_parent(parent_id: str, text: str, *, origin: str = "original", weight: float = 1) -> dict[str, Any]:
    return {
        "parent_id": parent_id,
        "source_point_id": parent_id,
        "parent_name": f"父项 {parent_id}",
        "parent_text": text,
        "origin": origin,
        "weight": weight,
        "atoms": [
            {
                "atom_id": f"{parent_id}.a01",
                "parent_id": parent_id,
                **atom_texts(parent_id),
                "evidence": ["state", "event"],
            }
        ],
    }


def decomposition_document(
    task: str,
    group: str,
    rounds: Sequence[dict[str, Any]],
    *,
    models: Sequence[str] = MODELS,
) -> dict[str, Any]:
    return {
        "schema_version": "rubric-decomposition/v1",
        "task_key": task,
        "group": group,
        "title": f"{task} 合成夹具",
        "models": list(models),
        "source": {},
        "rounds": list(rounds),
        "checks": {},
        "notes": "synthetic fixture",
    }


def scored_atom(atom_id: str, verdict: str) -> dict[str, Any]:
    return {"atom_id": atom_id, "verdict": verdict, "evidence": "synthetic fixture", "how": "both"}


def scored_parent(parent_id: str, verdicts: Sequence[str], *, origin: str = "original") -> dict[str, Any]:
    atoms = [scored_atom(f"{parent_id}.a{i + 1:02d}", verdict) for i, verdict in enumerate(verdicts)]
    measured = [VERDICT_VALUE[v] for v in verdicts if v in VERDICT_VALUE]
    if not measured:
        score: float | None = None
        verdict = "UNVERIFIABLE"
    else:
        score = round(sum(measured) / len(measured), 6)
        verdict = "PASS" if score >= 1.0 else ("FAIL" if score <= 0.0 else "PARTIAL")
    return {
        "parent_id": parent_id,
        "origin": origin,
        "parent_name": f"父项 {parent_id}",
        "verdict": verdict,
        "score": score,
        "atoms": atoms,
    }


def model_block(parents: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "run_status": "ok",
        "round_status": "scored",
        "parents": list(parents),
        "round_coverage": 1.0,
        "atom_coverage": 1.0,
        "notes": "synthetic fixture",
    }


def score_document(
    task: str,
    group: str,
    decomposition_file: str | Path,
    model_parents: Mapping[str, Sequence[dict[str, Any]]],
    *,
    harness: str = "arena-local-synthetic",
    spec_hash: str = "spec-synthetic-1",
) -> dict[str, Any]:
    return {
        "schema_version": "rubric-scoring/v1",
        "task_key": task,
        "group": group,
        "models": list(model_parents),
        "decomposition_file": str(decomposition_file),
        "harness": harness,
        "harness_id": harness,
        "harness_version": harness,
        "spec_hash": spec_hash,
        "rubric_spec_hash": spec_hash,
        "spec_fingerprint": spec_hash,
        "rounds": [{"round": 1, "models": {m: model_block(p) for m, p in model_parents.items()}}],
        "model_summary": {},
        "scoring_notes": "synthetic fixture; not a real scoring run",
    }


def default_mined_categories(count: int = 9) -> list[str]:
    mix = [
        "adversarial",
        "adversarial",
        "adversarial",
        "implicit_consistency",
        "implicit_consistency",
        "regression_break",
        "regression_break",
        "regression_break",
        "implicit_common_sense",
    ]
    return (mix * ((count + len(mix) - 1) // len(mix)))[:count]


class Stage1Case:
    def __init__(self, root: Path, mined: Path, config: dict[str, Any]) -> None:
        self.root = root
        self.mined = mined
        self.config = config

    def run(self) -> dict[str, Any]:
        from mining_module import gate_stage1

        return gate_stage1.run_stage1(task="T013", group="7组", mined_path=self.mined, config=self.config)


def build_stage1_case(
    tmp: Path,
    *,
    task: str = "T013",
    group: str = "7组",
    suggested: int = 9,
    parents: Sequence[dict[str, Any]],
    total_rounds: int = 7,
    round_no: int = 7,
) -> Stage1Case:
    root = tmp / "dataset"
    tools = root / "提交规范" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    (tools / "validate_submission.py").write_text(
        "import sys\nprint('0 error(s), 0 warning(s)')\nsys.exit(0)\n",
        encoding="utf-8",
    )
    suggestions = root / "挖掘评分点_逐题建议_20261026.md"
    suggestions.write_text(suggestion_markdown({(group, task): suggested}), encoding="utf-8")
    write_json(
        root / "分工包" / group / "提交" / "提交清单.json",
        {"group": group, "tasks": [{"key": task}]},
    )
    public_parents = [(f"C{r}#1", f"第 {r} 轮的公开父项要求 {r} 号交互流程") for r in range(1, 13)]
    rounds = [
        {
            "round": number,
            "parents": [decomp_parent(pid, text) for pid, text in public_parents],
            "hidden_parents": [],
        }
        for number in range(1, total_rounds + 1)
    ]
    write_json(
        root / "分工包" / group / "提交" / f"{task}.decomposition.json",
        decomposition_document(task, group, rounds),
    )
    mined_path = write_json(
        tmp / "mined" / f"{task}.mined.json",
        mined_document(task, group, materialize_evidence(tmp, parents), round_no=round_no),
    )

    from mining_module import gate_config

    config = gate_config.load_config(
        path=None,
        overrides={"dataset_root": str(root), "suggestions_path": str(suggestions)},
    )
    return Stage1Case(root, mined_path, config)


class Stage2Case:
    def __init__(
        self,
        root: Path,
        current: Path,
        history: Path | None,
        mined: Path,
        config: dict[str, Any],
    ) -> None:
        self.root = root
        self.current = current
        self.history = history
        self.mined = mined
        self.config = config

    def run(self) -> dict[str, Any]:
        from mining_module import gate_stage2

        return gate_stage2.run_stage2(
            task="T999",
            group="7组",
            score_current=self.current,
            score_history=self.history,
            mined_path=self.mined,
            config=self.config,
        )


def build_stage2_case(
    tmp: Path,
    *,
    task: str = "T999",
    group: str = "7组",
    public_ids: Sequence[str],
    mined_ids: Sequence[str],
    model_verdicts: Mapping[str, Mapping[str, Sequence[str]]],
    scored_mined_ids: Sequence[str] | None = None,
    history_verdicts: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    public_ids_by_round: Sequence[Sequence[str]] | None = None,
    earlier_round_verdicts: Mapping[str, Sequence[Mapping[str, Sequence[str]]]] | None = None,
    scored_rounds: Mapping[str, Sequence[int]] | None = None,
    mined_source_rounds: Mapping[str, int] | None = None,
    mined_verify_checkpoints: Mapping[str, Sequence[int]] | None = None,
    mined_tracks: Mapping[str, str] | None = None,
) -> Stage2Case:
    root = tmp / "dataset"
    models = list(model_verdicts)
    round_public_ids = [list(public_ids)] if public_ids_by_round is None else [list(ids) for ids in public_ids_by_round]
    if not round_public_ids or round_public_ids[-1] != list(public_ids):
        raise ValueError("public_ids_by_round 的最后一轮必须与 public_ids 一致")
    total_rounds = len(round_public_ids)
    if earlier_round_verdicts is not None and any(
        len(earlier_round_verdicts.get(model, ())) != total_rounds - 1 for model in models
    ):
        raise ValueError("每个模型都必须提供全部前轮 verdicts")
    source_by_id = {
        pid: (mined_source_rounds or {}).get(pid, total_rounds) for pid in mined_ids
    }
    verify_by_id = {
        pid: list((mined_verify_checkpoints or {}).get(pid, [source_by_id[pid]]))
        for pid in mined_ids
    }
    decomposition_rounds = []
    for round_index, round_ids in enumerate(round_public_ids):
        decomposition_rounds.append(
            {
                "round": round_index + 1,
                "parents": [
                    decomp_parent(pid, f"评分点：公开父项 {pid}\n判定标准：{pid} 的显式要求")
                    for pid in round_ids
                ],
                "hidden_parents": [],
            }
        )
    decomposition = decomposition_document(task, group, decomposition_rounds, models=models)
    decomp_path = write_json(
        root / "分工包" / group / "提交" / f"{task}.decomposition.json",
        decomposition,
    )
    scored_ids = set(mined_ids if scored_mined_ids is None else scored_mined_ids)

    def build_parents(
        verdicts: Mapping[str, Sequence[str]],
        round_ids: Sequence[str],
        *,
        round_no: int,
    ) -> list[dict[str, Any]]:
        parents = [scored_parent(pid, verdicts[pid], origin="original") for pid in round_ids]
        parents.extend(
            scored_parent(pid, verdicts[pid], origin="hidden")
            for pid in mined_ids
            if pid in scored_ids and round_no in verify_by_id[pid]
        )
        return parents

    current_doc = score_document(task, group, decomp_path, {})
    current_doc["models"] = models
    current_doc["rounds"] = []
    for model in models:
        allowed_rounds = set((scored_rounds or {}).get(model, range(1, total_rounds + 1)))
        for round_index, round_ids in enumerate(round_public_ids):
            round_no = round_index + 1
            if round_no not in allowed_rounds:
                continue
            is_final = round_index == total_rounds - 1
            verdicts = model_verdicts[model] if is_final else earlier_round_verdicts[model][round_index]
            while len(current_doc["rounds"]) < round_index + 1:
                current_doc["rounds"].append({"round": len(current_doc["rounds"]) + 1, "models": {}})
            current_doc["rounds"][round_index]["models"][model] = model_block(
                build_parents(verdicts, round_ids, round_no=round_no)
            )
    current_doc["rounds"] = [round_doc for round_doc in current_doc["rounds"] if round_doc["models"]]
    current = write_json(tmp / "scores" / f"{task}.score.current.json", current_doc)
    history = None
    if history_verdicts is not None:
        if total_rounds != 1:
            raise ValueError("多轮夹具不支持 history_verdicts")
        history_parents = {
            model: build_parents(history_verdicts[model], public_ids, round_no=1)
            for model in history_verdicts
        }
        history = write_json(
            tmp / "scores" / f"{task}.score.history.json",
            score_document(task, group, decomp_path, history_parents),
        )
    mined_parents = [
        mined_parent(
            pid,
            category=default_mined_categories(len(mined_ids))[index],
            track=(mined_tracks or {}).get(pid, "hidden_implicit"),
            text=f"评分点：挖掘父项 {pid}\n判定标准：{pid} 的边界要求",
            round_no=source_by_id[pid],
            verify_checkpoints=verify_by_id[pid],
        )
        for index, pid in enumerate(mined_ids)
    ]
    mined = write_json(
        tmp / "mined" / f"{task}.mined.json",
        mined_document(task, group, materialize_evidence(tmp, mined_parents), round_no=total_rounds),
    )

    from mining_module import gate_config

    config = gate_config.load_config(
        path=None,
        overrides={"dataset_root": str(root), "effective_min": 0.60, "delta_point_min": 0.10},
    )
    return Stage2Case(root, current, history, mined, config)


def checks_by_id(report: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(check.get("id")): check for check in report.get("checks") or [] if isinstance(check, dict)}


def check_status(report: Mapping[str, Any], check_id: str) -> str:
    checks = checks_by_id(report)
    if check_id not in checks:
        raise AssertionError(f"判定书缺少检查项 {check_id}；实际有 {sorted(checks)}")
    return str(checks[check_id].get("status"))


def check_metrics(report: Mapping[str, Any], check_id: str) -> dict[str, Any]:
    check = checks_by_id(report).get(check_id)
    if check is None:
        raise AssertionError(f"判定书缺少检查项 {check_id}")
    metrics = check.get("metrics")
    if not isinstance(metrics, dict):
        raise AssertionError(f"{check_id} 缺少 metrics 对象")
    return metrics
