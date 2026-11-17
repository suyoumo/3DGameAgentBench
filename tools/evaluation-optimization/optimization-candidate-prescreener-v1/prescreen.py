#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Candidate static pre-screener (optimization doc P0-B).

Six zero-API static checks over a HardBench35/37 candidate parent directory
(e.g. ``output-minimax-t027-c7-11-v93/T027/C7#11``) BEFORE spending a
first-review model call.  Goal: compress the ~70% first-review rejection rate
below 30% by catching the recurring, mechanically-decidable rejection classes
in advance.

Checks (precedent in brackets):
  C1 quote exactness      - every ``exact quote:`` in source_evidence must be a
                            byte-exact substring of the pinned source; cited
                            artifact paths must exist.  [H02 v87 rejection
                            issue 2: S13/S14/S21 joined lines with spaces;
                            H02 v88 repair verified 22/22 exact; T027 v93
                            issue 6: unsupplied offline-runs/ artifact]
  C2 instrumentation lint - (a) load-time wrapping/mutation of native engine
                            functions [T027 v93 issue 1 createWorld wrapper];
                            (b) per-frame / event-drain anchored adapter hooks
                            [T021/H02 v88 issue 1 & T021/H12 v92 issue 2
                            "adapter may not add hooks or per-frame logging";
                            divergence note: C5#7 trio v82-v85 reviews allowed
                            an inert read-only bounded clone].
  C3 source-geometry rules - extensible rule framework + proven rules:
                            GEO-001 broadside bearing vs gunArcDeg
                            [T012/H12 v90 issue 1: bearing 301.4deg vs port
                            beam 270deg exceeds the 30deg arc];
                            GEO-002 asserted geometry constant vs source
                            [T021/H12 v92 issue 1: POST_Z 4.525 vs source
                            net-post cylinders at z=+/-5.4];
                            ACQ-003 input-reset throttle gap
                            [T017/C6#1 v95 issue 1: source classifyRace
                            clears keys on every post-race Enter; plan holds
                            KeyW exactly once across 6 Enters].
  C4 evidence-kind coverage - per-atom spec evidence kinds must be readable
                            from the observe_js / sample_observe_js /
                            frame_state_paths projection; native persistent
                            event log must actually be read
                            [T151 v74/v75: window.__arena_state.log exported
                            but projection never read it; H02 key-name
                            rally/rally_state mismatch class]; plus cadence
                            rules (逐帧 vs host sampler ms; 每0.1s gaps).
  C5 fixture permission boundary - presets only within the frozen case text's
                            permitted items [T012/H12 v90 issue 2: S.ai=null
                            beyond the 仅预置舰位/朝向/速度/帆档/链弹/堵漏
                            whitelist; T027 v93 issue 2: panicT=-303 is not a
                            source-reachable state (init 0, only += dt)].
  C6 image-moment coverage - screenshot actions must cover the key fact window
                            [T012/H09 v85 rejection issue 2: images only
                            before firing / at press / after the terminal
                            4 s wait - flight never shot; v87 fix added the
                            native per-frame channel + finer action grid].

Read-only on all historical outputs.  Writes only the JSON/text report given
via --json/--out.  Exit codes: 0 = PASS/NOTE/WARN (fully verified),
1 = FAIL, 2 = usage/loading error, 3 = no FAIL but some checks were SKIPped
as unverifiable (report flag SKIPPED_NONVERIFIABLE, e.g. spec_unavailable).

Spec-unavailable semantics (anonymous review v3, finding C-P6): checks whose
inputs are derived from the task spec (C4 evidence-kind coverage, C5 strict
whitelist scope, C6 image-moment scope) emit an explicit SKIP finding with
reason "spec_unavailable" instead of silently vacuous PASS stats; the report
carries flags=["SKIPPED_NONVERIFIABLE"] and the CLI exits 3 so no gate can
mistake "could not verify" for "verified green".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys

SEV_PASS, SEV_NOTE, SEV_SKIP, SEV_WARN, SEV_FAIL = "PASS", "NOTE", "SKIP", "WARN", "FAIL"
_SEV_ORDER = {SEV_PASS: 0, SEV_NOTE: 1, SEV_SKIP: 2, SEV_WARN: 3, SEV_FAIL: 4}
FLAG_SKIPPED_NONVERIFIABLE = "SKIPPED_NONVERIFIABLE"
SPEC_UNAVAILABLE = "spec_unavailable"


class Finding:
    def __init__(self, check, rule, severity, summary, evidence=None, precedent=""):
        self.check, self.rule, self.severity = check, rule, severity
        self.summary, self.evidence, self.precedent = summary, list(evidence or []), precedent

    def as_dict(self):
        return {
            "check": self.check, "rule": self.rule, "severity": self.severity,
            "summary": self.summary, "evidence": self.evidence, "precedent": self.precedent,
        }


def worst(findings):
    sev = SEV_PASS
    for f in findings:
        if _SEV_ORDER[f.severity] > _SEV_ORDER[sev]:
            sev = f.severity
    return sev


# --------------------------------------------------------------------------
# loading helpers
# --------------------------------------------------------------------------

class CandidateCtx:
    """Everything the checks need, loaded once, read-only."""

    def __init__(self, parent_dir):
        self.parent_dir = os.path.abspath(parent_dir)
        self.parent_name = os.path.basename(self.parent_dir)
        self.task_id, self.criterion_id = self._parse_ids()
        self.candidate = self._load_json("candidate.json")
        self.frozen_parent = self._load_json_opt("frozen-parent.json")
        self.source_files = self._load_sources()
        self.source_text = {p: t for p, t in self.source_files.items()}
        self._source_file_paths = sorted(self.source_files)
        self._spec_load_detail = None
        self.spec = self._load_spec()
        self.atom_kinds = self._atom_kinds()
        self.atom_cases = self._atom_cases()
        self._sha_memo = {}

    # -- paths ------------------------------------------------------------
    def _parse_ids(self):
        crit = self.parent_name if re.fullmatch(r"[CH]\d+(?:#\d+)?", self.parent_name) else ""
        task = ""
        for seg in self.parent_dir.split(os.sep):
            if re.fullmatch(r"T\d{3}", seg):
                task = seg
        return task, crit

    def _load_json(self, name):
        p = os.path.join(self.parent_dir, name)
        if not os.path.exists(p):
            raise FileNotFoundError("missing %s under %s" % (name, self.parent_dir))
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)

    def _load_json_opt(self, name):
        try:
            return self._load_json(name)
        except FileNotFoundError:
            return None

    def _load_sources(self):
        base = os.path.join(self.parent_dir, "source")
        out = {}
        if not os.path.isdir(base):
            return out
        for root, _dirs, files in os.walk(base):
            for f in files:
                p = os.path.join(root, f)
                try:
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        out[p] = fh.read()
                except OSError:
                    pass
        return out

    def _repo_root(self):
        d = self.parent_dir
        for _ in range(8):
            d = os.path.dirname(d)
            if os.path.isdir(os.path.join(d, "step-specifications")):
                return d
        return os.path.dirname(os.path.dirname(os.path.dirname(self.parent_dir)))

    def _load_spec(self):
        """Load the task spec; never raise -- record why it is unusable.

        C-P6: a missing OR unparseable spec used to leave self.spec=None (or
        blow up the whole screen) with only a boolean spec_loaded flag in the
        report; the spec-dependent checks then vacuously passed.  The failure
        detail is kept so the checks can emit an explicit SKIP.
        """
        candidates = []
        fp = self.frozen_parent or {}
        spec_path = (fp.get("task") or {}).get("specification")
        if spec_path and os.path.exists(spec_path):
            candidates.append(spec_path)
        if self.task_id:
            candidates.append(os.path.join(self._repo_root(), "step-specifications", self.task_id + ".json"))
        if not candidates:
            self._spec_load_detail = "no spec candidate paths (task id %r not parsed from %s)" % (
                self.task_id, self.parent_dir)
            return None
        for p in candidates:
            if os.path.exists(p):
                try:
                    with open(p, encoding="utf-8") as fh:
                        return json.load(fh)
                except (OSError, ValueError) as exc:
                    self._spec_load_detail = "spec file %s failed to load/parse: %r" % (p, exc)
                    return None
        self._spec_load_detail = "spec file not found (searched: %s)" % ", ".join(candidates)
        return None

    def spec_unavailable_reason(self):
        """Why spec-derived atom/case data is unavailable, or None if usable.

        Covers both a missing/unparseable spec and a loaded spec that carries
        no rubric for this parent's criterion -- either way the atom-level
        obligations C4/C5/C6 rely on cannot be derived and those checks must
        SKIP loudly instead of passing vacuously.
        """
        if self.spec is None:
            return "%s: %s" % (SPEC_UNAVAILABLE, self._spec_load_detail or "no spec resolved")
        if self._rubric() is None:
            return ("%s: loaded spec has no rubric for criterion %r (parent %s)"
                    % (SPEC_UNAVAILABLE, self.criterion_id, self.parent_name))
        return None

    # -- spec views ---------------------------------------------------------
    def _rubric(self):
        if not self.spec:
            return None
        for r in (self.spec.get("detailed_rubrics", {}) or {}).get("rubrics", []):
            if r.get("criterion_id") == self.criterion_id:
                return r
        return None

    def _atom_kinds(self):
        out = {}
        rub = self._rubric()
        if not rub:
            return out
        for atom in rub.get("atoms", []):
            kinds = [e.get("kind") for e in (atom.get("contract", {}) or {}).get("evidence", []) if e.get("kind")]
            out[atom.get("id")] = kinds
        return out

    def _atom_cases(self):
        out = {}
        rub = self._rubric()
        if not rub:
            return out
        for atom in rub.get("atoms", []):
            c = atom.get("contract", {}) or {}
            out[atom.get("id")] = " ".join(c.get("cases") or []) + " " + (c.get("input_or_trigger") or "")
        return out

    # -- convenience ---------------------------------------------------------
    def scenarios(self):
        return self.candidate.get("scenarios", []) or []

    def insertions(self):
        return self.candidate.get("insertions", []) or []

    def source_concat(self):
        return "\n".join(self.source_text.values())

    def source_line_of(self, needle):
        """(path, line_no, line_text) of first occurrence of needle in sources."""
        for p, t in self.source_text.items():
            idx = t.find(needle)
            if idx >= 0:
                ln = t.count("\n", 0, idx) + 1
                return p, ln, t.splitlines()[ln - 1].strip()
        return None, None, None


