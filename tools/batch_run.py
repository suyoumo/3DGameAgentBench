"""Run the dispatch over many frozen tasks, resumably, and print one summary table.

``tools/dispatch_run.py`` does ONE task and exits. A sweep over the corpus with it is a shell loop
with three failures that all look like "still running": a task that crashes kills the loop, a task
that hangs has no ceiling, and a re-run starts from zero. This is the sweep:

  * one JSON per task under ``--out-dir``, written atomically; an existing non-empty JSON is
    reused unless ``--force``, so an interrupted sweep resumes where it stopped;
  * a per-task wall budget (``--task-timeout``) and a sweep budget (``--total-budget``) that
    refuses to start a task it cannot finish;
  * a per-model-call ceiling (``--call-timeout``) with ``retries=1``, because the chat client's
    own default is a 30-minute timeout with six retries -- one measured dispatch sat at 0% CPU
    for 38 minutes with no output;
  * a flushed line before and after every task and around every model call, plus per-task
    coverage in the final table. A silent run is indistinguishable from a hung one.

Package layout (the frozen corpus)::

    <root>/<TASK>/<model>/<TASK>/<hbid>/inputs/cpNN.candidate.json
    <root>/<TASK>/<model>/<TASK>/<hbid>/game/cpNN/index.html

``--all`` discovers the ``TNNN``/``UNNN`` task directories. A task whose package is incomplete
(U009 in the current corpus) is recorded as crashed and the sweep continues.

What this file deliberately does differently from ``tools/dispatch_run.py``
--------------------------------------------------------------------------------
  * the checkpoint comes from the ``game/`` directory that actually exists, not from the
    lexicographically last candidate (a package can carry cp10 candidates and only game/cp07);
  * the seeded UNKNOWN row carries the atom's frozen dimension/category/role/contract and a
    readable case_text, instead of the hardcoded LOGIC/MECHANICS and the triage reason text;
  * the seed reason names the channel that is about to run. Seeding every atom with
    ``unplannable_adapter_route`` made the arrival bucket un-runnable: the arrival candidates
    filter only accepts ``precondition_unreachable``/``unmet_completion_precondition``;
  * every task is wrapped in a budget and a try/except, and its result is on disk before the
    next task starts.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

DEFAULT_PACKAGES_ROOT = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/"
                             "HardBench_54题_5模型/_local_eval_specs")
DEFAULT_SCAN = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/评估器优化/"
                    "instrumentation_scan_159.json")
DEFAULT_FIELD_SPECS = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/评估器优化/"
                           "state_field_spec")
# The minimal OpenAI-compatible client (`llm.py`) and its keys live beside the analysis tools,
# not in this repo. dispatch_run hardcodes the same directory.
DEFAULT_LLM_DIR = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/"
                       "评估点类型分析与评估器优化_20261127/tools")

TASK_RE = re.compile(r"^[TU]\d+$")
CP_RE = re.compile(r"cp(\d+)$")

# The UNKNOWN reason a seeded case carries. A channel's candidate filter reads this, so it must
# be a reason that channel accepts; otherwise the channel runs but sees zero atoms. Each string
# below is accepted by exactly ONE of the four runnable channels:
#   state   candidates  <- STATE_ROUTE_REASONS  ("unplannable_capacity" only here)
#   visual  candidates  <- VISUAL_REASONS       ("target_state_not_reached" is not in F3_REASONS)
#   f3      candidates  <- F3_REASONS           ("capture_failed" is not in VISUAL_REASONS)
#   arrival candidates  <- ARRIVAL_REASONS      ("precondition_unreachable" only here)
# Without that isolation a channel's cap is not a cap: dispatch_run.py seeds every atom with
# "unplannable_adapter_route", which the visual agent ALSO accepts, so a state atom the state
# channel failed would consume the visual agent's single allowed attempt.
# Atoms outside every bucket carry their triage gap name, which no channel accepts: a known gap
# is not offered to a channel that cannot decide it.
SEED_REASON = {
    "state": "unplannable_capacity",
    "visual_agent": "target_state_not_reached",
    "f3": "capture_failed",
    "arrival": "precondition_unreachable",
    "static": "F6_static",  # run_plan reports the static bucket but does not run it
}

_T0 = time.perf_counter()
_CHAT = None


class NoPackage(RuntimeError):
    pass


def log(message: str) -> None:
    """One flushed progress line. Every long step goes through here."""
    print(f"[{time.perf_counter() - _T0:7.1f}s] {message}", flush=True)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_import_paths(llm_dir: Path) -> None:
    for path in (str(REPO), str(REPO / "tools"), str(llm_dir)):
        if path not in sys.path:
            sys.path.insert(0, path)


def chat_client():
    """Import the external chat client lazily, so --help and a cached-only resume need no keys."""
    global _CHAT
    if _CHAT is None:
        try:
            from llm import chat
        except Exception as error:  # noqa: BLE001 - report the real cause
            raise RuntimeError(f"cannot import the chat client (--llm-dir / keys): "
                               f"{type(error).__name__}: {error}") from error
        _CHAT = chat
    return _CHAT


def parse_limits(text: str) -> dict[str, int]:
    limits: dict[str, int] = {}
    for piece in filter(None, (text or "").split(",")):
        key, sep, value = piece.partition("=")
        if not sep:
            raise ValueError(f"--limits entry {piece!r} is not channel=N")
        limits[key.strip()] = int(value)
    return limits


def parse_tasks(text: str) -> list[str]:
    tasks = [piece.strip() for piece in (text or "").split(",") if piece.strip()]
    if not tasks:
        raise SystemExit("--tasks is empty")
    return list(dict.fromkeys(tasks))


def discover_tasks(root: Path) -> list[str]:
    if not root.is_dir():
        raise SystemExit(f"--packages-root is not a directory: {root}")
    return sorted(path.name for path in root.iterdir()
                  if path.is_dir() and TASK_RE.match(path.name))


def resolve_packages(root: Path, task: str) -> tuple[list[dict], list[str]]:
    """Every usable frozen package for ``task``, plus why the unusable ones were rejected."""
    packages, problems = [], []
    for task_dir in sorted(root.glob(f"{task}/*/{task}")):
        model = task_dir.parent.name
        for hb in sorted(task_dir.glob("hb*")):
            game_dirs = [d for d in sorted((hb / "game").glob("cp*"))
                         if CP_RE.match(d.name) and (d / "index.html").is_file()]
            if not game_dirs:
                problems.append(f"{model}/{hb.name}: no game/cpNN/index.html")
                continue
            # The artifact that was actually frozen is the one under game/. Do not infer the
            # checkpoint from the candidate list: a package can keep older candidates around.
            game_dir = max(game_dirs, key=lambda d: int(CP_RE.match(d.name).group(1)))
            candidate = hb / "inputs" / f"{game_dir.name}.candidate.json"
            if not candidate.is_file():
                problems.append(f"{model}/{hb.name}: game/{game_dir.name} has no matching "
                                f"inputs/{game_dir.name}.candidate.json")
                continue
            packages.append({
                "task": task, "model": model, "hbid": hb.name, "path": hb,
                "checkpoint": game_dir.name,
                "checkpoint_number": int(CP_RE.match(game_dir.name).group(1)),
                "candidate": candidate, "game": game_dir,
            })
    return packages, problems


def choose_package(task: str, root: Path, model: str, scan_rows: list[dict]) -> dict:
    packages, problems = resolve_packages(root, task)
    if not packages:
        detail = "; ".join(problems[:3]) or "no <model>/<TASK>/hb* directory"
        raise NoPackage(f"no usable frozen package for {task} under {root}: {detail}")
    if model and model != "auto":
        matching = [p for p in packages if p["model"] == model]
        if not matching:
            available = sorted({p["model"] for p in packages})
            raise NoPackage(f"no package for model {model!r}; available: {available}")
        packages = matching
    else:
        # Same fairness rule as triage_evaluable: the model that exported the most state is the
        # best sample of what the task CAN export, but only if that model's package exists here.
        available = {p["model"] for p in packages}
        ranked = [row for row in scan_rows if row.get("model") in available]
        if ranked:
            best = max(ranked, key=lambda row: row.get("state_leaves") or 0)["model"]
            packages = [p for p in packages if p["model"] == best]
    return sorted(packages, key=lambda p: (p["checkpoint_number"], p["hbid"]))[-1]


def load_scan(path: Path) -> dict[str, list[dict]]:
    if not path.is_file():
        raise SystemExit(f"instrumentation scan not found: {path} (pass --scan)")
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot read --scan {path}: {error}") from error
    out: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if isinstance(row, dict) and row.get("task"):
            out[row["task"]].append(row)
    return out


def atom_text(atom: dict) -> str:
    """The human-readable check, built from the frozen template/contract (v5 has no `check`)."""
    template = atom.get("template") or {}
    contract = atom.get("contract") or {}
    pieces = [template.get("property"), template.get("observable"), contract.get("expected")]
    return " | ".join(str(p).strip() for p in pieces if p and str(p).strip())[:1000]


def seed_results(specification: dict, plan, triage_rows: list[dict],
                 dropped: dict[str, str] | None = None) -> list[dict]:
    """One UNKNOWN case per atom, in the shape the channels and parent_row expect.

    The batch scheduler is not the general pipeline, so there is no prior judgment to carry: every
    atom starts UNKNOWN and a channel replaces it only by deciding it. The metadata is the FROZEN
    atom's, not a placeholder: parent_row republishes dimension/category/role and merge() copies
    the frozen contract, so inventing "LOGIC"/"MECHANICS" here would relabel the rubric.
    """
    reason_by_atom = {atom_id: SEED_REASON[channel]
                      for channel, atom_ids in plan.buckets.items()
                      for atom_id in atom_ids}
    reason_by_atom.update(dropped or {})
    triage_by_atom = {row["atom_id"]: row for row in triage_rows}
    results = []
    for parent in specification["detailed_rubrics"]["rubrics"]:
        diagnostics = []
        for atom in parent.get("atoms") or []:
            atom_id = atom["id"]
            # An atom outside every bucket is a known gap: name the gap as its reason so no
            # channel candidate filter claims it.
            reason = reason_by_atom.get(atom_id)
            if reason is None:
                reason = triage_by_atom.get(atom_id, {}).get("channel") or "unclassified"
            diagnostic = {
                "id": f"{atom_id}/default", "atom_id": atom_id, "case_id": "default",
                "criterion_id": parent["criterion_id"],
                "status": "UNKNOWN", "judgment_completed": False,
                "unknown_reason": reason,
                "reasoning": "seeded for batch dispatch; a channel may replace this",
                "dimension": atom.get("dimension"), "category": atom.get("category"),
                "role": atom.get("role"), "case_text": atom_text(atom),
            }
            if atom.get("contract"):
                diagnostic["contract"] = atom["contract"]
            diagnostics.append(diagnostic)
        results.append({"criterion_id": parent["criterion_id"], "diagnostics": diagnostics})
    return results


def apply_limits(plan, limits: dict[str, int]) -> dict[str, str]:
    """Cap each channel's bucket and return the reason each dropped atom now carries.

    ``dispatch.run_plan`` passes ``max_atoms`` only to runners whose signature accepts it.
    ``recovery.recover`` (the scripted state route) accepts ``batch_size`` instead, so on this
    corpus ``--limits state=1`` was silently ignored by dispatch_run.py: the state channel ran
    every state atom. Truncating ``plan.buckets`` alone does not fix it either, because the
    channels pick candidates from the seeded diagnostics by reason, not from the plan. So the
    bucket is truncated AND the atoms over the cap are seeded with a reason no channel accepts.
    """
    dropped: dict[str, str] = {}
    for channel, atom_ids in list(plan.buckets.items()):
        cap = limits.get(channel)
        if cap is None:
            continue
        keep = max(cap, 0)
        plan.buckets[channel] = atom_ids[:keep]
        label = ("limit_not_attempted" if cap > 0 else "limit_disabled") + f":{channel}"
        for atom_id in atom_ids[keep:]:
            dropped[atom_id] = label
    return dropped


def task_prompt_for(package: dict, specification: dict) -> str:
    """The prompt that produced the frozen checkpoint, falling back to the parent texts."""
    trajectory = package["path"] / "inputs" / "trajectory.json"
    if trajectory.is_file():
        try:
            data = json.loads(trajectory.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        rounds = [r for r in data.get("rounds") or [] if isinstance(r, dict)]
        for round_ in rounds:
            if (round_.get("checkpoint") == package["checkpoint_number"]
                    and (round_.get("prompt") or "").strip()):
                return round_["prompt"][:12000]
        for key in ("task_prompt", "prompt"):
            if isinstance(data.get(key), str) and data[key].strip():
                return data[key][:12000]
        if rounds and (rounds[-1].get("prompt") or "").strip():
            return rounds[-1]["prompt"][:12000]
    parents = "\n".join(p.get("original_text") or ""
                        for p in specification["detailed_rubrics"]["rubrics"])
    return parents[:10000]


def prepare_task(task: str, package: dict, scan: dict, field_spec_root: Path,
                 limits: dict[str, int]) -> dict:
    """Load the frozen specification, classify its atoms, and seed the results.

    Everything here is local and fast, but it prints a line first: a task that dies while reading
    a package should be visible, not silent.
    """
    from triage_evaluable import classify_atom, field_names
    from app.services.lean_assertion import dispatch

    log(f"{task} loading {package['candidate'].name} "
        f"(model={package['model']}, hbid={package['hbid']})")
    try:
        specification = json.loads(package["candidate"].read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read frozen specification {package['candidate']}: {error}") from error
    rubrics = (specification.get("detailed_rubrics") or {}).get("rubrics") or []
    if not rubrics:
        raise ValueError(f"frozen specification has no detailed_rubrics.rubrics: "
                         f"{package['candidate']}")

    scan_rows = scan.get(task) or []
    if scan_rows:
        best = max(scan_rows, key=lambda row: row.get("state_leaves") or 0)
        exported = field_names(best)
        sample_model = best.get("model")
    else:
        exported = set()
        sample_model = None
        log(f"{task} WARNING no instrumentation scan row; state routing degrades to gaps")
    field_spec_path = field_spec_root / f"{task}.fields.json"
    field_spec = {}
    if field_spec_path.is_file():
        try:
            field_spec = json.loads(field_spec_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"cannot read field spec {field_spec_path}: {error}") from error

    triage_rows = []
    for parent in rubrics:
        for atom in parent.get("atoms") or []:
            if not atom.get("id"):
                raise ValueError(f"atom without id under {parent.get('criterion_id')}")
            triage_rows.append(classify_atom(atom, exported, field_spec))
    plan = dispatch.classify({}, triage_rows, task=task)
    summary = plan.summary()
    if summary["atoms"] != len(triage_rows):
        raise ValueError(f"plan counted {summary['atoms']} atoms for {len(triage_rows)} rows")
    # Keep the unlimited routing for the record: the capped plan below no longer shows it.
    plan_unlimited = summary
    log(f"{task} plan: atoms={summary['atoms']} evaluable={summary['evaluable']} "
        f"buckets={summary['buckets']} gaps={sum(summary['gaps'].values())}")
    dropped = apply_limits(plan, limits)
    if dropped:
        log(f"{task} limits applied: {len(dropped)} atom(s) over a channel cap are not "
            f"attempted; attempting buckets={plan.summary()['buckets']}")

    criteria = [{"id": parent["criterion_id"], "description": parent.get("original_text") or "",
                 "weight": parent.get("weight", 1)} for parent in rubrics]
    results = seed_results(specification, plan, triage_rows, dropped)
    seeded = sum(len(row["diagnostics"]) for row in results)
    if seeded != summary["atoms"]:
        raise ValueError(f"seeded {seeded} diagnostics for {summary['atoms']} atoms")

    # The atoms themselves, so a channel can read the frozen contract without re-walking the
    # specification (the static channel needs the atom's own text to pick a rule).
    atoms = []
    for parent in specification["detailed_rubrics"]["rubrics"]:
        for atom in parent.get("atoms") or []:
            atoms.append({**atom, "atom_id": atom.get("id"),
                          "parent_id": parent["criterion_id"],
                          "parent_text": parent.get("original_text") or ""})
    return {"task": task, "package": package, "specification": specification,
            "criteria": criteria, "plan": plan, "plan_unlimited": plan_unlimited,
            "results": results, "atoms": atoms,
            "task_prompt": task_prompt_for(package, specification),
            "scan_sample_model": sample_model}


def make_model_call(*, task: str, provider: str, call_timeout: int):
    """A per-call ceiling around an independent chat call, with ONE retry.

    The client's default is timeout=1800 and retries=6; a failing endpoint therefore occupies a
    slot for up to three hours before the sweep learns anything. ``retries=1`` is one attempt by
    the client's own range() semantics, and the outer wait_for is 30 s of slack for a stream that
    trickles past the socket timeout. Every call prints before and after, because a visual agent
    can make a dozen calls per atom and silence here is what a hang looks like.
    """
    chat = chat_client()
    calls = {"n": 0}

    async def model_call(messages, harness_id, timeout, images=None):
        calls["n"] += 1
        number = calls["n"]
        started = time.perf_counter()
        system = messages.get("system")
        user = (messages.get("messages") or [{}])[0].get("content") or ""
        if images:
            content = [{"type": "text", "text": user}]
            for path in images:
                with open(path, "rb") as handle:
                    content.append({"type": "image_url", "image_url": {
                        "url": "data:image/png;base64,"
                               + base64.b64encode(handle.read()).decode()}})
            payload = ([{"role": "system", "content": system}] if system else []) + [
                {"role": "user", "content": content}]
            json_mode = False
        else:
            payload = ([{"role": "system", "content": system}] if system else []) + [
                {"role": "user", "content": user}]
            json_mode = True
        log(f"{task} model call #{number} start: images={len(images or [])} "
            f"chars={len(user)} timeout={call_timeout}s")
        try:
            reply = await asyncio.wait_for(
                asyncio.to_thread(chat, provider, payload, max_tokens=16000,
                                  json_mode=json_mode, timeout=int(call_timeout), retries=1),
                timeout=float(call_timeout) + 30)
        except asyncio.TimeoutError:
            elapsed = time.perf_counter() - started
            log(f"{task} model call #{number} TIMEOUT after {elapsed:.1f}s "
                f"(ceiling {call_timeout}s + 30s slack)")
            raise RuntimeError(f"model call exceeded {call_timeout}s (call #{number})") from None
        except Exception as error:  # noqa: BLE001 - one call must not crash the channel loop
            elapsed = time.perf_counter() - started
            log(f"{task} model call #{number} FAILED after {elapsed:.1f}s: "
                f"{type(error).__name__}: {str(error)[:200]}")
            raise RuntimeError(f"model call failed after {elapsed:.1f}s: "
                               f"{type(error).__name__}: {error}") from error
        text = reply.get("text") or ""
        log(f"{task} model call #{number} done in {time.perf_counter() - started:.1f}s, "
            f"reply {len(text)} chars")
        return text

    return model_call


# channel -> (label, runner attribute on recovery, subdirectory under shot-root)
CHANNEL_ORDER = (
    # The agent+predicate route runs BEFORE the scripted one. Measured: the scripted route produced
    # 0 decisive verdicts on 12 atoms across four providers, each costing a full plan call. Running
    # the mechanical route first means the scripted one only sees what is genuinely left.
    ("state_agent", "agent: host-evaluated predicate", "recover_state_agent", "state-agent"),
    ("state", "scripted state assertion", "recover", None),
    ("visual_agent", "agent: state + screenshot", "recover_visual_agent", "visual"),
    ("f3", "agent: pure visual", "recover_f3", "f3"),
    ("arrival", "controller arrival", "recover_arrival", "arrival"),
)


def decided_count(results) -> int:
    """Atom cases with a published PASS/FAIL. Same rule as dispatch._decided."""
    total = 0
    for row in results or []:
        for part in row.get("diagnostics") or []:
            if part.get("atom_id") and part.get("status") in {"PASS", "FAIL"}:
                total += 1
    return total


def fuse_and_write_back(runs: list, wanted: set[str]) -> tuple[list, dict, int]:
    """Fuse independent runs per atom and write the fused status into the last run's rows.

    Same rule as ``dispatch.fuse`` (unanimous PASS/FAIL -> it; disagreement -> UNKNOWN). The only
    narrowing is ``wanted``: this channel may fuse its own atoms, never one an earlier channel
    already decided, because rewriting an earlier verdict as "fused from ..." would publish a
    result this channel never observed.
    """
    from app.services.lean_assertion import dispatch

    verdicts: dict[str, list[str]] = {}
    for out_results, _summary in runs:
        for row in out_results or []:
            for part in row.get("diagnostics") or []:
                atom_id, status = part.get("atom_id"), part.get("status")
                if atom_id in wanted and status in {"PASS", "FAIL", "UNKNOWN"}:
                    verdicts.setdefault(atom_id, []).append(status)
    fused = {atom_id: dispatch.fuse(values) for atom_id, values in verdicts.items()}
    final = runs[-1][0]
    decided = 0
    for row in final or []:
        for part in row.get("diagnostics") or []:
            atom_id = part.get("atom_id")
            if atom_id not in fused:
                continue
            verdict = fused[atom_id]
            if verdict["status"] in {"PASS", "FAIL"}:
                part["status"] = verdict["status"]
                part["judgment_completed"] = True
                part["unknown_reason"] = None
                part["reasoning"] = (str(part.get("reasoning") or "") +
                                     f" [fused from {len(verdicts[atom_id])} runs: "
                                     f"{','.join(verdicts[atom_id])}]")[:2000]
                decided += 1
            elif part.get("status") in {"PASS", "FAIL"}:
                # A run decided it and the runs disagreed: withdraw rather than pick a winner.
                part["status"] = "UNKNOWN"
                part["judgment_completed"] = False
                part["unknown_reason"] = verdict.get("unknown_reason") or "repeat_disagreement"
    return final, fused, decided


TERMINAL_STATUSES = {"PASS", "FAIL", "UNKNOWN"}


def atoms_detail(results) -> list[dict]:
    """One entry per atom: its id, terminal status, and the reason when it is UNKNOWN."""
    rows = []
    for row in results or []:
        for part in row.get("diagnostics") or []:
            atom_id = part.get("atom_id")
            if atom_id is None:
                continue
            rows.append({"atom_id": atom_id,
                         "status": part.get("status"),
                         "unknown_reason": part.get("unknown_reason"),
                         "judgment_completed": part.get("judgment_completed")})
    return rows


def dispatch_terminal(results, expected_atom_ids) -> dict:
    """Every expected atom must carry PASS, FAIL, or UNKNOWN with a non-empty reason.

    This is the deliverable check, stated as the user stated the goal: each scoring point of the
    final round produces a result. A gap bucket atom is expected too -- its "result" is the named
    reason it cannot be evaluated (a missing field, a transition that cannot be jumped to).
    """
    want = [str(a) for a in expected_atom_ids]
    seen, reasonless = {}, []
    for part in atoms_detail(results):
        status = part["status"]
        if status not in TERMINAL_STATUSES:
            seen.setdefault(part["atom_id"], None)
            continue
        seen[part["atom_id"]] = status
        if status == "UNKNOWN" and not str(part["unknown_reason"] or "").strip():
            reasonless.append(part["atom_id"])
    missing = [a for a in want if a not in seen or seen[a] is None]
    counts = {}
    for status in seen.values():
        if status:
            counts[status] = counts.get(status, 0) + 1
    return {"ok": not missing and not reasonless,
            "expected": len(want), "missing": missing, "reasonless": reasonless,
            "counts": counts,
            "detail": ("every atom has a terminal outcome"
                       if not missing and not reasonless else
                       f"{len(missing)} atom(s) with no outcome, "
                       f"{len(reasonless)} UNKNOWN without a reason")}

async def run_static_channel(results, plan, prepared, args, model_call):
    """Decide the plan's source-only atoms from the file itself. No browser, no model.

    Measured on the corpus: 215 source-only atoms, of which 3 are decidable by a mechanical search
    (Math.random absent x2, local three.js x1). The other 212 come back UNKNOWN with the reason a
    search cannot establish them -- which is the honest result, and better than reporting 0 decided
    because the channel never ran.

    This is deliberately NOT a scene plan with acquisition_mode="source": that route exists and is
    validated, but it pays for a plan, an audit and a judgment call to answer a question a string
    search answers exactly. A source atom that a search cannot settle needs a source-reading
    judgment with line citations, which is a different channel than this one.
    """
    from app.services.lean_assertion.determinism import judge_static, static_facts

    entry = Path(prepared["package"]["path"]) / "game" / prepared["package"]["checkpoint"] / "index.html"
    try:
        facts = static_facts(entry)
    except OSError as error:
        log(f"{prepared['task']} static: cannot read entry: {error}")
        for part in _parts(results):
            if part.get("atom_id") in set(plan.buckets.get("static") or []):
                part["unknown_reason"] = "source_unreadable"
                part["reasoning"] = f"the entry could not be read: {error}"[:300]
        return results, {"channel": "static", "requested": len(plan.buckets.get("static") or []),
                         "decided": 0, "error": f"OSError: {error}"[:200]}

    wanted = set(plan.buckets.get("static") or [])
    by_atom = {atom["atom_id"]: atom for atom in prepared.get("atoms") or []}
    source_text = entry.read_text(encoding="utf-8", errors="replace")
    decided = 0
    unruled = []
    for part in _parts(results):
        atom_id = part.get("atom_id")
        if atom_id not in wanted or part.get("status") in {"PASS", "FAIL"}:
            continue
        atom = by_atom.get(atom_id)
        if atom is None:
            continue
        verdict = judge_static(atom, facts)
        if verdict["status"] not in {"PASS", "FAIL"}:
            # The five hand-coded rules cover very few atoms (measured: 3 of 215). A source atom
            # that no rule matches is still searchable: the model proposes literal terms, and the
            # HOST's search decides -- never the model's self-reported verdict.
            unruled.append((part, atom))
            continue
        _write_static(part, verdict, facts)
        decided += 1

    if unruled:
        from app.services.lean_assertion.determinism import (apply_static_search,
                                                            static_search_prompt)
        for part, atom in unruled:
            try:
                reply = await _ask_static(model_call, atom, facts, source_text)
                # The guard is passed the atom so a runtime-shaped requirement is refused before
                # the search result is trusted -- 116 of 215 source-only atoms are mislabelled in
                # exactly this way.
                verdict = apply_static_search(reply, source_text, atom=atom)
            except Exception as error:  # noqa: BLE001 - one atom must not stop the channel
                verdict = {"status": "UNKNOWN", "unknown_reason": "static_search_failed",
                           "reasoning": f"{type(error).__name__}: {error}"[:300]}
            _write_static(part, verdict, facts)
            if verdict["status"] in {"PASS", "FAIL"}:
                decided += 1

    log(f"{prepared['task']} static: decided {decided} of {len(wanted)}")
    return results, {"channel": "static", "requested": len(wanted), "decided": decided,
                     "basis": "mechanical source search (rules) + host-verified term search",
                     "unruled_searched": len(unruled)}


def _write_static(part, verdict, facts):
    status = verdict["status"]
    part["status"] = status
    part["judgment_completed"] = status in {"PASS", "FAIL"}
    part["unknown_reason"] = None if status in {"PASS", "FAIL"} else (
        verdict.get("unknown_reason") or "static_rule_no_match")
    part["reasoning"] = str(verdict.get("reasoning") or "")[:1000]
    part["evidence_refs"] = ([{"kind": "source", "path": "index.html", "sha256": facts["sha1"],
                               "quote": facts["sha1"]}]
                             if status in {"PASS", "FAIL"} else [])
    if verdict.get("search_hits"):
        part["static_search"] = verdict["search_hits"]


async def _ask_static(model_call, atom, facts, source_text):
    """One model call that names search terms; the caller decides by searching."""
    from app.services.lean_assertion.determinism import (apply_static_search,  # noqa: F401
                                                        static_search_prompt)

    prompt = static_search_prompt(atom, facts, source_text=source_text)
    reply = await model_call({"messages": [{"role": "user", "content": prompt}]},
                             "static-search", 120)
    from app.services.lean_assertion import parse_model_json

    return parse_model_json(reply, "static search plan")


def _parts(results):
    for row in results or []:
        for part in row.get("diagnostics") or []:
            yield part

async def run_channels(prepared: dict, args: argparse.Namespace, model_call) -> dict:
    """Run the plan's channels in cost order, threading each channel's output into the next.

    This is ``dispatch.run_plan``'s job, done here because that function cannot do it:

      * ``run_repeated`` returns ``attempt()``'s bare results list when ``repeats <= 1``, but the
        call sites unpack two values (``results, rep = await run_repeated(...)``). Measured with a
        fake runner: one criteria row -> "not enough values to unpack", two rows -> ``results``
        becomes a single row dict (silent corruption), three or more -> "too many values to
        unpack". On the real corpus that is the ValueError every task crashed with at repeats=1;
      * ``attempt()`` only returns the new results, it never rebinds the outer ``results``, so even
        with the unpack fixed the channels would not see each other's decisions;
      * its fusion pass collects verdicts from EVERY atom in the results, so a second channel
        would relabel an atom the first channel decided as "fused from N runs".

    The runners themselves (``recovery.recover*``) and the fusion rule (``dispatch.fuse``) are
    used unchanged, so this is the same pipeline with correct plumbing.
    """
    from app.services.lean_assertion import recovery

    plan = prepared["plan"]
    task = prepared["task"]
    package = prepared["package"]
    results = prepared["results"]
    report: list[dict] = []
    if plan.buckets.get("static"):
        # The source route is the dedicated channel for source-only atoms: read the file, search
        # it, decide. It needs no browser and no model, so there is no reason to defer it to the
        # scene pipeline -- and deferring it meant these atoms were reported as decided=0 with a
        # note, which reads like "nothing to decide" when in fact nothing was tried.
        results, rep = await run_static_channel(results, plan, prepared, args, model_call)
        report.append(rep)
    common = dict(specification=prepared["specification"], criteria=prepared["criteria"],
                  source=package["game"], entry="index.html",
                  task_prompt=prepared["task_prompt"], model_call=model_call,
                  harness_id="batch-run", timeout=int(args.call_timeout))
    for channel, label, attribute, shot_subdir in CHANNEL_ORDER:
        atom_ids = plan.buckets.get(channel) or []
        if not atom_ids:
            continue
        runner = getattr(recovery, attribute)
        kwargs = dict(common)
        if shot_subdir:
            shot_dir = args.shot_root / task / shot_subdir
            shot_dir.mkdir(parents=True, exist_ok=True)
            kwargs["shot_root"] = shot_dir
        cap = args.limits.get(channel)
        if cap is not None:
            import inspect
            if "max_atoms" in inspect.signature(runner).parameters:
                kwargs["max_atoms"] = cap
        requested = len(atom_ids)
        log(f"{task} {channel}: starting {label} over {requested} atom(s), "
            f"repeats={args.repeats}")
        before = decided_count(results)
        try:
            if args.repeats <= 1:
                out_results, summary = await runner(results=results, **kwargs)
                results = out_results
                rep = {"channel": channel, "label": label, "requested": requested,
                       "decided": decided_count(results) - before,
                       "detail": {k: v for k, v in (summary or {}).items()
                                  if k in ("attempted", "decisive", "unavailable",
                                           "visual_agent_attempted", "f3_attempted",
                                           "arrival_attempted", "contract_rejected")}}
            else:
                runs = []
                for index in range(args.repeats):
                    log(f"{task} {channel}: repeat {index + 1}/{args.repeats} starting")
                    # Every repeat starts from the same seed: one run must not inform the next.
                    out_results, summary = await runner(results=results, **kwargs)
                    runs.append((out_results, summary))
                    log(f"{task} {channel}: repeat {index + 1}/{args.repeats} done, "
                        f"{decided_count(out_results)} decided so far")
                results, fused, channel_decided = fuse_and_write_back(runs, set(atom_ids))
                summary = runs[-1][1]
                rep = {"channel": channel, "label": label, "requested": requested,
                       "decided": channel_decided, "repeats": args.repeats,
                       "fused": fused,
                       "detail": {k: v for k, v in (summary or {}).items()
                                  if k in ("attempted", "decisive", "unavailable",
                                           "visual_agent_attempted", "f3_attempted",
                                           "arrival_attempted", "contract_rejected")}}
        except Exception as error:  # noqa: BLE001 - one channel must not stop the task
            log(f"{task} {channel}: FAILED {type(error).__name__}: {str(error)[:200]}")
            report.append({"channel": channel, "requested": requested, "decided": 0,
                           "error": f"{type(error).__name__}: {error}"[:400]})
            continue
        report.append(rep)
        log(f"{task} {channel}: decided {rep['decided']} of {requested}")
    # The invariant the user asked for -- "every scoring point produces a result" -- can only be
    # checked against the atoms themselves, so publish them. A count alone cannot distinguish
    # "all decided" from "some atoms vanished".
    # The expected set is EVERY declared atom, not just the ones the plan routed or rejected:
    # measured, drafting it from buckets+gaps gave expected=8 for a 74-atom task, so the check
    # passed while 66 atoms were unaccounted for. The seeds carry one diagnostic per atom, so the
    # results themselves are the authoritative list.
    expected = sorted({str(part.get("atom_id"))
                       for row in (results or [])
                       for part in (row.get("diagnostics") or [])
                       if part.get("atom_id") is not None})
    terminal = dispatch_terminal(results, expected)
    return {"plan": plan.summary(), "channels": report,
            "decided_total": decided_count(results),
            "terminal": terminal,
            "atoms_detail": atoms_detail(results)}


async def execute_task(prepared: dict, args: argparse.Namespace) -> dict:
    task = prepared["task"]
    log(f"{task} dispatch starting: repeats={args.repeats} limits={args.limits or 'all'} "
        f"call-timeout={args.call_timeout}s")
    return await run_channels(
        prepared, args,
        make_model_call(task=task, provider=args.provider, call_timeout=args.call_timeout))


def print_channels(task: str, channels: list[dict]) -> None:
    """One flushed line per channel, so "0 decided" is distinguishable from "never ran".

    ``dispatch.run_plan`` builds each row from the runner's summary but copies only a fixed key
    set; the state runner reports a hard failure as ``{"error": ...}`` and that key is dropped
    on the way into the report. So a channel that crashed and a channel that politely declined
    both show decided=0 here, and the honest thing is to print requested/decided plus whatever
    the detail carries, rather than invent an error.
    """
    for row in channels:
        detail = " ".join(f"{key}={value}" for key, value in (row.get("detail") or {}).items())
        note = row.get("error") or row.get("note") or ""
        log(f"{task} channel {row.get('channel')}: requested={row.get('requested')} "
            f"decided={row.get('decided')} {detail} {note}".rstrip())


def record_from_report(prepared: dict, report: dict, started: float,
                       args: argparse.Namespace) -> dict:
    package = prepared["package"]
    summary = prepared["plan"].summary()
    atoms = summary["atoms"]
    decided = int(report.get("decided_total") or 0)
    channel_errors = [f"{channel.get('channel')}: {channel.get('error')}"
                      for channel in report.get("channels") or [] if channel.get("error")]
    return {
        "task": prepared["task"],
        "status": "partial" if channel_errors else "ok",
        "error": None,
        "atoms": atoms,
        "decided_total": decided,
        "coverage": decided / atoms if atoms else 0.0,
        "routable_coverage": summary["coverage"],
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "checkpoint": package["checkpoint"],
        "model": package["model"],
        "hbid": package["hbid"],
        "package": str(package["path"]),
        "provider": args.provider,
        "repeats": args.repeats,
        "limits": args.limits,
        "call_timeout": args.call_timeout,
        "task_timeout": args.task_timeout,
        "scan_sample_model": prepared.get("scan_sample_model"),
        "plan": summary,
        "plan_unlimited": prepared.get("plan_unlimited"),
        "channels": report.get("channels") or [],
        "channel_errors": channel_errors,
        # The per-atom outcomes and the invariant result, so a reader (and the summary table) can
        # verify that no scoring point was silently dropped.
        "terminal": report.get("terminal"),
        "atoms_detail": report.get("atoms_detail") or [],
        "finished_at": iso_now(),
    }


def crash_record(task: str, error: str, started: float, args: argparse.Namespace,
                 package: dict | None = None, prepared: dict | None = None) -> dict:
    summary = prepared["plan"].summary() if prepared else None
    atoms = summary["atoms"] if summary else None
    return {
        "task": task, "status": "crashed", "error": error,
        "atoms": atoms, "decided_total": 0, "coverage": 0.0,
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "checkpoint": package["checkpoint"] if package else None,
        "model": package["model"] if package else None,
        "hbid": package["hbid"] if package else None,
        "package": str(package["path"]) if package else None,
        "provider": args.provider, "repeats": args.repeats, "limits": args.limits,
        "call_timeout": args.call_timeout, "task_timeout": args.task_timeout,
        "plan": summary or {}, "plan_unlimited": None, "channels": [],
        "channel_errors": [], "finished_at": iso_now(),
    }


def result_path(out_dir: Path, task: str) -> Path:
    return out_dir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', task)}.json"


def load_existing(path: Path, task: str) -> dict | None:
    """A saved result is reusable only when it parses and belongs to this task.

    The file is written atomically, so a non-empty file is normally complete. If it is not valid
    JSON anyway (killed mid-write by an older version, hand-edited), re-running is safer than
    treating garbage as a finished task.
    """
    if not path.is_file() or path.stat().st_size == 0:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        log(f"{task} WARNING saved result {path} is not valid JSON ({error}); re-running")
        return None
    if not isinstance(data, dict) or data.get("task") != task or not data.get("status"):
        log(f"{task} WARNING saved result {path} is not a batch result; re-running")
        return None
    return data


def save_record(path: Path, record: dict) -> None:
    """Atomic replace: a crash mid-write must not leave a file a resume would trust."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def summary_row(task: str, record: dict, reused: bool) -> dict:
    atoms = record.get("atoms")
    if atoms is None:
        atoms = (record.get("plan") or {}).get("atoms")
    decided = int(record.get("decided_total") or 0)
    coverage = decided / atoms if atoms else 0.0
    return {"task": task, "atoms": atoms, "decided": decided, "coverage": coverage,
            "status": record.get("status") or "unknown",
            "seconds": float(record.get("elapsed_seconds") or 0.0),
            "reused": reused, "error": record.get("error"),
            "channel_errors": record.get("channel_errors") or []}


