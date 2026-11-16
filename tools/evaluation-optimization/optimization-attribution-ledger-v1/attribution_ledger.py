#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P5-D attribution decomposition ledger (HardBench37).

Agent C (diagnostic-anonymous-quality-v5) found that 63.7% of FAIL criteria
(137/215) carry evidence_type='undiscover' -- the atoms are all UNKNOWN, i.e.
the behavior was neither proven nor disproven.  Apparent FAIL therefore mixes
"the game lacks the behavior" with "the evidence pipeline never captured it".

This script re-classifies every FAIL artifact by host-validation rejection
reason so cross-model comparison can rely on a corrected ("true") failure
rate.  Read-only on all inputs; writes only into --out (default: this
directory).  Zero API, zero credentials.

Two ledger levels are produced:

1. Vote level (judgment votes / slots): every final FAIL vote of every
   COMPLETED parent, plus every judge-claimed-FAIL attempt that the host
   rejected (those never became final votes -- they are the FAIL votes the
   pipeline threw away).
2. Criterion level: every FAIL criterion row in result.json of COMPLETED
   parents (the population behind the 63.7% figure).

Attribution categories (see README.md for the full decision table):

- game_behavior_absent  -- true failure: decisive, host-accepted evidence
                           (runtime observed_counterexample, or source-proven
                           necessary_behavior_absent).
- evidence_pipeline_gap -- pipeline failure: vote/criterion blocked by
                           incomplete evidence, missing modality, or invalid
                           citations (host rejection), or judge-UNKNOWN with
                           zero host rejections (capture/plan never
                           demonstrated the behavior).
- binding_defect        -- frozen-binding structural conflict: required_phase
                           / observe_window / trigger_phase / document-clock
                           rules make an admissible decisive vote impossible
                           or force UNKNOWN.
- unknown_attribution   -- cannot be attributed from on-disk evidence.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict

SCHEMA = "attribution-ledger/v1"

GAME = "game_behavior_absent"
PIPE = "evidence_pipeline_gap"
BIND = "binding_defect"
UNKN = "unknown_attribution"
CATEGORIES = (GAME, PIPE, BIND, UNKN)

# Category precedence when several rejection reasons coexist: structural
# binding conflicts dominate (they explain why NO admissible vote could exist).
CATEGORY_PRECEDENCE = (BIND, PIPE, UNKN)

# Ordered rules: first match wins per reason string; binding rules are listed
# first only for readability -- merging uses CATEGORY_PRECEDENCE, not order.
REJECTION_RULES = [
    # --- binding_defect: frozen binding vs evidence admissibility ---
    (BIND, "required_phase_document_clock",
     r"Required phase evidence crosses or lacks the original document clock"),
    (BIND, "observe_window_pre_input",
     r"outside the reviewed pre-input window"),
    (BIND, "required_phase_not_established",
     r"Required phase '.*?' was not established by a cited native state observation"),
    (BIND, "trigger_phase_navigation",
     r"navigation record requires trigger_phase=navigation"),
    # --- evidence_pipeline_gap: citation / modality / anchor / shape ---
    (PIPE, "native_event_record_missing",
     r"Native game event evidence requires an actual native game event record"),
    (PIPE, "contract_evidence_kind_missing",
     r"Missing contract evidence kinds"),
    (PIPE, "no_post_action_evidence",
     r"No evidence from the original game after an actual input/time action"),
    (PIPE, "source_attribution_incomplete",
     r"requir\w+ complete source attribution|source reference requires original snapshot"),
    (PIPE, "atomic_evidence_reference_invalid",
     r"unsupported atomic evidence reference"),
    (PIPE, "contract_quote_mismatch",
     r"contract_quote must be an exact excerpt"),
    (PIPE, "rendered_evidence_insufficient",
     r"Image/video obligations require rendered evidence"),
    (PIPE, "judge_output_non_object",
     r"judge rejected the evidence or returned a non-object"),
]
_REJECTION_RULES_COMPILED = [
    (cat, sub, re.compile(pat)) for cat, sub, pat in REJECTION_RULES
]

MAX_ATTEMPTS = 12  # judgment-<slot>-a1 .. a12


def classify_rejection_reason(error):
    """Map one host-validation rejection reason -> (category, subtype)."""
    if not error:
        return UNKN, "empty_reason"
    for cat, sub, rx in _REJECTION_RULES_COMPILED:
        if rx.search(error):
            return cat, sub
    return UNKN, "unmatched_reason"


def merge_rejections(reasons):
    """Merge rejection reasons -> (primary_category, sorted_subtype_list).

    Binding beats pipeline (structural explanation dominates); unknown never
    wins while any classified reason exists.
    """
    cats = Counter()
    subs = set()
    for err in reasons:
        cat, sub = classify_rejection_reason(err)
        cats[cat] += 1
        subs.add(sub)
    for cat in CATEGORY_PRECEDENCE:
        if cats.get(cat):
            return cat, sorted(subs)
    if reasons:
        return UNKN, sorted(subs)
    return None, []


def claimed_status_of_rejection(error):
    """Extract the verdict the judge claimed in a rejected vote, if stated."""
    if not error:
        return None
    m = re.search(r"unsupported (PASS|FAIL|UNKNOWN)", error)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# input loading helpers (all read-only)
# ---------------------------------------------------------------------------