def _balanced_object_body(js, start_idx):
    """Body of the brace-balanced object starting at/after start_idx ('{' inclusive)."""
    start = js.find("{", start_idx)
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(js)):
        if js[i] == "{":
            depth += 1
        elif js[i] == "}":
            depth -= 1
            if depth == 0:
                return js[start + 1:i]
    return None


def observe_keys(js):
    """Top-level keys of the projection object in js (``return {..}`` / ``({..})`` / ``=> ({..})``)."""
    if not js:
        return []
    for pat in (r"return\s*\{", r"^\s*\(\s*\{", r"=>\s*\(\s*\{", r"=>\s*\{", r"\(\s*\{"):
        m = re.search(pat, js, re.M)
        if m:
            body = _balanced_object_body(js, m.start())
            if body is not None:
                return re.findall(r"(?:^|[{,])\s*([A-Za-z_]\w*)\s*:", body, re.M)
    return []


def norm_key(k):
    """Normalize action keys: 'KeyW'->'w', 'ArrowUp'->'arrowup', lowercase."""
    if not k:
        return ""
    k = k.strip().lower()
    if k.startswith("key") and len(k) > 3:
        k = k[3:]
    return k


def code_line_of(code, needle):
    idx = code.find(needle)
    if idx < 0:
        return None
    return code.count("\n", 0, idx) + 1


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _spec_skip_finding(check, reason, scope):
    """The explicit SKIP row every spec-dependent check must emit when the
    spec (or its rubric for this criterion) is unavailable (C-P6 fix)."""
    return Finding(
        check, "spec-unavailable", SEV_SKIP,
        "%s skipped: %s -- atom obligations cannot be derived, so a PASS here would be vacuous" % (check, scope),
        ["reason=%s" % reason,
         "this check depends on spec-derived atom contracts; treat 'SKIP' as NOT VERIFIED, never as green"],
        "anonymous code review v3 finding C-P6: spec load failure used to silently downgrade C4/C5/C6 to PASS",
    )


# --------------------------------------------------------------------------
# C1 - citation exact-substring verification
# --------------------------------------------------------------------------

# path-like tokens an evidence string may pin a file with ("source/app.js",
# "index.html", "assets/tiles.png"); existence on disk filters false tokens
_PIN_PATH_TOKEN_RE = re.compile(r"(?:[\w.#$@-]+/)*[\w.#$@-]+\.[A-Za-z0-9]{1,10}")


def _ctx_sha256(ctx, path):
    key = os.path.abspath(path)
    if key not in ctx._sha_memo:
        ctx._sha_memo[key] = sha256_of(path)
    return ctx._sha_memo[key]


def _resolve_pin_target(ctx, evidence_text):
    """File the evidence text itself points at, or None (C-P1 fix).

    Derived generically from the evidence string: the first path-like token
    (document order, paths with a directory component preferred) that exists
    under the candidate parent (or the repo root) wins.  No hardcoded
    index.html -- the entry may legitimately pin any manifest source file.
    """
    tokens = [m.group(0).rstrip(".,;:)") for m in _PIN_PATH_TOKEN_RE.finditer(evidence_text or "")]
    slash_first = sorted(range(len(tokens)), key=lambda i: (0 if "/" in tokens[i] else 1, i))
    bases = [ctx.parent_dir, os.path.join(ctx.parent_dir, "source"), ctx._repo_root()]
    for idx in slash_first:
        token = tokens[idx]
        if os.path.isabs(token):
            if os.path.isfile(token):
                return token
            continue
        for base in bases:
            candidate = os.path.join(base, token)
            if os.path.isfile(candidate):
                return candidate
    return None