def print_done(row: dict) -> None:
    atoms = "-" if row["atoms"] is None else str(row["atoms"])
    verb = "reused saved result" if row["reused"] else "done"
    log(f"{row['task']} {verb}: atoms={atoms} decided={row['decided']} "
        f"coverage={100 * row['coverage']:.1f}% status={row['status']} "
        f"work={row['seconds']:.1f}s")
    if row["reused"] and row["status"] == "crashed":
        log(f"{row['task']} note: the saved record is a crash; pass --force to retry it")


def print_summary(rows: list[dict], failures: dict[str, list[str]], wall: float) -> None:
    print()
    print(f"{'task':7} {'atoms':>6} {'decided':>8} {'coverage':>9} {'status':>9} "
          f"{'seconds':>8}")
    for row in rows:
        atoms = "-" if row["atoms"] is None else str(row["atoms"])
        coverage = f"{100 * row['coverage']:.1f}%" if row["atoms"] else "-"
        print(f"{row['task']:7} {atoms:>6} {row['decided']:8} {coverage:>9} "
              f"{row['status']:>9} {row['seconds']:8.1f}")
    known = [row for row in rows if row["atoms"]]
    atoms_total = sum(row["atoms"] for row in known)
    decided_total = sum(row["decided"] for row in known)
    coverage = decided_total / atoms_total if atoms_total else 0.0
    ran = sum(1 for row in rows if not row["reused"] and row["status"] != "skipped")
    reused = sum(1 for row in rows if row["reused"])
    crashed = sum(1 for row in rows if row["status"] == "crashed")
    skipped = sum(1 for row in rows if row["status"] == "skipped")
    unknown_atoms = sum(1 for row in rows if row["atoms"] is None)
    tail = f" atoms-unknown={unknown_atoms}" if unknown_atoms else ""
    print()
    print(f"totals: {len(rows)} task(s) | atoms={atoms_total} decided={decided_total} "
          f"coverage={100 * coverage:.1f}% | wall={wall:.1f}s | "
          f"ran={ran} reused={reused} crashed={crashed} skipped={skipped}{tail}")
    print()
    if failures:
        print("why tasks failed or were skipped (grouped):")
        for reason, tasks in sorted(failures.items(), key=lambda item: (-len(item[1]),
                                                                        item[0])):
            print(f"  {len(tasks):3}x {reason[:180]}")
            print(f"       {', '.join(tasks)}")
    else:
        print("failures: none")