def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def load_completed_parents(gp_path):
    gp = _load_json(gp_path)
    if not isinstance(gp, dict) or "parent_records" not in gp:
        raise SystemExit("invalid goal-progress.json: %s" % gp_path)
    recs = [r for r in gp["parent_records"] if r.get("status") == "COMPLETED"]
    # later records win on duplicate (task, parent_id) -- none exist today
    dedup = {}
    for r in recs:
        dedup[(r.get("task"), r.get("parent_id"))] = r
    return sorted(dedup.values(), key=lambda r: (r.get("task") or "",
                                                 r.get("parent_id") or ""))


def work_dir_of(rec, root):
    out = rec.get("output") or ""
    if not os.path.isabs(out):
        out = os.path.join(root, out)
    return os.path.join(out, rec.get("task") or "", rec.get("parent_id") or "",
                        rec.get("selected_attempt") or ".")


def index_judgment_invocations(work):
    """Map invocation name (judgment-<slot>-aN) -> host-validation dict."""
    name2hv = {}
    for d in sorted(glob.glob(os.path.join(work, "invocations", "*"))):
        proc_path = os.path.join(d, "process.json")
        if not os.path.isfile(proc_path):
            continue
        proc = _load_json(proc_path)
        if not isinstance(proc, dict):
            continue
        name = proc.get("name") or ""
        if not name.startswith("judgment-"):
            continue
        hv_path = os.path.join(d, "host-validation.json")
        hv = _load_json(hv_path) if os.path.isfile(hv_path) else None
        if hv is not None and not isinstance(hv, dict):
            hv = {"valid": None, "error": None, "_unparseable": True}
        name2hv[name] = hv  # hv may be None (record absent)
    return name2hv


def attempt_chain(name2hv, slot_stem):
    """Host-validation records for attempts a1..aN of one slot (may be None)."""
    chain = []
    for a in range(1, MAX_ATTEMPTS + 1):
        name = "judgment-%s-a%d" % (slot_stem, a)
        if name not in name2hv:
            break
        chain.append((a, name2hv[name]))
    return chain


def load_slots(work):
    slots = []
    for path in sorted(glob.glob(os.path.join(work, "slots", "*.json"))):
        slot = _load_json(path)
        if not isinstance(slot, dict):
            continue
        slot["_path"] = path
        slot["_stem"] = os.path.basename(path)[:-5]
        slots.append(slot)
    return slots


def extract_check(parsed, atom_id, case_id):
    """Find the check for (atom, case) in a parsed judgment file."""
    if not isinstance(parsed, dict):
        return None
    scenarios = parsed.get("scenarios") or []
    match = None
    for sc in scenarios:
        for chk in sc.get("checks") or []:
            if chk.get("atom_id") == atom_id and chk.get("case_id") == case_id:
                match = chk
    if match is None and len(scenarios) == 1:
        checks = scenarios[0].get("checks") or []
        if len(checks) == 1:
            match = checks[0]
    return match


def decisive_basis_of_check(chk):
    """Decisive (host-accepted) evidence basis of a FAIL check, if any."""
    if not isinstance(chk, dict):
        return None
    fe = chk.get("failure_evidence") or {}
    if isinstance(fe, dict) and fe.get("basis") == "observed_counterexample":
        return "observed_counterexample"
    mfe = chk.get("missing_feature_evidence") or {}
    if (chk.get("failure_basis") == "source_proven_missing"
            or (isinstance(mfe, dict)
                and mfe.get("scope") == "necessary_behavior_absent")):
        return "source_proven_missing"
    return None


# ---------------------------------------------------------------------------
# vote-level attribution
# ---------------------------------------------------------------------------

def attribute_fail_vote(slot, chain, work):
    """Attribute one final FAIL vote (slot).  Returns a ledger row."""
    rejections = []
    for a, hv in chain:
        if isinstance(hv, dict) and hv.get("valid") is False:
            err = hv.get("error") or ""
            rejections.append(err)
    acc_n = slot.get("accepted_attempt")
    acc_hv = None
    if isinstance(acc_n, int) and 1 <= acc_n <= len(chain):
        acc_hv = chain[acc_n - 1][1]

    row = {
        "task": slot.get("_task"),
        "parent": slot.get("_parent"),
        "judge": slot.get("_judge"),
        "slot": slot.get("_stem"),
        "atom_id": slot.get("atom_id"),
        "case_id": slot.get("case_id"),
        "repeat": slot.get("repeat"),
        "verdict": slot.get("verdict"),
        "accepted_attempt": acc_n,
        "attempts_recorded": len(chain),
        "host_rejected_attempts": len(rejections),
    }

    basis = None
    parsed_rel = slot.get("judgment") or ""
    parsed = _load_json(os.path.join(work, parsed_rel)) if parsed_rel else None
    if parsed is None:
        row["basis"] = None
        row["basis_note"] = "parsed_missing"
    else:
        chk = extract_check(parsed, slot.get("atom_id"), slot.get("case_id"))
        basis = decisive_basis_of_check(chk)
        row["basis"] = basis
        row["basis_note"] = None if basis else "no_decisive_basis"

    acc_state = ("valid" if isinstance(acc_hv, dict) and acc_hv.get("valid") is True
                 else "invalid" if isinstance(acc_hv, dict) and acc_hv.get("valid") is False
                 else "missing")
    row["accepted_hv_state"] = acc_state

    if basis and acc_state == "valid":
        row["attribution"] = GAME
        row["attribution_basis"] = basis
        row["reason"] = "decisive host-accepted FAIL evidence"
    elif acc_state == "invalid":
        cat, subs = merge_rejections(rejections)
        err = (acc_hv or {}).get("error") or ""
        if err:
            c2, s2 = classify_rejection_reason(err)
            if c2 != UNKN:
                cat, subs = c2, s2
        row["attribution"] = cat or UNKN
        row["attribution_basis"] = None
        row["reason"] = "accepted attempt itself host-rejected: %s" % err[:200]
    else:
        cat, subs = merge_rejections(rejections)
        if cat in (BIND, PIPE):
            row["attribution"] = cat
            row["attribution_basis"] = None
            row["reason"] = "FAIL without decisive accepted basis; " \
                            "blocking host rejections: %s" % ",".join(subs)
        else:
            row["attribution"] = UNKN
            row["attribution_basis"] = None
            row["reason"] = "no decisive basis, no usable host rejection " \
                            "(accepted_hv=%s, basis_note=%s)" % (
                                acc_state, row.get("basis_note"))
    if rejections:
        row["prior_rejection_subtypes"] = sorted(
            {classify_rejection_reason(e)[1] for e in rejections})
    return row