def _verify_sha_pin(ctx, tag, evidence_text, claimed):
    """Verify one ``sha256=<hex>`` pin against the file it references.

    Resolution order (generic, per C-P1):
      1. explicit path token in the same evidence entry -> verify that file
         byte-for-byte (a pin of the WRONG file's hash now FAILs);
      2. fallback: any file under source/ whose sha matches -> ok;
      3. nothing matches:
         - exactly one supplied source file -> FAIL against it (the historic
           single-file-source contract);
         - several source files -> WARN (pin cannot be attributed; needs a
           path token in the evidence);
         - no source supplied -> NOTE (nothing to verify against).
    """
    explicit = _resolve_pin_target(ctx, evidence_text)
    if explicit is not None:
        actual = _ctx_sha256(ctx, explicit)
        if actual != claimed:
            return Finding(
                "C1", "sha-pin-mismatch", SEV_FAIL,
                "source_evidence pins a sha256 that does not match the file it references",
                ["%s: claims sha256=%s... against %s (actual sha256=%s...)"
                 % (tag, claimed[:16], os.path.relpath(explicit, ctx.parent_dir), actual[:16])],
                "anonymous code review v3 finding C-P1: pins were compared to a hardcoded "
                "source/index.html, so a pin of the wrong file's hash passed unnoticed",
            )
        return None
    for path in ctx._source_file_paths:
        if _ctx_sha256(ctx, path) == claimed:
            return None
    if len(ctx._source_file_paths) == 1:
        only = ctx._source_file_paths[0]
        return Finding(
            "C1", "sha-pin-mismatch", SEV_FAIL,
            "source_evidence pins a sha256 that matches none of the supplied source files",
            ["%s: claims sha256=%s... ; the only supplied source file %s hashes to %s..."
             % (tag, claimed[:16], os.path.basename(only), _ctx_sha256(ctx, only)[:16])],
            "same verification class as the H02 exact-quote repair (v88, 22/22)",
        )
    if ctx._source_file_paths:
        return Finding(
            "C1", "sha-pin-unresolved", SEV_WARN,
            "source_evidence pins a sha256 that matches none of the %d supplied source files "
            "and names no path; add the pinned file path to the evidence to make it verifiable"
            % len(ctx._source_file_paths),
            ["%s: claims sha256=%s... (hashed every file under source/)" % (tag, claimed[:16])],
            "anonymous code review v3 finding C-P1: pin verification must be per-file",
        )
    return Finding(
        "C1", "sha-pin-unverifiable", SEV_NOTE,
        "source_evidence pins a sha256 but no source files are supplied to verify it against",
        ["%s: claims sha256=%s..." % (tag, claimed[:16])],
        "anonymous code review v3 finding C-P1 follow-up: unverifiable pins must be visible, not silent",
    )


def check_c1_quotes(ctx, opts):
    findings = []
    n_quote = n_hit = n_prose = 0
    src_concat = ctx.source_concat()
    for sc in ctx.scenarios():
        for i, ev in enumerate(sc.get("source_evidence") or []):
            tag = "%s.source_evidence[%d]" % (sc.get("id", "?"), i)
            m = re.search(r"exact quote:\s*(.+)$", ev, re.S)
            if m:
                n_quote += 1
                quote = m.group(1).strip()
                if quote in src_concat:
                    n_hit += 1
                    continue
                # closest source line for evidence
                probe = quote.split(";")[0][:60]
                _p, ln, _t = ctx.source_line_of(probe) if probe else (None, None, None)
                ev_lines = [
                    "%s: claimed exact quote (len=%d) is NOT a byte-exact substring of the pinned source" % (tag, len(quote)),
                    "  quote head: %r" % quote[:100],
                ]
                if ln:
                    ev_lines.append("  nearest source anchor: line %d (joined/edited lines likely)" % ln)
                findings.append(Finding(
                    "C1", "quote-not-exact", SEV_FAIL,
                    "source_evidence claims an exact quote that fails byte-exact substring verification",
                    ev_lines,
                    "T021/H02 v87 rejection issue 2 (S13/S14/S21 joined consecutive source lines with single spaces); "
                    "H02 v88 repair passed with 22/22 exact quotes",
                ))
            else:
                n_prose += 1
                # artifact-path citations must exist on disk
                for pm in re.finditer(r"(offline-runs|capture-runs|invocations|prebuilt-provenance)/[A-Za-z0-9_./#-]+", ev):
                    ref = pm.group(0).rstrip(".,;)")
                    if not os.path.exists(os.path.join(ctx.parent_dir, ref)) and not os.path.exists(os.path.join(ctx._repo_root(), ref)):
                        findings.append(Finding(
                            "C1", "cited-artifact-missing", SEV_FAIL,
                            "source_evidence cites an artifact that is not supplied in the output/source inventory",
                            ["%s: cites %r (not found relative to %s)" % (tag, ref, ctx.parent_dir)],
                            "T027/C7#11 v93 rejection issue 6: cites unsupplied offline-runs/recon-T027-11 capture",
                        ))
            # embedded sha pins must match the file the evidence references
            # (C-P1 fix: derive the target per entry -- no hardcoded index.html;
            #  fallback scans every file under source/ with memoized hashing)
            for sm in re.finditer(r"sha256=([0-9a-f]{64})", ev):
                finding = _verify_sha_pin(ctx, tag, ev, sm.group(1))
                if finding is not None:
                    findings.append(finding)
    findings.append(Finding("C1", "stats", SEV_PASS if n_quote else SEV_NOTE,
                            "quotes verified %d/%d exact; %d prose entries (not machine-checkable)"
                            % (n_hit, n_quote, n_prose)))
    return findings


# --------------------------------------------------------------------------
# C2 - instrumentation laziness lint
# --------------------------------------------------------------------------

PERFRAME_ANCHOR_PATTERNS = [
    "S.events.length = 0", "events.splice(0)", "renderer.render(",
    "requestAnimationFrame(", "processEvents(", "simTick(", "stepSim(",
]

CLONE_PATTERNS = ["tick(", "drainEvents(", ".push(", "mirror"]


def _function_body(code, header_frag):
    """Crude brace-matched body of the function containing header_frag."""
    idx = code.find(header_frag)
    if idx < 0:
        return None
    start = code.find("{", idx)
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return code[start:i + 1]
    return None


def _impure(body):
    """A tick/drain body is impure if it writes game state or applies fixture."""
    if not body:
        return False
    if re.search(r"\b(?:apply|arm|place|setH|setW|fill|applyFixture|applyPreset|applyRound)\s*\(", body):
        return True
    # writes to bare game entities (S./w./world./G.) other than == comparisons
    if re.search(r"\b(?:S|w|world|G|P|E|C)\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?\s*=[^=]", body):
        return True
    return False


