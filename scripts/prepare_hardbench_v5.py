"""Bind HardBench v5 active rubrics to a runnable folder trajectory, without scoring."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.folder_eval import folder_root, scan_folder
from app.services.judge_provenance import atomic_write_json
from app.services.rubric_decomposition.schema import DecompositionRequest, DetailedRubrics, SemanticReview, VERSION
from app.services.rubric_specification import effective_weight, specification_hash, validate_rubric_specification
from app.services.trajectory_eval import RUBRIC_CP_PROTOCOL, compile_rounds
from scripts.evidence_routing import NATIVE_EVENT_LOG_REQUIREMENT, STATE_TRANSITION_EVENT_REQUIREMENT


SOURCE_SCHEMA = "rubric-decomposition/v1"
CANDIDATE_SCHEMA = "hardbench-v5-rubric-candidate/v1"
PROJECTION_SCHEMA = "hardbench-v5-blind-projection/v1"
EVIDENCE = {"state": "state", "event": "event", "geometry": "geometry", "image": "image",
            "video": "video", "audio": "audio", "code": "source", "hud": "image", "console": "event"}
EVIDENCE_REQUIREMENTS = {
    "hud": "Actual rendered HUD, not a source string or internal state value.",
    "console": "The host console_error_collection covering the actual tested actions.",
}

HISTORICAL_MODEL = re.compile(r"opus\s*\d|kimi\s*k?\d|本批\s*kimi|gpt[\s-]*\d(?:\.\d)?|would_fail|五模型", re.I)
REVIEW_RULES = """
This is an imported, selected HardBench v5 candidate. Review only the supplied active
parents and atoms, including any declared unresolved limitations. Do not require
reinstating retired atoms, invent historical verdicts, or change the candidate.
Prompt excerpts may contextualize a title-only parent or an explicit scope distinction.
Keep genuine findings as advisory; they are neither game verdicts nor approval.
"""


def read_object(raw):
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text")
    return value


def blind(value, field):
    value = text(value, field)
    if HISTORICAL_MODEL.search(value):
        raise ValueError(f"{field}: model-specific history needs an explicit blind projection")
    return value


def candidate_input_hash(request, tracks):
    return specification_hash({"request": request, "parent_tracks": tracks})


def load_projections(path, source_ref):
    raw = path.read_bytes()
    document = read_object(raw)
    if (set(document) != {"schema", "tasks"} or document["schema"] != PROJECTION_SCHEMA
            or not isinstance(document["tasks"], dict)):
        raise ValueError(f"Expected a {PROJECTION_SCHEMA} sidecar")
    if source_ref["task"] not in document["tasks"]:
        return {}, None
    entry = document["tasks"][source_ref["task"]]
    if (not isinstance(entry, dict) or set(entry) != {"source_sha256", "replacements"}
            or entry["source_sha256"] != source_ref["sha256"]):
        raise ValueError("Projection sidecar does not match the source JSON SHA-256")
    replacements = entry["replacements"]
    if not isinstance(replacements, dict) or not replacements:
        raise ValueError("Projection sidecar requires atom field replacements")
    projections = {}
    for aid, fields in replacements.items():
        if not isinstance(fields, dict) or not fields or set(fields) - {"do", "tolerance"}:
            raise ValueError("Projection sidecar may only replace do or tolerance")
        for key, replacement in fields.items():
            projections[aid, key] = blind(replacement, f"{aid}.{key} projection")
    return projections, hashlib.sha256(raw).hexdigest()


# An author opts an atom into "either observation channel is enough" by writing one of these
# SENTENCES in its notes (or tolerance). Imports never infer it.
#
# The literal token "evidence_any_of" is deliberately NOT a marker. Measured over the corpus:
# ~10% of atom notes are machine-generated JSON blobs carrying the projection of the native
# contract, so the key NAME "evidence_any_of" appears in them whenever the native contract had
# alternative routes. Matching it as a marker hit 104 atoms in T122/T145 alone, none of which was
# an author writing a sentence -- 45 final-round atoms then expanded into PASS bundles that
# contradicted the contract embedded in the very note that triggered them.
# IGNORECASE because an author writing a sentence capitalises its first letter: measured, the
# pattern matched "either channel is enough" and silently missed "Either channel is enough",
# which is how a human would actually write it at the start of a note.
ALTERNATIVE_EVIDENCE_MARKER = re.compile(r"either\s+(?:one|channel|source)\s+is\s+enough|"
                                         r"任一(?:通道|证据)即可",
                                         re.IGNORECASE)


def _declared_alternative_routes(source):
    """The author's own alternative evidence routes, shape-validated, or [] when absent.

    A declaration is a list of routes; each route is a non-empty list of evidence kinds (or
    {"kind": ...} objects). Anything else -- a string, a dict, a malformed entry -- is refused
    loudly rather than coerced: a silent truthiness read is what let a serialised contract's key
    name act as an authorial sentence.
    """
    declared = source.get("evidence_any_of")
    if declared is None:
        return []
    if not isinstance(declared, list) or not declared:
        raise ValueError(f"{source.get('atom_id')}: evidence_any_of must be a non-empty list of routes")
    routes = []
    for route in declared:
        if not isinstance(route, list) or not route:
            raise ValueError(f"{source.get('atom_id')}: each evidence_any_of route must be a non-empty list")
        entries = []
        for entry in route:
            kind = entry.get("kind") if isinstance(entry, dict) else entry
            if not isinstance(kind, str) or kind not in EVIDENCE:
                raise ValueError(f"{source.get('atom_id')}: unsupported evidence kind in "
                                 f"evidence_any_of: {kind!r}")
            entries.append({"kind": EVIDENCE[kind],
                            "requirement": (entry.get("requirement") if isinstance(entry, dict) else None)
                            or EVIDENCE_REQUIREMENTS.get(kind)
                            or f"Collect the declared {kind} evidence for this check."})
        routes.append(entries)
    return routes


def project_round(row, request, projections):
    checkpoint = request["checkpoint"]
    audit, rubrics = [], []
    contexts = [*request["history"], request]
    for parent in [*row["parents"], *row["hidden_parents"]]:
        pid, original = parent["parent_id"], parent["parent_text"]
        rubric = {"criterion_id": pid, "original_text": original, "weight": parent["weight"],
                  "requirements": [], "atoms": [], "unresolved": []}
        for source in parent["atoms"]:
            aid = source["atom_id"]
            rewritten, fields = [], {}
            for key in ("text", "check", "when", "do", "expect", "tolerance"):
                value = source.get(key)
                if (aid, key) in projections:
                    if not isinstance(value, str) or not HISTORICAL_MODEL.search(value):
                        raise ValueError(f"{aid}.{key}: projection must target known model history")
                    value = projections.pop((aid, key))
                    rewritten.append(key)
                fields[key] = None if key == "tolerance" and value is None else blind(value, f"{aid}.{key}")
            kinds = source["evidence"]
            if not isinstance(kinds, list) or not kinds or any(k not in EVIDENCE for k in kinds):
                raise ValueError(f"{aid}: missing or unsupported v5 evidence kind")
            raw_quote = source.get("source_quote")
            quote = raw_quote if raw_quote and raw_quote in original else original
            record = {
                "atom_id": aid, "parent_id": pid, "declared_evidence": kinds,
                "rewritten_fields": rewritten,
                "quote_binding": "exact_parent" if quote == raw_quote else "declared_parent",
            }
            audit.append(record)
            notes = source.get("notes", "")
            limitation = None
            if "判负须附" in notes or notes.startswith("[code-method-parent-projection/"):
                limitation = "Conditional source proof for FAIL is not representable as a common evidence list."
            elif "proposed method:" in notes or "拟HOW修订" in notes:
                limitation = "Source-only method is explicitly proposed, not authorized."
            if limitation:
                record["status"] = "UNRESOLVED_EVIDENCE_POLICY"
                rubric["unresolved"].append({"source_quote": quote, "reason": f"{aid}: {limitation}"})
                continue
            if source["parent_id"] != pid:
                raise ValueError(f"{aid}: atom's parent link differs from its enclosing parent")
            evidence = {}
            has_hud = "hud" in kinds
            obs_channels = []
            for kind in ("state", "image", "geometry", "video"):
                if kind in kinds and not (has_hud and kind in {"image", "video"}) and kind not in obs_channels:
                    obs_channels.append(kind)
            # Whether two declared observation channels may satisfy the atom ALTERNATIVELY
            # (either one is enough) or must BOTH be present.
            #
            # Default is both. Measured against the 4,895 labelled final-round atoms, 1,994 declare
            # state + (image|hud); 775 of them (39%) must keep both sources and no mechanical rule
            # separates them from the 1,208 that need only one:
            #   * 296 visual_appearance       -- the requirement is what the screen shows
            #   * 191 consistency_crosscheck  -- the requirement is that state and screen AGREE,
            #                                    so accepting one source is exactly how
            #                                    "display does not match the value" passes
            #   * 288 comparative / input_mapping / statistical / determinism / ai / static / perf
            # Text regexes reached 58% recall at 19% false positives (an earlier revision of this
            # file tried exactly that); the instrument list reached 42% at 44%. The distinction is
            # semantic ("what relation must be proven"), not lexical, so the import must not guess.
            #
            # An author who means "either channel is fine" declares it explicitly, either in the
            # atom itself (evidence_any_of) or in its notes with the marker above.
            # An author's STRUCTURED declaration is data, not a flag: use its routes verbatim.
            # Reading it only for truthiness and then synthesising [[state],[image],...] from
            # scratch would split an authored AND-branch into independent OR branches and invent
            # image-only / video-only PASS routes the author never wrote (verified on synthetic
            # input: declared [[state,image],[video]] imported as [[state],[image],[video]]).
            declared_routes = _declared_alternative_routes(source)
            prose_marker = bool(
                ALTERNATIVE_EVIDENCE_MARKER.search(str(source.get("notes") or ""))
                or ALTERNATIVE_EVIDENCE_MARKER.search(str(source.get("tolerance") or "")))
            # A prose opt-in still has to say which channels are interchangeable; the atom's own
            # observation channels are the only candidates, and it needs at least two of them.
            expand_obs = (bool(declared_routes) or prose_marker) and len(obs_channels) >= 2
            for kind in kinds:
                if kind == "event":
                    continue  # Encoded as explicit alternative routes below.
                if has_hud and kind in {"image", "video"}:
                    continue  # Explicit HUD requirement already covers the rendered channel.
                if expand_obs and kind in obs_channels:
                    continue  # Expanded as alternative observation routes below.
                native = EVIDENCE[kind]
                requirement = EVIDENCE_REQUIREMENTS.get(kind)
                if requirement or native not in evidence:
                    evidence[native] = requirement or f"Collect the declared {kind} evidence for this check."
            if declared_routes:
                channel_routes = declared_routes
            elif expand_obs:
                channel_routes = (
                    [[{"kind": EVIDENCE[k],
                       "requirement": f"Collect the declared {k} evidence for this check."}]
                     for k in obs_channels])
            else:
                channel_routes = []
            if channel_routes:
                record["channel_alternatives"] = {
                    "declared": [route[0]["kind"] for route in channel_routes],
                    "source": "author_routes" if declared_routes else "prose_marker",
                    # The routes that were ACTUALLY emitted, so the audit describes the artifact
                    # rather than an intermediate list (a compound event branch multiplies them).
                    "routes": [route[0]["kind"] for route in channel_routes],
                }
            routes = []
            if "event" in kinds:
                # A native event log or timed state transitions; most games keep no such log.
                event_routes = [[{"kind": "event", "requirement": NATIVE_EVENT_LOG_REQUIREMENT}],
                                [{"kind": "state", "requirement": STATE_TRANSITION_EVENT_REQUIREMENT}]]
                if channel_routes:
                    routes = [er if er[0]["kind"] == cr[0]["kind"] else [*er, *cr]
                              for er in event_routes for cr in channel_routes]
                else:
                    routes = event_routes
                    evidence = evidence or {
                        "state": "Actual runtime observations carrying the selected route's event evidence."}
                record["event_evidence"] = "evidence_any_of: native_event_log | state_transition"
            elif channel_routes:
                routes = channel_routes
            modalities = {EVIDENCE[kind] for kind in kinds}
            dimension = ("AUDIO" if modalities == {"audio"} else
                         "VISUAL" if modalities <= {"image", "video"} else "LOGIC")
            refs = [{"kind": "rubric", "checkpoint": checkpoint, "criterion_id": pid,
                     "quote": quote, "purpose": "requirement", "supports": fields["check"]}]
            if raw_quote and raw_quote != quote and not HISTORICAL_MODEL.search(raw_quote):
                for excerpt in raw_quote.split("\n[…]\n"):
                    match = next((c for c in reversed(contexts)
                                  if excerpt.strip() and excerpt in c["task_prompt"]), None)
                    if match is not None:
                        refs.append({"kind": "task_prompt", "checkpoint": match["checkpoint"],
                                     "criterion_id": None, "quote": excerpt, "purpose": "definition",
                                     "supports": fields["check"]})
                if len(refs) > 1:
                    record["quote_binding"] = "declared_parent_and_verified_prompt"
            # Preserve source wording, including check/expect distinctions and matching windows.
            # Flat v5 has no structured role, timing classification, or separately scored cases.
            rubric["requirements"].append({"id": aid, "source_quote": quote, "observable": fields["check"]})
            rubric["atoms"].append({
                "id": aid, "requirement_id": aid, "dimension": dimension, "category": "MECHANICS",
                "template": {"property": fields["text"], "observable": fields["check"], "numeric_mode": None,
                             "temporal_mode": None, "throughout": False},
                "role": None, "role_reason": "No authored role in the v5 export.",
                "open_questions": ["Role not declared in the source export."],
                "source_refs": refs, "shared_execution_id": None,
                "contract": {"target": {"description": fields["text"], "identity_rule": fields["check"]},
                             "conditions": [fields["when"]], "input_or_trigger": fields["do"],
                             "expected": fields["expect"],
                             "evidence": [{"kind": k, "requirement": v} for k, v in evidence.items()],
                             **({"evidence_any_of": routes} if routes else {}),
                             "observation": {"start": fields["when"], "end": "After the declared check window.",
                                             "clock": None, "sampling": None},
                             "tolerance": {"value": None, "basis": fields["tolerance"] or "Not declared in the export."},
                             "cases": []},
            })
            record["status"] = "CANDIDATE"
        rubrics.append(rubric)
    return {"checkpoint": checkpoint, "rubrics": rubrics}, audit


def validate_candidate(document, request, criteria):
    tracks = {row["id"]: row["rubric_track"] for row in criteria}
    if (document.get("schema") != CANDIDATE_SCHEMA
            or document.get("input_sha256") != candidate_input_hash(request, tracks)):
        raise ValueError("HardBench v5 candidate differs from its bound prompt, history, or criteria")
    detailed = DetailedRubrics.model_validate(document["detailed_rubrics"])
    detailed.validate_against(DecompositionRequest.model_validate(request))
    return detailed


def validate_publication(candidate, artifact, path, *, judge_api=None):
    detailed = DetailedRubrics.model_validate(candidate["detailed_rubrics"]).model_dump(mode="json")
    origin = artifact.get("review_origin", {})
    if (path is None or artifact.get("assurance_mode") != "advisory_audit"
            or artifact["detailed_rubrics"] != detailed
            or origin.get("kind") != "HARDBENCH_V5_ADVISORY_REVIEW"
            or origin.get("source") != candidate["source"]
            or origin.get("candidate_sha256") != specification_hash(candidate)):
        raise ValueError("Published HardBench specification differs from the imported candidate")
    path = Path(path).with_name("response.json")
    raw = read_object(path.read_bytes())
    if (origin.get("response_sha256") != specification_hash(raw)
            or artifact["semantic_audit"] != SemanticReview.model_validate(raw).model_dump(mode="json")):
        raise ValueError("Published HardBench specification differs from the retained review")
    if judge_api is not None:
        from app.services.judge_provenance import verify_invocation

        calls = list((path.parent / "invocations").glob("*/process.json"))
        if len(calls) != 1:
            raise ValueError("Direct judge review requires exactly one provider invocation")
        verified = verify_invocation(calls[0].parent)
        process = verified["process"]
        actual = {k: process.get(k) for k in ("api_protocol", "model", "endpoint_sha256", "transport")}
        actual["request_parameters"] = process.get("request_parameters", {}).get("sent")
        if verified["parsed"] != raw or process["name"] != "review" or actual != judge_api:
            raise ValueError("Published review differs from its frozen direct judge API settings or response")


def prepare_trajectory(decomposition_path, bindings_path, output_dir) -> Path:
    """Return a trajectory manifest backed by exact inputs and unreviewed candidates."""
    decomposition_path, bindings_path, output_dir = map(lambda p: Path(p).resolve(),
                                                        (decomposition_path, bindings_path, output_dir))
    raw = decomposition_path.read_bytes()
    bindings_raw = bindings_path.read_bytes()
    source, binding = read_object(raw), read_object(bindings_raw)
    if source.get("schema_version") != SOURCE_SCHEMA:
        raise ValueError(f"Expected {SOURCE_SCHEMA}")
    source_rounds, bound = source["rounds"], binding["rounds"]
    cps = list(range(1, len(source_rounds) + 1))
    if (not cps or [r["round"] for r in source_rounds] != cps
            or any(type(r["round"]) is not int for r in source_rounds)
            or any(type(r["checkpoint"]) is not int for r in bound)
            or sorted(r["checkpoint"] for r in bound) != cps):
        raise ValueError("Bind every source checkpoint exactly once; source rounds must be consecutive")
    bound = {r["checkpoint"]: r for r in bound}
    root = (bindings_path.parent / text(binding.get("root"), "root")).resolve()
    if output_dir.is_relative_to(root):
        raise ValueError("Write evaluation inputs outside the game root")
    isolated = binding.get("isolated_checkpoints", False)
    if type(isolated) is not bool:
        raise ValueError("isolated_checkpoints must be a JSON boolean")
    if isolated:
        root = folder_root(str(root))
    else:
        entries = set(scan_folder(str(root))["entries"])
    manifest = {"scoring_protocol": RUBRIC_CP_PROTOCOL, "scoring_mode": "scene_harness",
                "root": str(root), "title": text(source["title"], "title"), "final_checkpoint": len(cps),
                "rounds": []}
    if isolated:
        manifest["isolated_checkpoints"] = True
    for key in ("judge_harness", "progress_harness", "decomposition_harness", "judge_timeout",
                "task_timeout", "record_video", "checkpoint_concurrency", "evaluation_scope",
                "final_checkpoint_only_submission", "evaluator_sha256",
                "evaluation_policy", "evaluation_policy_source"):
        if key in binding:
            manifest[key] = binding[key]
    if "judge_api" in binding:
        from app.services import terra_judge

        selected_harness = terra_judge.select(
            binding.get("judge_harness"),
            binding.get("progress_harness"),
            binding.get("decomposition_harness"),
        )
        identity = terra_judge.DirectJudge.configured(selected_harness).identity
        if binding["judge_api"] != identity:
            raise ValueError("Unexpected judge API binding")
        manifest["judge_api"] = identity
    source_ref = {"schema": SOURCE_SCHEMA, "task": text(source["task_key"], "task_key"),
                  "sha256": hashlib.sha256(raw).hexdigest()}
    projections, projection_sha256 = {}, None
    if "projection_file" in binding:
        projection_path = bindings_path.parent / text(binding["projection_file"], "projection_file")
        projections, projection_sha256 = load_projections(projection_path, source_ref)
    reports = []
    atom_ids = set()
    final_only_scope = binding.get("evaluation_scope") == "final_checkpoint"
    final_cp = len(cps)
    for cp, row in zip(cps, source_rounds):
        item = bound[cp]
        raw_entry = item.get("entry")
        if final_only_scope and cp < final_cp and raw_entry is None:
            # Trimmed final-round-only submission: prior checkpoints omit game files while
            # keeping full 1..N prompts/rubrics for final-round history compilation.
            entry = None
        else:
            entry = text(raw_entry, f"cp{cp} entry")
            scan_entry = entry
            if isolated:
                directory = f"cp{cp:02d}"
                prefix, _, scan_entry = entry.partition("/")
                cp_root = root / directory
                if prefix != directory or not scan_entry or cp_root.resolve() != cp_root:
                    raise ValueError(f"cp{cp}: entry must be inside its own {directory}/ directory")
                entries = set(scan_folder(str(cp_root))["entries"])
            if scan_entry not in entries:
                raise ValueError(f"cp{cp}: missing actual game entry: {entry}")
        prompt_file = (bindings_path.parent / text(item["prompt_file"], f"cp{cp} prompt_file")).resolve()
        prompt_raw = prompt_file.read_bytes()
        prompt = blind(prompt_raw.decode("utf-8-sig"), f"cp{cp} original prompt")
        criteria = []
        for key, track in (("parents", "public"), ("hidden_parents", "hidden")):
            for parent in row[key]:
                pid = blind(parent["parent_id"], "parent_id")
                original = blind(parent["parent_text"], f"{pid}.parent_text")
                weight = parent["weight"]
                if type(weight) not in {int, float}:
                    raise ValueError(f"{pid}: weight must be a JSON number")
                effective_weight(weight)
                criteria.append({"id": pid, "description": original, "weight": weight, "rubric_track": track})
                if not parent["atoms"] or parent.get("unresolved"):
                    raise ValueError(f"{pid}: empty atoms or source unresolved fields need explicit handling")
                for atom in parent["atoms"]:
                    aid = blind(atom["atom_id"], "atom_id")
                    if aid in atom_ids or atom["parent_id"] != pid:
                        raise ValueError(f"{aid}: duplicate atom or mismatched parent link")
                    atom_ids.add(aid)
        manifest["rounds"].append({"checkpoint": cp, "entry": entry, "prompt": prompt, "criteria": criteria})
        report = {"checkpoint": cp, "prompt": {"path": str(prompt_file),
                                                "sha256": hashlib.sha256(prompt_raw).hexdigest()}}
        if "rubric_file" in item:
            path = (bindings_path.parent / text(item["rubric_file"], "rubric_file")).resolve()
            report["rubric"] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        reports.append(report)
    candidates = {}
    for item, compiled, row, report in zip(manifest["rounds"], compile_rounds(manifest), source_rounds, reports):
        request = DecompositionRequest.model_validate(compiled["decomposition_request"]).model_dump(mode="json")
        detailed, audit = project_round(row, request, projections)
        tracks = {c["id"]: c["rubric_track"] for c in compiled["criteria"]}
        candidate = {"schema": CANDIDATE_SCHEMA, "source": source_ref,
                     "input_sha256": candidate_input_hash(request, tracks), "detailed_rubrics": detailed}
        validate_candidate(candidate, request, compiled["criteria"])
        name = f"cp{item['checkpoint']:02d}.candidate.json"
        candidates[name] = candidate
        item["rubric_candidate_file"] = name
        report.update(candidate=name, counts=dict(Counter(r["status"] for r in audit)), atoms=audit)
    if projections:
        raise ValueError("Projection sidecar targets unknown or inactive atoms")
    output_dir.mkdir(parents=True, exist_ok=False)
    for name, candidate in candidates.items():
        atomic_write_json(output_dir / name, candidate, exclusive=True)
    audit_document = {
        "source": {**source_ref, "path": str(decomposition_path)},
        "bindings_sha256": hashlib.sha256(bindings_raw).hexdigest(), "rounds": reports,
        "semantic_review": "NOT_RUN", "evidence_capture": "NOT_RUN", "formal_ranking": False,
    }
    if projection_sha256 is not None:
        audit_document["projection_sha256"] = projection_sha256
    atomic_write_json(output_dir / "import-audit.json", audit_document, exclusive=True)
    path = output_dir / "trajectory.json"
    atomic_write_json(path, manifest, exclusive=True)
    return path


SPEC_REVIEW_ATTEMPTS = 3


async def _advisory_review(call, work, prompt, request, detailed, *, harness, timeout):
    """One advisory semantic review that survives transient and malformed responses.

    This single call gates every checkpoint, so a 429, a crashed CLI or a response with the wrong
    shape used to leave the whole checkpoint without a specification. Transient failures are
    waited out; a response that fails host validation (shape, ids, protocol, never its findings)
    is asked for again, at most SPEC_REVIEW_ATTEMPTS times. Every retry is recorded.

    A review by the direct Terra API is published bound to exactly one provider invocation
    (validate_publication with judge_api), so it keeps that single call: no wait and no re-ask.
    """
    from app.services import terra_judge
    from app.services.model_call_retry import call_with_retry
    from app.services.scene_harness import InvalidAttempt

    request_model = DecompositionRequest.model_validate(request)
    if harness in terra_judge.HARNESSES:
        raw_review = await call(work, prompt, "review", harness, timeout, data_only=True)
        atomic_write_json(work / "response.json", raw_review)
        review = SemanticReview.model_validate(raw_review)
        review.validate_against(request_model, detailed)
        return raw_review, review
    waits, failures = [], []
    for attempt in range(1, SPEC_REVIEW_ATTEMPTS + 1):
        attempt_prompt = prompt if not failures else prompt + (
            "\nThe previous review response failed host validation of its shape, ids or protocol "
            "(not of its findings). Return a complete new review matching schema.json. "
            "Validation error: " + failures[-1]["error"][:2000] + "\n")
        accepted = False
        try:
            raw_review = await call_with_retry(call, work, attempt_prompt, "review", harness, timeout,
                                               ledger=waits, data_only=True)
            atomic_write_json(work / "response.json", raw_review)
            review = SemanticReview.model_validate(raw_review)
            review.validate_against(request_model, detailed)
        except InvalidAttempt as error:
            # Only an unparseable or error-field answer is malformed; a crashed or rate-limited call
            # that outlived its waits is an infrastructure failure and propagates.
            if not str(error.detail).startswith("review:"):
                raise
            failures.append({"attempt": attempt, "error": str(error)[:4000]})
        except (ValueError, TimeoutError) as error:
            # A malformed answer, or a call that timed out again after its own retry.
            failures.append({"attempt": attempt, "error": f"{type(error).__name__}: {error}"[:4000]})
        else:
            accepted = True
            if waits or failures:
                # The published review_prompt_sha256 names the base prompt (resume compares it);
                # a re-asked answer was produced by the extended prompt, recorded here.
                atomic_write_json(work / "review-retries.json", {
                    "transient_waits": waits, "invalid_responses": failures,
                    "accepted_prompt_sha256": hashlib.sha256(attempt_prompt.encode("utf-8")).hexdigest()})
            return raw_review, review
        finally:
            if (waits or failures) and not accepted:
                atomic_write_json(work / "review-retries.json", {"transient_waits": waits, "invalid_responses": failures})
    raise ValueError(f"advisory review failed host validation {SPEC_REVIEW_ATTEMPTS} times: {failures[-1]['error']}")


async def review_candidate(candidate, request, criteria, work, *, harness, timeout, model_call=None):
    """Freeze exactly the imported atoms only after an actual advisory review response."""
    from app.services.rubric_decomposition.prompt import REVIEW_PROMPT
    from app.services.scene_harness import invoke_json

    detailed = validate_candidate(candidate, request, criteria)
    work.mkdir(parents=True, exist_ok=False)
    payload = {"original_request": request, "candidate": detailed.model_dump(mode="json")}
    prompt = REVIEW_PROMPT + REVIEW_RULES
    atomic_write_json(work / "request.json", payload)
    atomic_write_json(work / "schema.json", SemanticReview.model_json_schema())
    (work / "prompt.txt").write_text(prompt, encoding="utf-8")
    raw_review, review = await _advisory_review(model_call or invoke_json, work, prompt, request, detailed,
                                                harness=harness, timeout=timeout)
    semantic = review.model_dump(mode="json")
    ids = [row["id"] for row in request["rubrics"]]
    artifact = {
        "module": "rubric_decomposition", "version": VERSION, "status": "SPECIFICATION_ONLY",
        "harness": harness, "assurance_mode": "advisory_audit",
        "prompt_sha256": specification_hash(payload),
        "review_prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "input": request, "detailed_rubrics": payload["candidate"],
        "parent_tracks": {row["id"]: row["rubric_track"] for row in criteria},
        "semantic_audit": semantic,
        "joint_audit": {"checked_original_ids": ids, "checked_parent_ids": ids,
                        "issues": [], "semantic_audit": semantic},
        "review_origin": {"kind": "HARDBENCH_V5_ADVISORY_REVIEW", "source": candidate["source"],
                          "candidate_sha256": specification_hash(candidate),
                          "response_sha256": specification_hash(raw_review)},
    }
    artifact = validate_rubric_specification(artifact, criteria, prompt=request["task_prompt"])
    atomic_write_json(work / "detailed_rubrics.json", artifact, exclusive=True)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decomposition", required=True, type=Path)
    parser.add_argument("--bindings", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    print(prepare_trajectory(args.decomposition, args.bindings, args.output_dir))


if __name__ == "__main__":
    main()