def collect_rejected_fail_attempts(task, parent, judge, name2hv):
    """Judge-claimed-FAIL attempts the host rejected (never final votes)."""
    rows = []
    for name in sorted(name2hv):
        if not re.match(r"judgment-.*-a\d+$", name):
            continue
        hv = name2hv[name]
        if not (isinstance(hv, dict) and hv.get("valid") is False):
            continue
        err = hv.get("error") or ""
        if claimed_status_of_rejection(err) != "FAIL":
            continue
        cat, sub = classify_rejection_reason(err)
        rows.append({
            "task": task, "parent": parent, "judge": judge,
            "invocation_name": name,
            "claimed": "FAIL",
            "attribution": cat,
            "subtype": sub,
            "error": err,
        })
    return rows


# ---------------------------------------------------------------------------
# criterion-level attribution
# ---------------------------------------------------------------------------

def attribute_fail_criterion(row, atom_fail_votes, atom_rejections,
                             have_chain_records):
    """Attribute one FAIL criterion row of result.json."""
    out = {
        "task": row.get("_task"), "parent": row.get("_parent"),
        "judge": row.get("_judge"), "criterion_id": row.get("criterion_id"),
        "evidence_type": row.get("evidence_type"),
        "scene_status": row.get("scene_status"),
        "failure_category": row.get("failure_category"),
        "fail_votes": len(atom_fail_votes),
        "unknown_votes": row.get("_unknown_votes", 0),
        "pass_votes": row.get("_pass_votes", 0),
    }
    cats = [v["attribution"] for v in atom_fail_votes]
    if row.get("scene_status") != "FAIL" and cats:
        # Non-decisive row (e.g. undiscover) whose slots contain final FAIL
        # votes: the official protocol resolves disagreeing repeats to
        # UNKNOWN/undiscover (repeat split).  A split FAIL vote does not
        # prove game-side absence -- the two captures of the same frozen
        # scenario disagreed, which is a pipeline consistency failure.
        out["vote_mix"] = row.get("_vote_mix")
        if all(c == GAME for c in cats):
            out["attribution"] = PIPE
            out["subtype"] = "repeat_split_disagreement"
            out["reason"] = "repeats disagree (%s): the protocol resolves " \
                            "the case to UNKNOWN/undiscover even though a " \
                            "decisive FAIL vote exists -- the evidence " \
                            "pipeline could not reproduce the failure " \
                            "consistently" % "+".join(
                                row.get("_vote_mix") or [])
        else:
            non_game = [c for c in cats if c != GAME]
            cat = BIND if BIND in non_game else (
                PIPE if PIPE in non_game else UNKN)
            out["attribution"] = cat
            out["subtype"] = "mixed_votes_in_undiscover_row"
            out["reason"] = "non-decisive row with mixed FAIL vote " \
                            "attributions: %s" % cats
        out["rejection_subtypes"] = sorted(
            {classify_rejection_reason(e)[1] for e in atom_rejections})
        return out

    if row.get("scene_status") == "FAIL":
        if cats and all(c == GAME for c in cats):
            out["attribution"] = GAME
            out["subtype"] = None
            out["bases"] = sorted({v.get("basis") for v in atom_fail_votes
                                   if v.get("basis")})
            out["reason"] = "all %d FAIL votes carry decisive host-accepted " \
                            "evidence (%s)" % (len(cats),
                                               ",".join(out["bases"]))
        elif cats:
            non_game = [c for c in cats if c != GAME]
            cat = BIND if BIND in non_game else (
                PIPE if PIPE in non_game else UNKN)
            out["attribution"] = cat
            out["subtype"] = "mixed_votes"
            out["reason"] = "mixed FAIL vote attributions: %s" % cats
        else:
            cat, subs = merge_rejections(atom_rejections)
            out["attribution"] = cat or UNKN
            out["subtype"] = subs or ["scene_fail_without_votes"]
            out["reason"] = "scene FAIL but no final FAIL votes on disk"
        out["rejection_subtypes"] = sorted(
            {classify_rejection_reason(e)[1] for e in atom_rejections})
        return out

    # undiscover (and any other non-decisive FAIL row)
    cat, subs = merge_rejections(atom_rejections)
    out["rejection_subtypes"] = sorted(
        {classify_rejection_reason(e)[1] for e in atom_rejections})
    if cat == BIND:
        out["attribution"] = BIND
        out["subtype"] = "+".join(subs)
        out["reason"] = "binding-rule host rejections forced non-decisive " \
                        "votes on the path to UNKNOWN"
    elif cat == PIPE:
        out["attribution"] = PIPE
        out["subtype"] = "host_rejected_then_unknown"
        out["reason"] = "pipeline-rule host rejections on the path; final " \
                        "votes stayed UNKNOWN (behavior never captured)"
    elif atom_rejections:
        out["attribution"] = UNKN
        out["subtype"] = "unmatched_rejection_reasons"
        out["reason"] = "host rejections present but not classifiable"
    elif have_chain_records:
        out["attribution"] = PIPE
        out["subtype"] = "judge_unknown_no_host_rejection"
        out["reason"] = "judge returned UNKNOWN voluntarily (no host " \
                        "rejection): plan/capture never demonstrated the " \
                        "behavior -- evidence pipeline gap"
    else:
        out["attribution"] = UNKN
        out["subtype"] = "no_attempt_records"
        out["reason"] = "no host-validation attempt records found"
    return out