def check_c2_instrumentation(ctx, opts):
    findings = []
    src = ctx.source_concat()
    all_bridge_code = "\n".join(i.get("code") or "" for i in ctx.insertions())
    native_fns = set(re.findall(r"function\s+([A-Za-z_]\w*)\s*\(", src))

    for i, ins in enumerate(ctx.insertions()):
        code = ins.get("code") or ""
        anchor = ins.get("before") or ""
        tag = "insertion[%d] (before %r)" % (i, anchor[:48])

        # (a) load-time wrapping / mutation of native engine functions
        for m in re.finditer(r"(?<![\w.$])([A-Za-z_]\w*)\s*=\s*function\b", code):
            name = m.group(1)
            if name in native_fns:
                ln = code_line_of(code, m.group(0))
                _p, sln, sline = ctx.source_line_of("function %s(" % name)
                body = _function_body(code, m.group(0)) or ""
                # delegate-and-record wrappers: save original, call it (directly or via .call), return its value, no game writes
                saved = re.findall(r"(?:var|let|const)\s+(\w+)\s*=\s*%s\b" % re.escape(name), code)
                delegates = bool(saved) and any(re.search(r"\b%s\s*(?:\.call|\.apply)?\s*\(" % re.escape(s), body) for s in saved)
                mutating = bool(re.search(r"\b(?:apply|arm|place|setH|setW|fill)\s*\(", body)) or \
                    bool(re.search(r"\b(?:S|w|world|G|P|E|C)\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?\s*=[^=]", body))
                if delegates and not mutating:
                    findings.append(Finding(
                        "C2", "api-wrapper-delegate-record", SEV_WARN,
                        "insertion wraps native %r as a delegate-and-record API wrapper (saves original, calls it, no game writes)" % name,
                        ["%s line %s: %s" % (tag, ln, m.group(0)),
                         "native declaration: source line %s: %s" % (sln, (sline or "")[:110])],
                        "DIVERGENT: v88 H02 review text 'Generated hooks/API wrappers remain forbidden' vs the same "
                        "review's repair instruction and the v87/v90 audit sanctioning an inert read-only contact "
                        "buffer that delegates to the untouched native; adjudicate before review",
                    ))
                    continue
                findings.append(Finding(
                    "C2", "engine-wrap-on-load", SEV_FAIL,
                    "insertion wraps/reassigns the native engine function %r and mutates through it" % name,
                    ["%s line %s: %s" % (tag, ln, m.group(0)),
                     "native declaration: source line %s: %s" % (sln, (sline or "")[:110])],
                    "T027/C7#11 v93 rejection issue 1: createWorld wrapper mutates every newly created world "
                    "(incl. the menu world) before prepare_js runs - not an inert observer",
                ))
        for m in re.finditer(r"\bprototype\s*\.[A-Za-z_]\w*\s*=[^=]", code):
            findings.append(Finding("C2", "prototype-write", SEV_FAIL,
                                    "insertion writes a native prototype at load time",
                                    ["%s: %s" % (tag, m.group(0))], "T027 v93 class (active-on-load patch)"))
        for m in re.finditer(r"sessionStorage\.setItem|localStorage\.setItem", code):
            ln = code_line_of(code, m.group(0))
            findings.append(Finding(
                "C2", "load-time-round-keying", SEV_WARN,
                "insertion selects fixture rounds via web storage during script load",
                ["%s line %s: %s" % (tag, ln, m.group(0))],
                "T027 v93 issue 1: sessionStorage silently selects the round during script loading",
            ))

        # (b) per-frame / event-drain anchored adapter hooks
        if any(p in anchor for p in PERFRAME_ANCHOR_PATTERNS):
            if any(p in code for p in CLONE_PATTERNS):
                hook = None
                for m in re.finditer(r"window\.(__\w+)\.(tick|drainEvents)\s*\(", code):
                    hook = m.group(0)
                    break
                if hook is None and ".push(" in code:
                    hook = "inline clone loop (.push)"
                impure = False
                if hook and hook.startswith("window."):
                    frag = hook[len("window."):].split(".")[0]
                    body = None
                    for cand in ("function %s(" % frag, frag + ": function ("):
                        body = _function_body(all_bridge_code, cand) or body
                    # find tick/drain member body (may live in another insertion)
                    m2 = re.search(r"(tick|drainEvents)\s*:\s*function", all_bridge_code)
                    if m2:
                        body = _function_body(all_bridge_code, all_bridge_code[m2.start():m2.end()]) or body
                    impure = _impure(body) if body else True
                ln = code_line_of(code, hook) if hook and hook != "inline clone loop (.push)" else 1
                sev = SEV_FAIL if impure else (SEV_FAIL if opts.strict_event_hooks else SEV_WARN)
                findings.append(Finding(
                    "C2", "per-frame-adapter-hook", sev,
                    "adapter code anchored at a per-frame/event-drain site %s" % ("does more than inert cloning" if impure else "installs a per-frame capture/clone hook"),
                    ["%s line %s: %s" % (tag, ln, hook or code.strip().splitlines()[0][:80]),
                     "anchor site is inside the game's own per-frame path: %r" % anchor[:60]],
                    "T021/H02 v88 rejection issue 1 + T021/H12 v92 issue 2: 'adapter may not add hooks or per-frame "
                    "logging'. DIVERGENT PRECEDENT: T021/C5#7 trio v82-v85 reviews explicitly allowed an identical "
                    "inert read-only bounded S.events clone as the only route to the 'event' evidence kind; "
                    "adjudicate this pattern before spending the review (--strict-event-hooks escalates to FAIL)",
                ))
    if not findings or all(f.rule == "stats" for f in findings):
        findings.append(Finding("C2", "stats", SEV_PASS, "no active wrapping or per-frame adapter hook detected"))
    return findings


# --------------------------------------------------------------------------
# C3 - geometry / acquisition rule framework
# --------------------------------------------------------------------------

class Rule:
    id = "RULE-?"
    title = ""
    precedent = ""

    def applies(self, ctx):
        return False

    def evaluate(self, ctx):
        return []


def wrap360(a):
    return a % 360.0


def ang_diff(a, b):
    d = (a - b) % 360.0
    if d > 180.0:
        d -= 360.0
    return d