def budget_skip(task: str, reason: str) -> dict:
    return {"task": task, "atoms": None, "decided": 0, "coverage": 0.0,
            "status": "skipped", "seconds": 0.0, "reused": False,
            "error": reason, "channel_errors": []}


async def run(args: argparse.Namespace) -> int:
    global _T0
    _T0 = time.perf_counter()
    ensure_import_paths(args.llm_dir)
    out_dir = args.out_dir
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"cannot create --out-dir {out_dir}: {error}", flush=True)
        return 2

    tasks = discover_tasks(args.packages_root) if args.all else parse_tasks(args.tasks)
    if not tasks:
        print(f"no tasks found under {args.packages_root}", flush=True)
        return 2
    log(f"sweep: {len(tasks)} task(s), out-dir={out_dir}, "
        f"task-timeout={args.task_timeout}s, "
        f"total-budget={args.total_budget or 'unlimited'}, force={args.force}")

    scan = load_scan(args.scan)
    rows: list[dict] = []
    failures: dict[str, list[str]] = defaultdict(list)
    budget_stop_announced = False

    for index, task in enumerate(tasks, start=1):
        path = result_path(out_dir, task)
        existing = None if args.force else load_existing(path, task)
        if existing is not None:
            row = summary_row(task, existing, reused=True)
            rows.append(row)
            print_done(row)
            # A reused crash or a reused partial record is still a failure the summary must
            # explain; otherwise a resumed sweep reports "failures: none" over a broken task.
            if row["status"] == "crashed":
                failures[str(existing.get("error"))].append(task)
            for channel_error in row["channel_errors"]:
                failures[str(channel_error)].append(task)
            continue

        if args.total_budget:
            remaining = args.total_budget - (time.perf_counter() - _T0)
            if remaining < args.task_timeout:
                rows.append(budget_skip(task, "total budget exhausted"))
                log(f"[{index}/{len(tasks)}] {task} skipped: total budget exhausted "
                    f"(remaining {remaining:.1f}s < task-timeout {args.task_timeout}s)")
                failures["total budget exhausted"].append(task)
                if not budget_stop_announced:
                    log(f"sweep stopping: no remaining task can fit in the total budget "
                        f"({args.total_budget}s)")
                    budget_stop_announced = True
                continue

        log(f"[{index}/{len(tasks)}] {task} starting")
        started = time.perf_counter()
        package = prepared = None
        try:
            package = choose_package(task, args.packages_root, args.model,
                                     scan.get(task) or [])
            prepared = prepare_task(task, package, scan, args.field_spec_root, args.limits)
            remaining_task = args.task_timeout - (time.perf_counter() - started)
            if remaining_task <= 0:
                raise asyncio.TimeoutError
            report = await asyncio.wait_for(execute_task(prepared, args),
                                            timeout=remaining_task)
            record = record_from_report(prepared, report, started, args)
            print_channels(task, record["channels"])
        except asyncio.TimeoutError:
            record = crash_record(
                task, f"TaskTimeout: wall budget --task-timeout={args.task_timeout}s exhausted",
                started, args, package=package, prepared=prepared)
        except Exception as error:  # noqa: BLE001 - one task must never stop the sweep
            record = crash_record(task, f"{type(error).__name__}: {error}", started, args,
                                  package=package, prepared=prepared)

        try:
            save_record(path, record)
        except OSError as error:
            log(f"{task} ERROR could not write {path}: {error}")

        row = summary_row(task, record, reused=False)
        rows.append(row)
        print_done(row)
        if record["status"] == "crashed":
            failures[str(record.get("error"))].append(task)
        for channel_error in record.get("channel_errors") or []:
            failures[channel_error].append(task)

    print_summary(rows, failures, time.perf_counter() - _T0)
    return 1 if any(row["status"] == "crashed" for row in rows) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="batch_run.py",
        description="Run the dispatch over many frozen tasks, resumably, and report coverage. "
                    "Existing non-empty results under --out-dir are reused unless --force. A "
                    "crashed task is recorded and the sweep continues. Exit code is 1 when any "
                    "task is recorded as crashed.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--tasks", help="comma-separated task ids, e.g. T023,T102")
    scope.add_argument("--all", action="store_true",
                       help="discover every TNNN/UNNN directory under --packages-root")
    parser.add_argument("--packages-root", type=Path, default=DEFAULT_PACKAGES_ROOT,
                        help="directory of frozen packages: <root>/<TASK>/<model>/<TASK>/<hbid>/")
    parser.add_argument("--out-dir", type=Path, required=True,
                        help="one JSON per task here; existing files are reused")
    parser.add_argument("--force", action="store_true",
                        help="re-run tasks whose JSON already exists (also retries crashed ones)")
    parser.add_argument("--model", default="auto",
                        help="package model to use, or 'auto' = the scan's richest-state model "
                             "that has a package")
    parser.add_argument("--task-timeout", type=int, default=1800,
                        help="wall-clock seconds allowed for one task")
    parser.add_argument("--total-budget", type=int, default=0,
                        help="wall-clock seconds for the whole sweep; 0 = unlimited. A task only "
                             "starts when the remaining budget covers --task-timeout")
    parser.add_argument("--call-timeout", type=int, default=180,
                        help="seconds per model call, passed to the chat client as timeout= "
                             "with retries=1")
    parser.add_argument("--repeats", type=int, default=1,
                        help="run each channel N times and fuse; 2+ is the honest setting")
    parser.add_argument("--provider", default="minimax",
                        help="chat provider name understood by llm.chat")
    parser.add_argument("--limits", default="",
                        help="channel=N,... to cap atoms per channel, e.g. "
                             "state=1,visual_agent=1,f3=0,arrival=0")
    parser.add_argument("--shot-root", type=Path, default=Path("/tmp/batch-shots"),
                        help="screenshots are kept under <shot-root>/<TASK>/")
    parser.add_argument("--scan", type=Path, default=DEFAULT_SCAN,
                        help="instrumentation scan JSON used to decide state coverage")
    parser.add_argument("--field-spec-root", type=Path, default=DEFAULT_FIELD_SPECS,
                        help="per-task <TASK>.fields.json directory")
    parser.add_argument("--llm-dir", type=Path, default=DEFAULT_LLM_DIR,
                        help="directory holding llm.py (the chat client)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.task_timeout <= 0:
        parser.error("--task-timeout must be > 0")
    if args.call_timeout <= 0:
        parser.error("--call-timeout must be > 0")
    if args.repeats < 1:
        parser.error("--repeats must be >= 1")
    if args.total_budget < 0:
        parser.error("--total-budget must be >= 0")
    try:
        args.limits = parse_limits(args.limits)
    except ValueError as error:
        parser.error(str(error))
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\ninterrupted: completed task files are saved; re-run without --force to resume",
              flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())