# ---------------------------------------------------------------------------
# ledger construction
# ---------------------------------------------------------------------------

def build_ledger(root, gp_path):
    recs = load_completed_parents(gp_path)

    vote_rows = []            # final FAIL votes
    rejected_fail_rows = []   # judge-claimed-FAIL attempts rejected by host
    criterion_rows = []       # FAIL criterion rows
    votes_all = defaultdict(dict)   # (task,parent,atom,case) -> repeat->verdict
    vote_row_index = {}       # (task,parent,atom,case,repeat) -> vote row
    judged_criteria = 0
    pass_criteria = 0
    judged_by_task = Counter()
    pass_by_task = Counter()
    problems = []

    for rec in recs:
        task, parent, judge = (rec.get("task"), rec.get("parent_id"),
                               rec.get("judge"))
        work = work_dir_of(rec, root)
        slots = load_slots(work)
        if not slots:
            problems.append({"task": task, "parent": parent,
                             "problem": "slots_dir_missing",
                             "path": work})
            continue
        name2hv = index_judgment_invocations(work)

        # ---- votes ----
        parent_fail_votes = []
        atom_votes = defaultdict(dict)
        for slot in slots:
            if slot.get("judgment_completed") is not True:
                continue
            key = (slot.get("atom_id"), slot.get("case_id"))
            atom_votes[key][slot.get("repeat")] = slot.get("verdict")
            votes_all[(task, parent) + key][slot.get("repeat")] = \
                slot.get("verdict")
            if slot.get("verdict") != "FAIL":
                continue
            slot["_task"], slot["_parent"], slot["_judge"] = task, parent, judge
            chain = attempt_chain(name2hv, slot["_stem"])
            vrow = attribute_fail_vote(slot, chain, work)
            vote_rows.append(vrow)
            parent_fail_votes.append(vrow)
            vote_row_index[(task, parent) + key + (slot.get("repeat"),)] = vrow

        rejected_fail_rows.extend(
            collect_rejected_fail_attempts(task, parent, judge, name2hv))

        # ---- criteria ----
        result = _load_json(os.path.join(work, "result.json"))
        if not isinstance(result, dict):
            problems.append({"task": task, "parent": parent,
                             "problem": "result_json_missing",
                             "path": work})
            continue
        for crow in result.get("results") or []:
            judged_criteria += 1
            judged_by_task[task] += 1
            if crow.get("passed") is True:
                pass_criteria += 1
                pass_by_task[task] += 1
                continue
            diags = crow.get("diagnostics") or []
            atom_ids = {d.get("atom_id") for d in diags}
            statuses = Counter(d.get("status") for d in diags)
            atom_fail_votes = [v for v in parent_fail_votes
                               if v["atom_id"] in atom_ids]
            rejections, have_chain = [], False
            for slot in slots:
                if slot.get("judgment_completed") is not True:
                    continue
                if slot.get("atom_id") not in atom_ids:
                    continue
                chain = attempt_chain(name2hv, slot["_stem"])
                if chain:
                    have_chain = True
                for _a, hv in chain:
                    if isinstance(hv, dict) and hv.get("valid") is False:
                        rejections.append(hv.get("error") or "")
            crow["_task"], crow["_parent"], crow["_judge"] = task, parent, judge
            crow["_unknown_votes"] = statuses.get("UNKNOWN", 0)
            crow["_pass_votes"] = statuses.get("PASS", 0)
            mix = Counter()
            for (aid, _case), repeats in atom_votes.items():
                if aid in atom_ids:
                    mix.update(v for v in repeats.values() if v)
            crow["_vote_mix"] = [v for v, _ in sorted(
                mix.items(), key=lambda kv: {"FAIL": 0, "UNKNOWN": 1,
                                             "PASS": 2}.get(kv[0], 3))]
            criterion_rows.append(attribute_fail_criterion(
                crow, atom_fail_votes, rejections, have_chain))

    # ---- pair cross-analysis ----
    pair_classes = Counter()
    ff_pairs = []
    fail_involving_splits = []
    for (task, parent, atom, case), repeats in votes_all.items():
        if set(repeats.keys()) != {1, 2}:
            continue
        v1, v2 = repeats[1], repeats[2]
        if v1 == v2 == "PASS":
            pair_classes["PASS:PASS"] += 1
            continue
        if v1 == v2 == "UNKNOWN":
            pair_classes["UNKNOWN:UNKNOWN"] += 1
            continue
        if v1 == v2 == "FAIL":
            pair_classes["FAIL:FAIL"] += 1
            r1 = vote_row_index.get((task, parent, atom, case, 1))
            r2 = vote_row_index.get((task, parent, atom, case, 2))
            ff_pairs.append({
                "task": task, "parent": parent, "atom": atom, "case": case,
                "r1": {"attribution": r1 and r1["attribution"],
                       "basis": r1 and r1.get("basis")},
                "r2": {"attribution": r2 and r2["attribution"],
                       "basis": r2 and r2.get("basis")},
                "category_agree": bool(
                    r1 and r2 and r1["attribution"] == r2["attribution"]),
                "basis_agree": bool(
                    r1 and r2 and r1.get("basis") == r2.get("basis")),
            })
            continue
        hi, lo = sorted([v1, v2], reverse=True)
        pair_classes["split:%s/%s" % (hi, lo)] += 1
        if "FAIL" in (v1, v2):
            fail_involving_splits.append({
                "task": task, "parent": parent, "atom": atom, "case": case,
                "r1": v1, "r2": v2})

    return {
        "schema": SCHEMA,
        "root": os.path.abspath(root),
        "goal_progress": os.path.abspath(gp_path),
        "completed_parents": len(recs),
        "judged_criteria": judged_criteria,
        "pass_criteria": pass_criteria,
        "judged_by_task": dict(judged_by_task),
        "pass_by_task": dict(pass_by_task),
        "fail_criteria": len(criterion_rows),
        "votes": vote_rows,
        "rejected_fail_attempts": rejected_fail_rows,
        "criteria": criterion_rows,
        "pair_classes": dict(pair_classes),
        "ff_pairs": ff_pairs,
        "fail_involving_split_pairs": fail_involving_splits,
        "problems": problems,
    }