class RuleGeo001BroadsideArc(Rule):
    id = "GEO-001"
    title = "prepared target bearing must lie inside a gun arc (broadside games)"
    precedent = ("T012/H12 v90 rejection issue 1: prepared sloop bearing 301.4deg vs port beam 270deg - "
                 "the 31.4deg difference exceeds the source CFG.gunArcDeg=30, so tryFire never lays the "
                 "guns toward the sloop and the shot misses outside the vanished-sail slab")

    def applies(self, ctx):
        return re.search(r"gunArcDeg\s*:\s*([\d.]+)", ctx.source_concat()) is not None

    def evaluate(self, ctx):
        out = []
        src = ctx.source_concat()
        arc = float(re.search(r"gunArcDeg\s*:\s*([\d.]+)", src).group(1))
        # engagement envelope: max weapon range declared in the source SHOT table
        # (guard against unrelated `range:` keys in vendored libs: cap at 1000)
        ranges = [float(v) for v in re.findall(r"range\s*:\s*([\d.]+)", src) if float(v) <= 1000.0]
        envelope = max(ranges) if ranges else 1e9
        code_all = "\n".join(i.get("code") or "" for i in ctx.insertions())
        prep_all = "\n".join((sc.get("prepare_js") or "") for sc in ctx.scenarios())
        blob = code_all + "\n" + prep_all
        placements = {}
        for m in re.finditer(r"\bplace\(\s*([A-Za-z_]\w*)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)[,)]", blob):
            ent, x, z, h = m.group(1), float(m.group(2)), float(m.group(3)), float(m.group(4))
            placements.setdefault(ent, {"x": x, "z": z, "heading": h})
        # shooter = entity that also gets shot/sail writes nearby; fall back: entity named P
        shooters = set()
        for ent in placements:
            if re.search(r"\b%s\s*\.\s*(selectedShot|loaded|loading|reload)\s*=" % re.escape(ent), blob):
                shooters.add(ent)
        if not shooters and "P" in placements:
            shooters.add("P")
        for sh in sorted(shooters):
            a = placements[sh]
            for ent, b in sorted(placements.items()):
                if ent == sh:
                    continue
                dist = math.hypot(b["x"] - a["x"], b["z"] - a["z"])
                if dist > envelope:
                    continue  # parked-away neutral/avoidance fixture, not an engagement target
                brg = wrap360(math.degrees(math.atan2(b["x"] - a["x"], -(b["z"] - a["z"]))))
                beams = (wrap360(a["heading"] - 90.0), wrap360(a["heading"] + 90.0))
                dmin, best_beam = min(((abs(ang_diff(brg, bm)), bm) for bm in beams))
                if dmin > arc:
                    out.append(Finding(
                        "C3", self.id, SEV_FAIL,
                        "prepared bearing of %s from shooter %s is %.1fdeg from the nearest beam - outside the +/-%.0fdeg gun arc" % (ent, sh, dmin, arc),
                        ["shooter %s at (%.1f, %.1f) heading %.1f; target %s at (%.1f, %.1f) dist %.1f (envelope %.0f)" % (sh, a["x"], a["z"], a["heading"], ent, b["x"], b["z"], dist, envelope),
                         "bearingTo(target-shooter) = %.1fdeg; beams = %.1f/%.1fdeg; min arc diff = %.1fdeg > gunArcDeg=%.0f" % (brg, beams[0], beams[1], dmin, arc)],
                        self.precedent,
                    ))
        return out


GEOM_CONST_RE = re.compile(r"\b((?:POST|NET|GOAL|COURT|BOUND|TRACK|LANE|ARENA)[A-Z0-9_]*)\s*[:=]\s*(-?\d+(?:\.\d+)?)")


class RuleGeo002AssertedConstant(Rule):
    id = "GEO-002"
    title = "asserted geometry constants must match a source constant"
    precedent = ("T021/H12 v92 rejection issue 1: the bridge reports POST_Z=4.525 and checks clearance against 4.95, "
                 "but the source net-post cylinders stand at z=+/-5.4 (index.html netGroup cyl lines) - the claimed "
                 "clearance is not relative to the real posts")

    TOL = 0.3

    def applies(self, ctx):
        return True

    def evaluate(self, ctx):
        out = []
        src_lines = []
        for p, t in ctx.source_text.items():
            for ln, line in enumerate(t.splitlines(), 1):
                src_lines.append((p, ln, line))
        for i, ins in enumerate(ctx.insertions()):
            code = ins.get("code") or ""
            for m in GEOM_CONST_RE.finditer(code):
                name, val = m.group(1), float(m.group(2))
                if abs(val) < 0.5:
                    continue
                stem = re.match(r"[A-Z]+", name).group(0).lower()
                # context lines: the stem word; for POST-class assertions require
                # cylinder-drawing lines (posts are drawn as cyl(); boxes/stripes
                # at other z are NOT posts - the exact v92 confusion)
                if stem == "post":
                    def line_filter(line, st=stem):
                        return re.search(st, line, re.I) or (
                            re.search(r"net", line, re.I) and re.search(r"\bcyl\s*\(", line))
                else:
                    def line_filter(line, st=stem):
                        return re.search(st, line, re.I)
                raw = []
                for p, ln, line in src_lines:
                    if line_filter(line):
                        for fm in re.finditer(r"-?\d+(?:\.\d+)?", line):
                            f = float(fm.group(0))
                            if 0.5 <= abs(f) <= 200.0:
                                raw.append((abs(f - val), f, p, ln, line.strip()[:100]))
                if not raw:
                    continue
                if stem == "post":
                    # a post is a multi-part assembly (pole+base+cap share one z on
                    # >=2 cyl lines); single-line z values are other fixtures
                    # (antennas, stripes) - the exact v92 confusion
                    by_val = {}
                    for d, f, p, ln, line in raw:
                        by_val.setdefault(round(f, 2), []).append((d, f, p, ln, line))
                    consensus = [tup for v, tups in by_val.items() if len(tups) >= 2 for tup in tups]
                    raw = consensus or raw
                floats = sorted(raw)
                bestd, bestf, bp, bln, bline = floats[0]
                if bestd > self.TOL:
                    out.append(Finding(
                        "C3", self.id, SEV_FAIL,
                        "asserted constant %s=%s has no matching source value on %s-geometry lines (nearest %.3g, diff %.2f > %.2f)" % (name, val, stem.upper(), bestf, bestd, self.TOL),
                        ["insertion[%d] line %s: %s" % (i, code_line_of(code, m.group(0)), m.group(0)),
                         "nearest source anchor %s line %s: %s" % (os.path.basename(bp), bln, bline)],
                        self.precedent,
                    ))
        return out


class RuleAcq003ThrottleGap(Rule):
    id = "ACQ-003"
    title = "movement key held exactly once across input-reset transitions (racing games)"
    precedent = ("T017/C6#1 v95 rejection issue 1: the source classifyRace sets keys.up=...=keys.nitro=false on every "
                 "post-race Enter; the plan issues key_down KeyW exactly once (action 2) across 6 Enters, so the "
                 "player freewheels after the first race - a fatal throttle gap")

    RESET_RE = re.compile(r"keys\.[a-z]+\s*=")
    MOVE_KEYS = {"w", "a", "s", "d", "arrowup", "arrowleft", "arrowdown", "arrowright"}

    def _reset_cluster(self, src):
        """A statement clearing >=4 input keys (chained or multi-line) to false."""
        hits = [m.start() for m in self.RESET_RE.finditer(src)]
        for i in range(len(hits) - 3):
            if hits[i + 3] - hits[i] <= 300:
                seg = src[hits[i]:hits[i + 3] + 120]
                if re.search(r"=\s*false", seg):
                    return seg.split("\n")[0][:100]
        return None

    def applies(self, ctx):
        return self._reset_cluster(ctx.source_concat()) is not None

    def evaluate(self, ctx):
        out = []
        cluster = self._reset_cluster(ctx.source_concat())
        if not cluster:
            return out
        if not cluster:
            return out
        for sc in ctx.scenarios():
            acts = sc.get("actions") or []
            enters = [a for a in acts if norm_key(a.get("key")) in ("enter", "return")]
            moves = {}
            for a in acts:
                if a.get("kind") == "key_up":
                    continue  # releases are not presses
                k = norm_key(a.get("key"))
                if k in self.MOVE_KEYS:
                    moves[k] = moves.get(k, 0) + 1
            single = [k for k, n in moves.items() if n == 1]
            if len(enters) >= 2 and single:
                out.append(Finding(
                    "C3", self.id, SEV_FAIL,
                    "scenario holds movement key %r exactly once across %d Enter transitions while the source clears all input keys at each transition" % (single[0], len(enters)),
                    ["scenario %s: %d Enter presses; movement-key counts %r" % (sc.get("id"), len(enters), moves),
                     "source reset cluster: %r" % cluster],
                    self.precedent,
                ))
        return out


