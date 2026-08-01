"""human_review.py — suite 准入人审的 canonical 决议工具（admission gate 之一）。

用法：
    .venv/bin/python probe_longhorizon/human_review.py template --suite <id> [--force]
    .venv/bin/python probe_longhorizon/human_review.py check --suite <id> --item <key> \
        --answer yes|no|n/a [--note "..."]
    .venv/bin/python probe_longhorizon/human_review.py import-decisions --suite <id> <decisions.json>
    .venv/bin/python probe_longhorizon/human_review.py sign --suite <id> --reviewer <name> \
        --decision pass|fail [--note "..."]
    .venv/bin/python probe_longhorizon/human_review.py show --suite <id>

产物：probe_longhorizon/artifacts/admission/<suite>/human_review.json
（suite_admission.py 的 human_review gate 消费：没签=pending、签旧版 suite=stale、
fail=blocked、pass=gate 通过。）

设计：
- checklist 是固定的六类准入审点（来自审查文档），每项 answer ∈ {yes, no, n/a}，
  可带 note。sign --decision pass 前必须全部作答，且不允许留 "no"
  （"no" 要么修题、要么写 note 后 sign fail）。
- import-decisions 吸收 review.html（admission_review.py 工作台）导出的逐 finding
  决议 JSON，作为 finding 级证据附在决议文件里，不参与 gate 判定。
- sign 时把 suite_sha1 刷新为当前 suite.json 的哈希——签字认证的是"当前这版题"；
  之后 suite.json 再改动，聚合器会把该签字判 stale。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from probe_longhorizon.admission_schema import (
    admission_artifact_dir,
    suite_json_path,
    suite_sha1,
    write_json,
)

# 固定 checklist：题目准入人审的六类审点。question 文本随文件落盘，
# 让打开 JSON 的人不需要交叉引用文档就知道每项在问什么。
CHECKLIST_ITEMS: dict[str, str] = {
    "regression_signal_real":
        "第 k+1 轮是否真的迫使模型修改第 k 轮已建系统（而不是挂独立模块）？c3 有 bug 时 c1 的判据会 FAIL 吗？",
    "remove_has_dual_absence":
        "remove 轮是否同时具备字段缺席（state_fields_retired）与行为缺席（absence_assertions）双证据？缺一半是否有可接受的理由？",
    "numbers_specified_in_requirements":
        "断言依赖的每个数值（初始速度、判定窗、出场时刻表、== 精确值）是否都能在需求文本里找到？是否禁止了随机性？",
    "agent_only_criteria_necessary":
        "agent 模式断言是否 ≤2 条且 goal 可被 judge 用 browser_tool 稳定执行？能 det 的是否都 det 了？",
    "tests_real_gameplay_loop":
        "state_schema 字段是否锚定真实玩法闭环（lap/资源/波次/判定），而不是只服务判分的假遥测字段？",
    "disputed_rows_sampled":
        "实跑的 disputed rows / telemetry mismatch / 非 M3 变异幸存项是否已逐条抽查并出结论（判据缺陷修题，不刷分）？",
}

VALID_ANSWERS = {"yes", "no", "n/a"}
VALID_DECISIONS = {"pass", "fail"}


def review_path(suite_id: str, out_dir: Path | None = None) -> Path:
    return (out_dir or admission_artifact_dir(suite_id)) / "human_review.json"


def load_review(suite_id: str, out_dir: Path | None = None) -> dict:
    path = review_path(suite_id, out_dir)
    if not path.exists():
        raise FileNotFoundError(f"human review 文件不存在（先跑 template）: {path}")
    return json.loads(path.read_text())


def create_template(suite_id: str, out_dir: Path | None = None, force: bool = False) -> Path:
    """生成 pending 状态的决议模板。suite.json 必须存在（sha 是签字锚点）。"""
    if not suite_json_path(suite_id).exists():
        raise FileNotFoundError(f"suite 不存在: {suite_json_path(suite_id)}")
    path = review_path(suite_id, out_dir)
    if path.exists() and not force:
        raise FileExistsError(f"已存在决议文件（--force 覆盖）: {path}")
    payload = {
        "schema_version": 1,
        "suite_id": suite_id,
        "review_type": "admission",
        "suite_sha1": suite_sha1(suite_id),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reviewer": None,
        "reviewed_at": None,
        "suite_decision": "pending",
        "checklist": {
            key: {"question": question, "answer": None, "note": ""}
            for key, question in CHECKLIST_ITEMS.items()
        },
        "finding_decisions": [],
        "notes": [],
    }
    return write_json(path, payload)


def set_checklist_answer(suite_id: str, item: str, answer: str, note: str = "",
                         out_dir: Path | None = None) -> dict:
    if item not in CHECKLIST_ITEMS:
        raise KeyError(f"未知 checklist 项 {item!r}，合法项: {sorted(CHECKLIST_ITEMS)}")
    if answer not in VALID_ANSWERS:
        raise ValueError(f"answer={answer!r} 不合法（须 yes|no|n/a）")
    review = load_review(suite_id, out_dir)
    if review.get("suite_decision") != "pending":
        raise RuntimeError("决议已签字，不能再改 checklist（需要改请 template --force 重来）")
    entry = review["checklist"][item]
    entry["answer"] = answer
    if note:
        entry["note"] = note
    write_json(review_path(suite_id, out_dir), review)
    return review


def import_decisions(suite_id: str, decisions_file: Path, out_dir: Path | None = None) -> dict:
    """吸收 review.html 导出的逐 finding 决议（exportDecisions 的 JSON 格式）。"""
    data = json.loads(Path(decisions_file).read_text())
    decisions = data.get("decisions")
    if not isinstance(decisions, list):
        raise ValueError(f"{decisions_file} 不是 review.html 导出的决议格式（缺 decisions 数组）")
    review = load_review(suite_id, out_dir)
    mine = [d for d in decisions if d.get("suite") in (suite_id, None)]
    review["finding_decisions"] = mine
    review["notes"].append(
        f"imported {len(mine)} finding decision(s) from {Path(decisions_file).name} "
        f"(exported {data.get('exported', '?')})")
    write_json(review_path(suite_id, out_dir), review)
    return review


def sign(suite_id: str, reviewer: str, decision: str, note: str = "",
         out_dir: Path | None = None) -> dict:
    if decision not in VALID_DECISIONS:
        raise ValueError(f"decision={decision!r} 不合法（须 pass|fail）")
    if not reviewer or not reviewer.strip():
        raise ValueError("reviewer 不能为空——签字必须落名")
    review = load_review(suite_id, out_dir)

    if decision == "pass":
        unanswered = [k for k, v in review["checklist"].items() if v.get("answer") is None]
        if unanswered:
            raise RuntimeError(f"checklist 未答完，不能签 pass: {unanswered}")
        noes = [k for k, v in review["checklist"].items() if v.get("answer") == "no"]
        if noes:
            raise RuntimeError(f"checklist 存在 'no' 项 {noes}——要么修题重审，要么签 fail 并写明理由")

    review["reviewer"] = reviewer.strip()
    review["reviewed_at"] = datetime.now(timezone.utc).isoformat()
    review["suite_decision"] = decision
    # 签字锚定"当前这版题"：sign 时刷新 sha，之后 suite.json 改动即 stale。
    review["suite_sha1"] = suite_sha1(suite_id)
    if note:
        review["notes"].append(f"[{decision}] {note}")
    write_json(review_path(suite_id, out_dir), review)
    return review


def _print_review(review: dict) -> None:
    print(f"suite: {review['suite_id']}  decision: {review['suite_decision']}  "
          f"reviewer: {review.get('reviewer') or '—'}  sha: {review.get('suite_sha1')}")
    for key, entry in review.get("checklist", {}).items():
        mark = {None: "·", "yes": "✅", "no": "❌", "n/a": "➖"}.get(entry.get("answer"), "?")
        line = f"  {mark} {key}"
        if entry.get("note"):
            line += f" — {entry['note']}"
        print(line)
    if review.get("finding_decisions"):
        print(f"  finding decisions: {len(review['finding_decisions'])} 条（来自 review.html 导出）")
    for n in review.get("notes", []):
        print(f"  note: {n}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("template", help="生成 pending 决议模板")
    p.add_argument("--suite", required=True)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("check", help="回答一项 checklist")
    p.add_argument("--suite", required=True)
    p.add_argument("--item", required=True, choices=sorted(CHECKLIST_ITEMS))
    p.add_argument("--answer", required=True, choices=sorted(VALID_ANSWERS))
    p.add_argument("--note", default="")

    p = sub.add_parser("import-decisions", help="导入 review.html 的逐 finding 决议")
    p.add_argument("--suite", required=True)
    p.add_argument("decisions_file")

    p = sub.add_parser("sign", help="suite 级签字（pass 需 checklist 全答且无 no）")
    p.add_argument("--suite", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--decision", required=True, choices=sorted(VALID_DECISIONS))
    p.add_argument("--note", default="")

    p = sub.add_parser("show", help="查看当前决议状态")
    p.add_argument("--suite", required=True)

    a = ap.parse_args()
    try:
        if a.cmd == "template":
            path = create_template(a.suite, force=a.force)
            print(f"决议模板 → {path}")
            print("下一步：逐项 check 后 sign。checklist 项：")
            for key in CHECKLIST_ITEMS:
                print(f"  - {key}")
        elif a.cmd == "check":
            review = set_checklist_answer(a.suite, a.item, a.answer, a.note)
            _print_review(review)
        elif a.cmd == "import-decisions":
            review = import_decisions(a.suite, Path(a.decisions_file))
            _print_review(review)
        elif a.cmd == "sign":
            review = sign(a.suite, a.reviewer, a.decision, a.note)
            _print_review(review)
            print("已签字。跑 suite_admission.py 让 verdict 吸收本决议。")
        elif a.cmd == "show":
            _print_review(load_review(a.suite))
    except (FileNotFoundError, FileExistsError, KeyError, ValueError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