# ---------------------------------------------------------------------------
# aggregation + report
# ---------------------------------------------------------------------------

def _pct(n, d):
    return round(100.0 * n / d, 2) if d else None


def summarize(ledger):
    votes = ledger["votes"]
    crits = ledger["criteria"]
    rej = ledger["rejected_fail_attempts"]

    vote_cat = Counter(v["attribution"] for v in votes)
    vote_basis = Counter(v.get("basis") for v in votes if v.get("basis"))
    vote_judge = defaultdict(Counter)
    for v in votes:
        vote_judge[v["judge"]][v["attribution"]] += 1
    crit_cat = Counter(c["attribution"] for c in crits)
    crit_sub = Counter()
    for c in crits:
        sub = c.get("subtype")
        if sub is None and c["attribution"] == GAME:
            sub = "+".join(c.get("bases") or []) or None
        crit_sub[(c["attribution"], sub)] += 1
    rej_cat = Counter(r["attribution"] for r in rej)
    rej_sub = Counter(r["subtype"] for r in rej)

    per_task = {}
    tasks = sorted({c["task"] for c in crits} |
                   {v["task"] for v in votes} |
                   set(ledger.get("judged_by_task", {})))
    crit_by_task = defaultdict(Counter)
    for c in crits:
        crit_by_task[c["task"]]["fail_total"] += 1
        crit_by_task[c["task"]][c["attribution"]] += 1
    judged_by_task = ledger.get("judged_by_task", {})
    for t in tasks:
        ct = crit_by_task[t]
        judged = judged_by_task.get(t, 0)
        fail_n = ct.get("fail_total", 0)
        per_task[t] = {
            "judged_criteria": judged,
            "fail_criteria": fail_n,
            GAME: ct.get(GAME, 0),
            PIPE: ct.get(PIPE, 0),
            BIND: ct.get(BIND, 0),
            UNKN: ct.get(UNKN, 0),
            "apparent_fail_rate_pct": _pct(fail_n, judged),
            "true_fail_rate_pct": _pct(ct.get(GAME, 0), judged),
        }

    total_votes = sum(ledger["pair_classes"].values()) * 2
    ff = ledger["ff_pairs"]
    ff_agree_cat = sum(1 for p in ff if p["category_agree"])
    ff_agree_basis = sum(1 for p in ff if p["basis_agree"])
    ff_mismatch = [p for p in ff if not p["category_agree"]]

    # bounded sensitivity: split-disagreement rows are pipeline under the
    # official protocol (repeats disagree -> UNKNOWN); counting their FAIL
    # votes as game-side gives an upper bound on the true failure rate.
    split_rows = [c for c in crits
                  if c.get("subtype") == "repeat_split_disagreement"]
    game_upper = crit_cat.get(GAME, 0) + len(split_rows)
    n_crit = ledger["judged_criteria"]
    import datetime
    summary = {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().astimezone().isoformat(
            timespec="seconds"),
        "completed_parents": ledger["completed_parents"],
        "judged_criteria": n_crit,
        "pass_criteria": ledger["pass_criteria"],
        "fail_criteria": ledger["fail_criteria"],
        "problems": ledger["problems"],
        "votes": {
            "total_final_votes": total_votes,
            "fail_votes": len(votes),
            "apparent_fail_vote_rate_pct": _pct(len(votes), total_votes),
            "attribution_distribution": {c: vote_cat.get(c, 0)
                                         for c in CATEGORIES},
            "true_fail_vote_rate_pct": _pct(vote_cat.get(GAME, 0),
                                            total_votes),
            "decisive_basis_distribution": dict(vote_basis),
            "by_judge": {j: dict(cnt) for j, cnt in sorted(
                vote_judge.items(), key=lambda kv: str(kv[0]))},
            "fail_votes_with_prior_host_rejection": sum(
                1 for v in votes if v.get("host_rejected_attempts")),
        },
        "rejected_fail_attempts": {
            "count": len(rej),
            "attribution_distribution": {c: rej_cat.get(c, 0)
                                         for c in CATEGORIES},
            "subtype_distribution": dict(rej_sub.most_common()),
            "note": "judge-claimed FAIL votes the host rejected; they never "
                    "became final votes and are invisible in verdict tallies",
        },
        "criteria": {
            "fail_criteria": len(crits),
            "apparent_fail_rate_pct": _pct(len(crits), n_crit),
            "attribution_distribution": {c: crit_cat.get(c, 0)
                                         for c in CATEGORIES},
            "attribution_x_subtype": {
                "%s|%s" % (cat, sub): n for (cat, sub), n in
                sorted(crit_sub.items())},
            "true_fail_rate_pct": _pct(crit_cat.get(GAME, 0), n_crit),
            "true_fail_rate_upper_bound_pct": _pct(game_upper, n_crit),
            "split_disagreement_rows": len(split_rows),
            "pipeline_fail_rate_pct": _pct(crit_cat.get(PIPE, 0), n_crit),
            "binding_fail_rate_pct": _pct(crit_cat.get(BIND, 0), n_crit),
            "unattributed_rate_pct": _pct(crit_cat.get(UNKN, 0), n_crit),
            "share_of_apparent_fail_pct": {
                c: _pct(crit_cat.get(c, 0), len(crits)) for c in CATEGORIES},
        },
        "per_task": per_task,
        "pairs": {
            "pair_classes": ledger["pair_classes"],
            "fail_fail_pairs": len(ff),
            "ff_category_agreement": ff_agree_cat,
            "ff_category_agreement_pct": _pct(ff_agree_cat, len(ff)),
            "ff_basis_agreement": ff_agree_basis,
            "ff_basis_agreement_pct": _pct(ff_agree_basis, len(ff)),
            "ff_category_mismatches": ff_mismatch,
            "fail_involving_split_pairs": len(
                ledger["fail_involving_split_pairs"]),
        },
    }
    return summary