RULE_REGISTRY = [RuleGeo001BroadsideArc(), RuleGeo002AssertedConstant(), RuleAcq003ThrottleGap()]


def check_c3_geometry(ctx, opts):
    findings = []
    fired = []
    for rule in RULE_REGISTRY:
        try:
            if not rule.applies(ctx):
                continue
            fs = rule.evaluate(ctx)
        except Exception as exc:  # a rule must never break the screener
            findings.append(Finding("C3", rule.id, SEV_NOTE, "rule skipped (%s)" % exc))
            continue
        if fs:
            fired.append(rule.id)
            findings.extend(fs)
    findings.append(Finding("C3", "registry", SEV_PASS if not fired else SEV_PASS,
                            "rules evaluated: %s; fired: %s" % (
                                ",".join(r.id for r in RULE_REGISTRY if r.applies(ctx)) or "-",
                                ",".join(fired) or "none")))
    return findings


# --------------------------------------------------------------------------
# C4 - evidence-kind coverage
# --------------------------------------------------------------------------

PERSISTENT_LOG_RE = re.compile(r"log\s*:\s*[A-Za-z_]\w*\.log\.slice|native_history|events\s*:\s*[A-Za-z_]\w*\.events\.slice")
LOG_TOKEN_RE = re.compile(r"\blog\b|events|history", re.I)
PERFRAME_ZH = "逐帧"
CADENCE_ZH = re.compile(r"每\s*0?\.?1\s*s|每0\.1秒")


def check_c4_coverage(ctx, opts):
    findings = []
    reason = ctx.spec_unavailable_reason()
    if reason:
        return [_spec_skip_finding("C4", reason, "evidence-kind coverage")]
    persistent = PERSISTENT_LOG_RE.search(ctx.source_concat())
    for sc in ctx.scenarios():
        sid = sc.get("id", "?")
        okeys = set(observe_keys(sc.get("observe_js")))
        skeys = set(observe_keys(sc.get("sample_observe_js")))
        fsp = set(sc.get("frame_state_paths") or [])
        channels = okeys | skeys | fsp
        blob = " ".join([sc.get("observe_js") or "", sc.get("sample_observe_js") or "",
                         " ".join(sc.get("frame_state_paths") or [])])
        kinds = set()
        case_text = ""
        for ac in sc.get("atomic_checks") or []:
            aid = ac.get("atom_id")
            kinds |= set(ctx.atom_kinds.get(aid, []))
            case_text += " " + ctx.atom_cases.get(aid, "")
        if not kinds:
            continue
        for kind in sorted(kinds):
            if kind == "source":
                if not (sc.get("source_evidence") or []):
                    findings.append(Finding("C4", "kind-source-missing", SEV_FAIL,
                                            "scenario %s owns a source-kind atom but declares no source_evidence" % sid,
                                            ["atoms: %s" % ",".join(sorted(a.get("atom_id", "?") for a in sc.get("atomic_checks") or []))],
                                            "coverage requirement mirrored from the H02 a02 source-only scenario contract"))
            elif kind == "state":
                has_projection = bool((sc.get("observe_js") or "").strip() or (sc.get("sample_observe_js") or "").strip())
                if not channels and not has_projection:
                    findings.append(Finding("C4", "kind-state-missing", SEV_FAIL,
                                            "scenario %s owns a state-kind atom but exposes no observe/sample/frame_state channel" % sid,
                                            [], "T151 v74/v75 class: projection must read the contract's state"))
            elif kind == "event":
                if persistent and not LOG_TOKEN_RE.search(blob):
                    findings.append(Finding("C4", "kind-event-log-unread", SEV_FAIL,
                                            "source exports a persistent native event log but scenario %s never reads an events/log channel" % sid,
                                            ["spec kinds include 'event' for atoms %s" % ",".join(sorted(a.get("atom_id", "?") for a in sc.get("atomic_checks") or [])),
                                             "source export anchor: %r" % persistent.group(0)],
                                            "T151 C5#1 v74 five-vote rejection: window.__arena_state.log = S.log.slice(-40) exists "
                                            "(index.html L2702) but the frozen observe_js projection never read it; v75 fixed by "
                                            "adding events: s.log || []"))
                elif not persistent and not LOG_TOKEN_RE.search(blob):
                    # r10 fix-efficacy F1: on the full 284-candidate approved
                    # control this rule fired 145 times (33.8% of good
                    # candidates FAILed) while historical reviewers cleared
                    # the same shape in over half the cases -- the deciding
                    # context (whether the contract's event obligation is
                    # legally satisfiable via a host-recorded input contract
                    # or a transient channel) is semantic and belongs to the
                    # independent review, not to a static gate. intake (the
                    # authoritative feasibility check) treats the same shape
                    # as NEEDS_REMEDIATION, i.e. continue-with-note. Keep the
                    # fact, drop the capital charge; kind-event-log-unread
                    # above stays FAIL (a persistent log that exists but is
                    # never read is a deterministic defect).
                    findings.append(Finding("C4", "kind-event-no-channel", SEV_WARN,
                                            "scenario %s owns event-kind atoms but neither a native persistent log nor an events channel exists (reviewer must confirm the event obligation is satisfiable)" % sid,
                                            [], "T151 v75 / H02 event-channel class; downgraded FAIL->WARN by r10 F1: 145/284 approved-control false positives vs semantic review discretion"))
        # cadence rules
        if PERFRAME_ZH in case_text and (sc.get("sample_interval_ms") or 0) > 0:
            findings.append(Finding("C4", "per-frame-vs-host-sampler", SEV_FAIL,
                                    "frozen case demands 逐帧 (per-frame) observation but scenario uses a %sms host sampler" % sc.get("sample_interval_ms"),
                                    ["scenario %s: sample_interval_ms=%s, frame_state_paths=%d" % (sid, sc.get("sample_interval_ms"), len(fsp))],
                                    "T012/H09 v85 rejection issue 1: the case requires per-frame projectile positions; the 50 ms "
                                    "sampler captures only ~every third frame at 60 Hz (v87 fix: sample_interval_ms=0 + native frame_state_paths)"))
        if CADENCE_ZH.search(case_text) and len(sc.get("actions") or []) > 2:
            findings.append(Finding("C4", "cadence-gaps", SEV_WARN,
                                    "frozen case demands continuous %-cadence checks but action boundaries introduce unobserved gaps between collections",
                                    ["scenario %s: %d action boundaries" % (sid, len(sc.get("actions") or []))],
                                    "T027/C7#11 v93 rejection issue 5: 每0.1s statistic observation vs collections only inside hold/wait"))
    return findings or [Finding("C4", "stats", SEV_PASS, "evidence-kind channels satisfied")]