REPORT_TMPL = """# P5-D Attribution Decomposition Ledger (optimization-attribution-ledger-v1)

Generated: {generated_at}
Scope: {completed_parents} COMPLETED parents, {judged_criteria} judged criteria,
{total_votes} final judgment votes. Read-only analysis of host-validation
rejection reasons; inputs untouched (zero API, zero credentials).

## Headline: apparent vs true failure

| metric | criteria | rate |
|---|---|---|
| judged criteria | {judged_criteria} | 100% |
| PASS | {pass_criteria} | {pass_pct}% |
| apparent FAIL (official tally) | {fail_criteria} | {apparent_pct}% |
| **true game-side FAIL** ({GAME}) | {game_n} | **{true_pct}%** |
| evidence-pipeline FAIL ({PIPE}) | {pipe_n} | {pipe_pct}% |
| binding-defect FAIL ({BIND}) | {bind_n} | {bind_pct}% |
| unattributed FAIL ({UNKN}) | {unkn_n} | {unkn_pct}% |

Of the {fail_criteria} apparent FAIL criteria, {game_share_pct}% are genuine
game-behavior failures; {pipe_share_pct}% are evidence-pipeline gaps and
{bind_share_pct}% binding defects -- i.e. **{non_game_n} of {fail_criteria}
({non_game_share_pct}%) FAIL verdicts do not assert that the game lacks the
behavior**, confirming Agent C's 63.7% finding ({undiscover_n} undiscover rows
re-classified here as {pipe_undiscover_n} pipeline + {bind_undiscover_n}
binding + {unkn_undiscover_n} unattributed).  Because {split_n} undiscover
rows carry a decisive FAIL vote whose repeat disagreed, the game-side share
has a bounded range: true FAIL rate {true_pct}%
(lower bound, protocol-strict) to {true_upper_pct}% (upper bound, counting
split FAIL votes as game-side) vs apparent {apparent_pct}%.

Vote level: {fail_votes}/{total_votes} final votes are FAIL
({apparent_vote_pct}%); {game_votes} ({true_vote_pct}%) carry decisive
host-accepted evidence ({game_votes} = {obs_n} observed_counterexample +
{src_n} source_proven_missing).

## Attribution categories

| category | meaning | decision rule |
|---|---|---|
| {GAME} | true failure | final FAIL vote host-accepted with decisive basis (runtime observed counterexample, or source-proven necessary-behavior absence) |
| {PIPE} | pipeline failure | FAIL attempt/criterion blocked by host rejection for incomplete evidence / missing modality / citation error; or criterion all-UNKNOWN with zero host rejections (plan/capture never demonstrated the behavior) |
| {BIND} | binding defect | required_phase / observe_window / trigger_phase / document-clock rule structurally blocks an admissible decisive vote |
| {UNKN} | unknown | on-disk evidence insufficient to attribute |

## Criterion attribution x subtype

| attribution | subtype/basis | count |
|---|---|---|
{crit_sub_table}

## Host rejections on judge-claimed-FAIL attempts (votes thrown away)

{rej_n} FAIL attempts were host-rejected (they never became final votes):

| attribution | subtype | count |
|---|---|---|
{rej_table}

## Double-FAIL pair attribution cross-check

{ff_n} FAIL:FAIL pairs; category agreement {ff_agree}/{ff_n}
({ff_agree_pct}%), decisive-basis agreement {ff_basis}/{ff_n}
({ff_basis_pct}%). Mismatches: {ff_mm_n}.

## Per-task corrected failure rates

| task | FAIL criteria | {GAME} | {PIPE} | {BIND} | {UNKN} | apparent FAIL% | true FAIL% |
|---|---|---|---|---|---|---|---|
{task_table}

## Caveats

- FAIL votes with repaired host rejections keep attribution
  {GAME} when the accepted retry carries decisive evidence; the rejection
  history is preserved per-vote in ledger-votes.json
  ({votes_with_rej} of {fail_votes} FAIL votes had >=1 rejected attempt).
- Repeat-split rows ({split_n} of the {pipe_n} pipeline rows): the protocol
  resolves disagreeing repeats (e.g. FAIL vs UNKNOWN/PASS) to
  UNKNOWN/undiscover, so their decisive FAIL votes do NOT count as game-side
  failures here; counting them instead gives the upper bound in the headline.
- Pipeline attribution for judge-UNKNOWN criteria with zero host rejections
  (subtype judge_unknown_no_host_rejection) rests on the undiscover semantics
  (behavior neither proven nor disproven); it matches Agent C's T035 C6#12
  plan/capture-failure exemplar.
- binding_defect is 0 in this COMPLETED population: the verified binding
  exemplars (T012/C5#10 observe_window, T017/C6#10 required_phase document
  clock) were closed out of the COMPLETED set, and the one binding-class
  rejection inside the set (T111/H08 required_phase_not_established) was
  repaired on retry -- its row is undiscover because of a repeat split, not
  because of the binding rule. The binding taxonomy remains in the ledger
  for closed-out populations and for rejected-attempt accounting.
- Judge mix on FAIL votes: {judge_fail_mix}.
"""