# --------------------------------------------------------------------------
# C5 - fixture permission boundary
# --------------------------------------------------------------------------

STRICT_RE = re.compile(r"仅预置|只预置|仅前置")
BEHAVIOR_FIELDS = {"ai", "brain", "controller"}
WRITE_RE = re.compile(r"(?<![\w.$])([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*=[^=]")


def check_c5_fixture(ctx, opts):
    findings = []
    src = ctx.source_concat()
    spec_reason = ctx.spec_unavailable_reason()
    if spec_reason is not None:
        # C5 is partially spec-derived: the strict-preset whitelist comes from
        # frozen case text.  Behavior-override and unreachable-preset rules
        # still run; the whitelist scope SKIPs loudly (C-P6 fix).
        findings.append(_spec_skip_finding(
            "C5", spec_reason, "strict-preset whitelist scope"))
    strict = False
    whitelist = set()
    WL_MAP = [
        (r"舰位|位置|站位|坐标", ["x", "y", "z", "pos", "position"]),
        (r"朝向|航向|heading", ["heading", "rot", "yaw", "dir"]),
        (r"速度|零速", ["speed", "vx", "vz", "vy", "vel"]),
        (r"帆|裸帆|帆档", ["sail", "sailTarget", "furl", "helm", "rudder"]),
        (r"弹|装填|链弹|炮", ["loaded", "loading", "selectedShot", "reload", "lastFireT", "queue"]),
        (r"进水|堵漏|修复|维修", ["repair", "pausedRepair", "fire", "grounded", "hull", "leak"]),
    ]
    for sc in ctx.scenarios():
        for ac in sc.get("atomic_checks") or []:
            txt = ctx.atom_cases.get(ac.get("atom_id"), "")
            if STRICT_RE.search(txt):
                strict = True
                for pat, fields in WL_MAP:
                    if re.search(pat, txt):
                        whitelist |= set(fields)
    code_blob = "\n".join(i.get("code") or "" for i in ctx.insertions())
    prep_blob = "\n".join((sc.get("prepare_js") or "") for sc in ctx.scenarios())
    # local vars / function params assigned in bridge code are not game-state writes
    locals_ = set(re.findall(r"\b(?:var|let|const)\s+([A-Za-z_]\w*)", code_blob))
    for pm in re.finditer(r"function\s*\(([^)]*)\)", code_blob):
        for param in pm.group(1).split(","):
            param = param.strip().split("=")[0].strip()
            if re.fullmatch(r"[A-Za-z_]\w*", param or ""):
                locals_.add(param)
    # short names that are not the well-known game globals are treated as locals
    KNOWN_GLOBALS = {"S", "P", "E", "C", "G", "W"}
    seen = {}
    for label, blob in (("insertion", code_blob), ("prepare_js", prep_blob)):
        for m in WRITE_RE.finditer(blob):
            ent, field, val = m.group(1), m.group(2), blob[m.end():m.end() + 40].split(";")[0].strip()
            if ent in ("window", "window.__evalHarness"):
                continue
            if field == "length":  # container resets (arr.length = 0) are not presets
                continue
            if field in BEHAVIOR_FIELDS:
                seen.setdefault(("behavior", ent, field, val), label)
                continue
            neg = re.match(r"-\d", val.lstrip())
            if neg:
                # source lifecycle: init 0 and only += / reset 0 -> negative is unreachable
                init = re.search(r"%s\s*[:=]\s*0(?![.\d])" % re.escape(field), src)
                incr = re.search(r"%s\s*\+=" % re.escape(field), src)
                neg_assign = re.search(r"%s\s*=\s*-" % re.escape(field), src)
                if init and incr and not neg_assign:
                    seen.setdefault(("unreachable", ent, field, val), label)
                    continue
            # strict-whitelist class: skip bridge-internal locals and short
            # non-global names (physics clones like b.vx in a local simulator)
            bridge_local = ent in locals_ or (len(ent) <= 1 and ent not in KNOWN_GLOBALS)
            if strict and whitelist and field not in whitelist and not bridge_local:
                seen.setdefault(("strict", ent, field, val), label)
    for (cls, ent, field, val), label in sorted(seen.items()):
        if cls == "behavior":
            findings.append(Finding(
                "C5", "behavior-override", SEV_FAIL,
                "prepare/adapter writes %s.%s = %s - a behavior/AI override, not a permitted preset" % (ent, field, val[:24]),
                ["%s code: %s.%s = %s" % (label, ent, field, val[:24])],
                "T012/H12 v90 rejection issue 2: prepare() assigns S.ai = null, beyond the frozen case's permitted "
                "presets (仅预置舰位/朝向/速度/帆档/已装链弹/进水堵漏前置); it changes the enemy's live behavior",
            ))
        elif cls == "unreachable":
            findings.append(Finding(
                "C5", "unreachable-state-preset", SEV_FAIL,
                "prepare/adapter presets %s.%s = %s - the source initializes it to 0 and only ever increments, so the value is not a reachable prior state" % (ent, field, val[:24]),
                ["%s code: %s.%s = %s" % (label, ent, field, val[:24])],
                "T027/C7#11 v93 rejection issue 2: sp.panicT = -303 engineers the tested drowning instant; the "
                "source inits panicT to 0 and only does panicT += dt / resets to 0",
            ))
        elif cls == "strict":
            # r11-c5: on the full three-group replay (284 approved + 9 Q1
            # rejected + 59 supplementary rejected) this rule never fired on
            # ANY review-rejected candidate (0/68; the T012/H12 v90 whitelist
            # rejection is fully carried by behavior-override, which stays
            # FAIL) while it FAIL-blocked the approved T021/H10 control 25x
            # for a full-state reset that mirrors the source's own serve
            # reset (S.rally='Serve' etc., source index.html L697/L1003).
            # Whether an out-of-whitelist write is a forbidden preset or a
            # legal source-state restore is semantic review discretion --
            # keep the finding, drop the capital charge.
            findings.append(Finding(
                "C5", "beyond-preset-whitelist", SEV_WARN,
                "strict-preset case: %s.%s = %s is outside the permitted preset items (reviewer must confirm it is a forbidden preset, not a source-state restore)" % (ent, field, val[:24]),
                ["%s code: %s.%s = %s" % (label, ent, field, val[:24])],
                "T012/H12 v90 issue 2 whitelist clause (仅预置舰位/朝向/速度/帆档/已装链弹/进水堵漏前置) -- the "
                "rejection itself was carried by behavior-override (kept FAIL); downgraded FAIL->WARN by r11-c5: "
                "0 interceptions on 68 rejected candidates vs 25 findings on the approved T021/H10 control",
            ))
    if not findings:
        findings.append(Finding("C5", "stats", SEV_PASS,
                                "fixture writes within bounds (strict=%s)" % strict))
    return findings


# --------------------------------------------------------------------------
# C6 - image-moment coverage
# --------------------------------------------------------------------------

FLIGHT_RE = re.compile(r"炮弹|弹体|弹道|齐射|球|ball|projectile|trajectory|flight", re.I)
TERMINAL_WAIT_MS = 1000


def check_c6_image_moments(ctx, opts):
    findings = []
    reason = ctx.spec_unavailable_reason()
    if reason:
        return [_spec_skip_finding("C6", reason, "image-moment coverage")]
    for sc in ctx.scenarios():
        sid = sc.get("id", "?")
        acts = sc.get("actions") or []
        kinds = set()
        case_text = ""
        for ac in sc.get("atomic_checks") or []:
            kinds |= set(ctx.atom_kinds.get(ac.get("atom_id"), []))
            case_text += " " + ctx.atom_cases.get(ac.get("atom_id"), "")
        if "image" not in kinds or not acts:
            continue
        text_all = case_text + " " + (sc.get("goal") or "") + " " + (sc.get("tests") or "")
        if not FLIGHT_RE.search(text_all):
            continue
        # find press-style triggers
        trig = None
        for i, a in enumerate(acts):
            if a.get("kind") in ("press", "key_down") and norm_key(a.get("key")) in ("q", "e", "enter", "return", "", "space"):
                trig = i
        if trig is None:
            continue
        tail = acts[trig + 1:]
        if len(tail) <= 2 and tail and all(a.get("kind") == "wait" for a in tail) and max(a.get("ms", 0) for a in tail) > TERMINAL_WAIT_MS:
            if (sc.get("sample_interval_ms") or 0) > 0 and not (sc.get("frame_state_paths") or []):
                findings.append(Finding(
                    "C6", "flight-window-unshot", SEV_FAIL,
                    "image-kind fact window is not covered: only %d terminal wait(s) after the trigger, coarse %sms host sampler, no per-frame channel" % (len(tail), sc.get("sample_interval_ms")),
                    ["scenario %s actions: %s" % (sid, json.dumps([{k: a.get(k) for k in ("kind", "key", "ms")} for a in acts])),
                     "driver screenshots exist only at action boundaries; the in-flight contact moment falls between them"],
                    "T012/H09 v85 rejection issue 2: images only before firing, at the E press, and after the terminal "
                    "4 s wait - the projectile contacting the rock is never shot (v87 fix: 9-action grid + native frame channel)",
                ))
    if not findings:
        findings.append(Finding("C6", "stats", SEV_PASS, "image-moment coverage ok (rule scope: flight-class facts)"))
    return findings


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------

CHECKS = [
    ("C1", "quote-exactness", check_c1_quotes),
    ("C2", "instrumentation-lint", check_c2_instrumentation),
    ("C3", "geometry-rules", check_c3_geometry),
    ("C4", "evidence-coverage", check_c4_coverage),
    ("C5", "fixture-permissions", check_c5_fixture),
    ("C6", "image-moments", check_c6_image_moments),
]


def screen_parent(parent_dir, strict_event_hooks=False):
    ctx = CandidateCtx(parent_dir)
    opts = argparse.Namespace(strict_event_hooks=strict_event_hooks)
    report = {
        "schema": "candidate-prescreener-v1",
        "parent": ctx.parent_name,
        "parent_dir": ctx.parent_dir,
        "task": ctx.task_id,
        "criterion": ctx.criterion_id,
        "spec_loaded": bool(ctx.spec),
        "checks": [],
    }
    spec_reason = ctx.spec_unavailable_reason()
    if spec_reason:
        report["spec_unavailable_reason"] = spec_reason
    all_findings = []
    for cid, name, fn in CHECKS:
        try:
            fs = fn(ctx, opts)
        except Exception as exc:
            fs = [Finding(cid, "checker-error", SEV_NOTE, "checker %s skipped: %r" % (name, exc))]
        entry = {"id": cid, "name": name, "severity": worst(fs), "findings": [f.as_dict() for f in fs]}
        report["checks"].append(entry)
        all_findings.extend(fs)
    report["verdict"] = worst(all_findings)
    report["blocking"] = [f.as_dict() for f in all_findings if f.severity == SEV_FAIL]
    skipped_checks = [c["id"] for c in report["checks"] if c["severity"] == SEV_SKIP]
    if skipped_checks:
        # C-P6 fix: unverifiable checks are a first-class report flag -- a
        # green verdict over SKIPped checks is a false negative channel.
        report["skipped_nonverifiable"] = True
        report["skipped_checks"] = skipped_checks
        report["flags"] = [FLAG_SKIPPED_NONVERIFIABLE]
    else:
        report["skipped_nonverifiable"] = False
        report["flags"] = []
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="HardBench candidate static pre-screener (P0-B)")
    ap.add_argument("parents", nargs="+", help="candidate parent dirs (…/T0XX/CN#N)")
    ap.add_argument("--json", help="write combined JSON report to this path")
    ap.add_argument("--strict-event-hooks", action="store_true",
                    help="escalate the pure per-frame event-clone pattern to FAIL (v88 H02 ruling)")
    args = ap.parse_args(argv)

    reports = []
    for p in args.parents:
        try:
            r = screen_parent(p, strict_event_hooks=args.strict_event_hooks)
        except Exception as exc:
            r = {"parent_dir": p, "verdict": "ERROR", "error": repr(exc),
                 "skipped_nonverifiable": False, "flags": []}
        reports.append(r)
        print("=" * 78)
        print("%s  ->  %s%s" % (r.get("parent") or p, r.get("verdict"),
                                "  [%s]" % ",".join(r.get("flags", [])) if r.get("flags") else ""))
        for c in r.get("checks", []):
            print("  [%s] %s %s" % (c["severity"], c["id"], c["name"]))
            for f in c["findings"]:
                if f["severity"] in (SEV_FAIL, SEV_WARN, SEV_SKIP):
                    print("    - %s (%s): %s" % (f["severity"], f["rule"], f["summary"]))
                    for e in f["evidence"]:
                        print("      %s" % e)
        if r.get("error"):
            print("  ERROR:", r["error"])
    print("=" * 78)
    nfail = sum(1 for r in reports if r.get("verdict") == SEV_FAIL)
    nerr = sum(1 for r in reports if r.get("verdict") == "ERROR")
    nskip = sum(1 for r in reports if r.get("skipped_nonverifiable"))
    print("%d parent(s): %d FAIL, %d error, %d skipped-nonverifiable, %d clean"
          % (len(reports), nfail, nerr, nskip, len(reports) - nfail - nerr - nskip))
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(reports, fh, ensure_ascii=False, indent=1)
        print("json report ->", args.json)
    if nfail:
        return 1
    if nerr:
        return 2
    if nskip:
        return 3  # SKIPPED_NONVERIFIABLE: not verified, must not read as green
    return 0


if __name__ == "__main__":
    sys.exit(main())