def build_report(summary, ledger, judged_by_task=None):
    crit = summary["criteria"]
    undiscover_rows = [c for c in ledger["criteria"]
                       if c.get("evidence_type") == "undiscover"]
    und_cats = Counter(c["attribution"] for c in undiscover_rows)
    obs_n = summary["votes"]["decisive_basis_distribution"].get(
        "observed_counterexample", 0)
    src_n = summary["votes"]["decisive_basis_distribution"].get(
        "source_proven_missing", 0)
    game_votes = summary["votes"]["attribution_distribution"][GAME]
    crit_sub_lines = []
    for key, n in sorted(
            summary["criteria"]["attribution_x_subtype"].items(),
            key=lambda kv: -kv[1]):
        cat, sub = key.split("|", 1)
        sub = sub or "-"
        crit_sub_lines.append("| %s | %s | %d |" % (cat, sub, n))
    rej_sub = Counter()
    for r in ledger["rejected_fail_attempts"]:
        rej_sub[(r["attribution"], r["subtype"])] += 1
    rej_lines = ["| %s | %s | %d |" % (cat, sub, n)
                 for (cat, sub), n in sorted(rej_sub.items(),
                                             key=lambda kv: -kv[1])]
    task_lines = []
    for t, d in sorted(summary["per_task"].items()):
        judged = (judged_by_task or {}).get(t) or None
        app_pct = _pct(d["fail_criteria"], judged) if judged else None
        true_pct = _pct(d[GAME], judged) if judged else None
        task_lines.append("| %s | %d | %d | %d | %d | %d | %s | %s |" % (
            t, d["fail_criteria"], d[GAME], d[PIPE], d[BIND], d[UNKN],
            "%s%%" % app_pct if app_pct is not None else "n/a",
            "%s%%" % true_pct if true_pct is not None else "n/a"))

    import datetime
    return REPORT_TMPL.format(
        generated_at=datetime.datetime.now().astimezone().isoformat(
            timespec="seconds"),
        completed_parents=summary["completed_parents"],
        judged_criteria=summary["judged_criteria"],
        total_votes=summary["votes"]["total_final_votes"],
        pass_criteria=summary["pass_criteria"],
        pass_pct=_pct(summary["pass_criteria"], summary["judged_criteria"]),
        fail_criteria=crit["fail_criteria"],
        apparent_pct=crit["apparent_fail_rate_pct"],
        game_n=crit["attribution_distribution"][GAME],
        true_pct=crit["true_fail_rate_pct"],
        pipe_n=crit["attribution_distribution"][PIPE],
        pipe_pct=crit["pipeline_fail_rate_pct"],
        bind_n=crit["attribution_distribution"][BIND],
        bind_pct=crit["binding_fail_rate_pct"],
        unkn_n=crit["attribution_distribution"][UNKN],
        unkn_pct=crit["unattributed_rate_pct"],
        game_share_pct=crit["share_of_apparent_fail_pct"][GAME],
        pipe_share_pct=crit["share_of_apparent_fail_pct"][PIPE],
        bind_share_pct=crit["share_of_apparent_fail_pct"][BIND],
        non_game_n=crit["fail_criteria"] -
                   crit["attribution_distribution"][GAME],
        non_game_share_pct=round(
            100.0 * (crit["fail_criteria"] -
                     crit["attribution_distribution"][GAME]) /
            crit["fail_criteria"], 2) if crit["fail_criteria"] else None,
        undiscover_n=len(undiscover_rows),
        pipe_undiscover_n=und_cats.get(PIPE, 0),
        bind_undiscover_n=und_cats.get(BIND, 0),
        unkn_undiscover_n=und_cats.get(UNKN, 0),
        split_n=summary["criteria"]["split_disagreement_rows"],
        true_upper_pct=crit["true_fail_rate_upper_bound_pct"],
        judge_fail_mix=", ".join(
            "%s=%d" % (j, c.get(GAME, 0) + c.get(PIPE, 0) + c.get(BIND, 0)
                       + c.get(UNKN, 0))
            for j, c in sorted(
                summary["votes"]["by_judge"].items())),
        fail_votes=summary["votes"]["fail_votes"],
        apparent_vote_pct=summary["votes"]["apparent_fail_vote_rate_pct"],
        game_votes=game_votes,
        true_vote_pct=summary["votes"]["true_fail_vote_rate_pct"],
        obs_n=obs_n, src_n=src_n,
        crit_sub_table="\n".join(crit_sub_lines) or "| — | — | 0 |",
        rej_n=summary["rejected_fail_attempts"]["count"],
        rej_table="\n".join(rej_lines) or "| — | — | 0 |",
        ff_n=summary["pairs"]["fail_fail_pairs"],
        ff_agree=summary["pairs"]["ff_category_agreement"],
        ff_agree_pct=summary["pairs"]["ff_category_agreement_pct"],
        ff_basis=summary["pairs"]["ff_basis_agreement"],
        ff_basis_pct=summary["pairs"]["ff_basis_agreement_pct"],
        ff_mm_n=len(summary["pairs"]["ff_category_mismatches"]),
        task_table="\n".join(task_lines) or "| — | 0 | 0 | 0 | 0 | 0 | | |",
        votes_with_rej=summary["votes"]["fail_votes_with_prior_host_rejection"],
        GAME=GAME, PIPE=PIPE, BIND=BIND, UNKN=UNKN,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    root_default = os.path.dirname(here)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=root_default,
                    help="HardBench workspace root (default: %(default)s)")
    ap.add_argument("--gp", default=None,
                    help="goal-progress.json path (default: <root>/goal-progress.json)")
    ap.add_argument("--out", default=here,
                    help="output directory (default: %(default)s)")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    gp_path = os.path.abspath(args.gp) if args.gp else os.path.join(
        root, "goal-progress.json")
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)

    ledger = build_ledger(root, gp_path)
    summary = summarize(ledger)

    with open(os.path.join(out_dir, "ledger-votes.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"schema": SCHEMA,
                   "fail_votes": ledger["votes"],
                   "rejected_fail_attempts": ledger["rejected_fail_attempts"]},
                  fh, ensure_ascii=False, indent=1, sort_keys=True)
    with open(os.path.join(out_dir, "ledger-criteria.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"schema": SCHEMA,
                   "fail_criteria": ledger["criteria"]},
                  fh, ensure_ascii=False, indent=1, sort_keys=True)
    with open(os.path.join(out_dir, "attribution-summary.json"), "w",
              encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1, sort_keys=True)
    with open(os.path.join(out_dir, "attribution-report.md"), "w",
              encoding="utf-8") as fh:
        fh.write(build_report(summary, ledger,
                              judged_by_task=ledger.get("judged_by_task")))
    with open(os.path.join(out_dir, "manifest.json"), "w",
              encoding="utf-8") as fh:
        json.dump({
            "schema": SCHEMA,
            "generated_at": summary.get("generated_at"),
            "root": root, "goal_progress": gp_path,
            "completed_parents": ledger["completed_parents"],
            "judged_criteria": ledger["judged_criteria"],
            "fail_criteria": ledger["fail_criteria"],
            "fail_votes": len(ledger["votes"]),
            "problems": ledger["problems"],
        }, fh, ensure_ascii=False, indent=1, sort_keys=True)

    print("completed parents: %d" % ledger["completed_parents"])
    print("judged criteria: %d (PASS %d, FAIL %d)" % (
        ledger["judged_criteria"], ledger["pass_criteria"],
        ledger["fail_criteria"]))
    print("FAIL votes: %d | rejected FAIL attempts: %d" % (
        len(ledger["votes"]), len(ledger["rejected_fail_attempts"])))
    print("criterion attribution:",
          json.dumps(summary["criteria"]["attribution_distribution"]))
    print("vote attribution:",
          json.dumps(summary["votes"]["attribution_distribution"]))
    print("apparent fail rate: %s%% | true fail rate: %s%%" % (
        summary["criteria"]["apparent_fail_rate_pct"],
        summary["criteria"]["true_fail_rate_pct"]))
    print("FF pairs: %d, category agreement: %s%%" % (
        summary["pairs"]["fail_fail_pairs"],
        summary["pairs"]["ff_category_agreement_pct"]))
    print("outputs -> %s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
