"""Incrementally recover one frozen partial specification with independent review.

Each process handles one CP, sequentially. Run at most two such processes when
sharing the provider. Budgets are lifetime limits, including across --resume.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.deepseek_judge import DEFAULT_BASE_URL, generation_request_parameters
from app.services.evidence_contract import canonical_hash
from app.services.judge_provenance import InvocationResult, verify_invocation
from app.services.judge_request_parameters import generation_parameters
from app.services.rubric_decomposition.prompt import PROMPT, REVIEW_PROMPT, REVISE_PROMPT
from app.services.rubric_decomposition.schema import (
    DecompositionRequest, DetailedRubrics, RubricBreakdown, SemanticReview,
)
from app.services.rubric_decomposition.service import _validate_candidate_rows, _validate_review_rows
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_harness import invoke_json
from app.services.scoring import JudgeUnmeasurable


class RecoveryPaused(RuntimeError):
    """Infrastructure stopped this CP; candidates and unused budgets remain resumable."""


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def provider_identity(harness):
    if not harness.startswith("deepseek-api+") or not harness.split("+", 1)[1]:
        raise ValueError("recovery requires an explicit deepseek-api+MODEL data-only API harness")
    endpoint = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("provider endpoint must be HTTP(S) without credentials/query/fragment")
    return {"harness": harness, "endpoint": endpoint,
            "parameters": generation_request_parameters(harness.split("+", 1)[1]),
            "use_curl": os.environ.get("JUDGE_USE_CURL") == "1",
            "transport_label": os.environ.get("JUDGE_TRANSPORT")}


def code_identity():
    files = [Path(__file__), *[ROOT / name for name in (
        "app/services/rubric_decomposition/prompt.py",
        "app/services/rubric_decomposition/service.py",
        "app/services/rubric_decomposition/schema.py",
        "app/services/rubric_specification.py", "app/services/rubric_semantics.py",
        "app/services/scene_harness.py", "app/services/deepseek_judge.py",
        "app/services/judge_provenance.py", "app/services/judge_request_parameters.py",
        "app/services/model_json_envelope.py", "app/services/evidence_contract.py",
        "app/services/scoring.py", "app/config.py",
    )]]
    return {str(path.relative_to(ROOT)): sha(path) for path in files}


@contextmanager
def output_lock(output):
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".recovery.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another recovery process owns this output") from error
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def new_round(parent_ids):
    return {"parent_ids": parent_ids, "rows": {}, "reviews": {}, "generation": [],
            "review": [], "generation_origins": {}, "review_origins": {}}


class Recovery:
    def __init__(self, source, output, original, identity, state, model_call):
        self.source, self.output, self.original = source, output, original
        self.identity, self.state, self.model_call = identity, state, model_call
        self.request = DecompositionRequest.model_validate(original["input"])
        self.original_rows = {r["criterion_id"]: r for r in original["detailed_rubrics"]["rubrics"]}
        self.original_reviews = {r["criterion_id"]: r for r in original["semantic_review"]["rubrics"]}

    def persist(self):
        save(self.output / "state.json", self.state)

    def track(self, path):
        self.state["artifacts"][str(path.relative_to(self.output))] = sha(path)

    def write(self, path, value):
        save(path, value)
        self.track(path)

    def track_call(self, record):
        for path in (self.output / record["directory"]).rglob("*"):
            if path.is_file():
                self.track(path)

    def retained_response(self, record):
        """Reparse the provider wire, including calls interrupted before response.json."""
        work = self.output / record["directory"]
        processes = list((work / "invocations").glob("*/process.json"))
        if not processes:
            if record.get("invocation") or (work / "response.json").exists():
                raise ValueError("saved response lacks its provider invocation")
            return None
        if len(processes) != 1:
            raise ValueError("one attempt must have exactly one provider invocation")
        invocation = processes[0].parent
        checked = verify_invocation(invocation, require_completed=False)
        process = checked["process"]
        provider = self.identity["provider"]
        expected_parameters = generation_parameters(provider["parameters"], source="api_request")["sent"]
        expected_transport = provider["transport_label"] or (
            "stepfun-openai-chat" if "stepfun" in provider["endpoint"] else "deepseek-openai-chat")
        if provider["use_curl"]:
            expected_transport += "-hard-timeout"
        if (process["name"] != record["name"]
                or process["model"] != provider["harness"].split("+", 1)[1]
                or process["endpoint_sha256"] != hashlib.sha256(provider["endpoint"].encode()).hexdigest()
                or process.get("request_parameters", {}).get("sent") != expected_parameters
                or process["transport"] != expected_transport):
            raise ValueError("provider invocation identity/settings changed")
        alias = read(work / f"{record['name']}-request.json")
        prompt = (invocation / "prompt.txt").read_text(encoding="utf-8")
        if (alias.get("model") != process["model"] or alias.get("prompt") != prompt
                or not prompt.startswith((work / "prompt.txt").read_text(encoding="utf-8"))):
            raise ValueError("provider invocation prompt binding changed")
        relative = str(invocation.relative_to(work))
        if record.get("invocation", relative) != relative:
            raise ValueError("provider invocation path changed")
        record.update(invocation=relative, budget_consumed=True)
        if process["status"] != "completed":
            return None
        if (work / "response.json").exists() and read(work / "response.json") != checked["parsed"]:
            raise ValueError("saved response differs from verified provider wire")
        return InvocationResult(checked["parsed"], relative)

    def retain_response(self, record, response):
        work = self.output / record["directory"]
        if not (work / "response.json").exists():
            self.write(work / "response.json", response)
        record["response_sha256"] = sha(work / "response.json")
        self.track_call(record)
        self.persist()

    def pause(self, round_, phase, record):
        pending = [cid for cid in round_["parent_ids"] if cid not in round_["rows"]] if phase == "generation" else [
            cid for cid in round_["rows"] if cid not in round_["reviews"]]
        for cid in pending:
            self.state["parent_status"][cid] = {
                "criterion_id": cid, "status": "INFRA_FAILED", "phase": phase,
                "reason": record["error"], "candidate_retained": cid in round_["rows"]}
        self.state["pause"] = {"phase": phase, "directory": record["directory"], "reason": record["error"]}
        self.persist()

    def reserved_atoms(self, current):
        rows = list(self.original_rows.values()) + [item["row"] for item in self.state["published"].values()]
        # Also reserve generated candidates whose review has not finished.
        for batch in self.state["batches"]:
            for round_ in batch["rounds"]:
                if round_ is current:
                    rows.extend(round_["rows"].values())
                elif not (len(batch["rounds"]) > 1 and round_ is batch["rounds"][0]):
                    rows.extend(round_["rows"].values())
        return sorted({a["id"] for row in rows for a in row["atoms"]})

    async def call(self, round_, phase, material, prompt, name, folder):
        attempts = round_[phase]
        # The transport can finish before this wrapper saves its response/slot.
        if attempts and attempts[-1]["status"] == "RUNNING":
            record = attempts[-1]
            response = self.retained_response(record)
            if response is not None:
                self.retain_response(record, response)
                return response, record
            record.update(status="INTERRUPTED" if record["budget_consumed"] else "NOT_SENT",
                          error="Interrupted without a completed provider response.")
            self.track_call(record)
            self.persist()
        if sum(record["budget_consumed"] for record in attempts) >= self.identity["max_transport_attempts"]:
            return None, None
        work = folder / phase / f"attempt-{len(attempts) + 1:02d}"
        record = {"directory": str(work.relative_to(self.output)), "status": "RUNNING",
                  "name": name, "harness": self.identity["provider"]["harness"], "budget_consumed": False}
        attempts.append(record)
        self.state.pop("pause", None)
        self.persist()
        work.mkdir(parents=True, exist_ok=False)
        self.write(work / "request.json", material)
        self.write(work / "schema.json", (SemanticReview if phase == "review"
                                         else DetailedRubrics).model_json_schema())
        (work / "prompt.txt").write_text(prompt, encoding="utf-8")
        self.track(work / "prompt.txt")
        self.persist()
        try:
            raw = await self.model_call(work, prompt, name, record["harness"],
                                        self.identity["timeout"], data_only=True)
        except BaseException as error:
            completed = self.retained_response(record)
            record["error"] = f"{type(error).__name__}: {error}"
            if isinstance(error, Exception) and completed is None:
                record["status"] = "INFRA_FAILED" if record["budget_consumed"] else "NOT_SENT"
            self.track_call(record)
            self.persist()
            if not isinstance(error, Exception):
                raise
            if completed is not None:
                self.retain_response(record, completed)
                return completed, record
            if (not record["budget_consumed"]
                    or isinstance(error, JudgeUnmeasurable) and not error.retryable):
                self.pause(round_, phase, record)
                raise RecoveryPaused(f"recovery paused: {record['error']}") from error
            return None, record
        response = self.retained_response(record)
        if (response is None or response != raw
                or getattr(raw, "invocation_path", None) != response.invocation_path):
            raise ValueError("model call lacks its matching verified provider response")
        self.retain_response(record, response)
        return response, record

    def finish_call(self, record, status, error=None):
        record["status"] = status
        if error:
            record["error"] = error
        self.track_call(record)
        self.persist()

    def origin(self, record):
        return {key: record[key] for key in
                ("directory", "name", "harness", "response_sha256", "invocation") if key in record}

    async def generate(self, round_, previous, folder):
        parents = {r["id"]: r for r in self.original["input"]["rubrics"]}
        while missing := [cid for cid in round_["parent_ids"] if cid not in round_["rows"]]:
            reserved = self.reserved_atoms(round_)
            material = {
                **copy.deepcopy(self.original["input"]),
                "rubrics": [parents[cid] for cid in missing],
                "original_request": self.original["input"],
                "pending_parent_ids": missing,
                "frozen_parent_ids": list(self.original_rows) + list(self.state["published"]),
                "reserved_atom_ids": reserved,
                "atom_id_instruction": "Use the complete criterion_id followed by .aN for new atom IDs; never reuse reserved_atom_ids.",
                "original_parent_status": [r for r in self.original.get("parent_status", [])
                                           if r["criterion_id"] in missing],
                "validation_feedback": {cid: self.state["parent_status"].get(cid) for cid in missing},
            }
            if previous is not None:
                material.update(
                    candidate={"checkpoint": self.request.checkpoint,
                               "rubrics": [previous["rows"][cid] for cid in missing]},
                    review_issues=[previous["reviews"][cid] for cid in missing])
            raw, record = await self.call(round_, "generation", material,
                REVISE_PROMPT if previous is not None else PROMPT,
                "revision" if previous is not None else "decomposition", folder)
            if record is None:
                break
            if raw is None:
                for cid in missing:
                    self.state["parent_status"][cid] = {
                        "criterion_id": cid, "status": "INFRA_FAILED", "phase": "generation",
                        "reason": record.get("error", "No response")}
                self.persist()
                continue
            try:
                rows, statuses = _validate_candidate_rows(raw, self.request,
                    required_ids=missing, reserved_atom_ids=reserved)
                for cid, candidate in list(rows.items()):
                    if any(not re.fullmatch(re.escape(cid) + r"\.a[1-9][0-9]*", atom.id)
                           for atom in candidate.atoms):
                        del rows[cid]
                        statuses[cid] = {"status": "SCHEMA_INVALID",
                            "reason": "New atom IDs must use their complete criterion_id followed by .aN"}
                for cid in missing:
                    if cid in rows:
                        round_["rows"][cid] = rows[cid].model_dump(mode="json")
                        round_["generation_origins"][cid] = self.origin(record)
                        self.state["parent_status"][cid] = {
                            "criterion_id": cid, "status": "REVIEW_INCOMPLETE",
                            "reason": "Validated candidate retained; independent review pending"}
                    else:
                        self.state["parent_status"][cid] = {"criterion_id": cid, **statuses[cid]}
                self.finish_call(record, "VALIDATED")
            except (ValueError, TypeError) as error:
                for cid in missing:
                    self.state["parent_status"][cid] = {
                        "criterion_id": cid, "status": "SCHEMA_INVALID", "reason": str(error)}
                self.finish_call(record, "SCHEMA_INVALID", str(error))

    async def review(self, round_, folder):
        while pending := [cid for cid in round_["rows"] if cid not in round_["reviews"]]:
            rows = {cid: RubricBreakdown.model_validate(round_["rows"][cid]) for cid in pending}
            raw, record = await self.call(round_, "review", {
                "original_request": self.original["input"],
                "candidate": {"checkpoint": self.request.checkpoint,
                              "rubrics": [round_["rows"][cid] for cid in pending]},
            }, REVIEW_PROMPT, "review", folder)
            if record is None:
                break
            if raw is None:
                for cid in pending:
                    self.state["parent_status"][cid] = {
                        "criterion_id": cid, "status": "INFRA_FAILED", "phase": "review",
                        "reason": record.get("error", "No response"), "candidate_retained": True}
                self.persist()
                continue
            try:
                clean, issues, covered = _validate_review_rows(raw, self.request, rows)
                if not covered <= set(rows):
                    raise ValueError("review must cover only this independent call's candidate parents")
                reviewed = {r["criterion_id"]: r for r in raw["rubrics"]}
                for cid in pending:
                    if cid not in covered:
                        self.state["parent_status"][cid] = {
                            "criterion_id": cid, "status": "REVIEW_INCOMPLETE",
                            "reason": "Independent review omitted this candidate", "candidate_retained": True}
                        continue
                    round_["reviews"][cid] = reviewed[cid]
                    round_["review_origins"][cid] = self.origin(record)
                    if cid in clean:
                        self.state["published"][cid] = {
                            "row": round_["rows"][cid], "review": reviewed[cid],
                            "generation": round_["generation_origins"][cid],
                            "independent_review": round_["review_origins"][cid],
                        }
                        self.state["parent_status"][cid] = {"criterion_id": cid, "status": "PUBLISHED"}
                    else:
                        self.state["parent_status"][cid] = {
                            "criterion_id": cid, "status": "SEMANTIC_REJECTED",
                            "reason": "; ".join(issue.explanation for issue in issues[cid])}
                self.finish_call(record, "VALIDATED")
                self.publish()
            except (ValueError, TypeError) as error:
                for cid in pending:
                    self.state["parent_status"][cid] = {
                        "criterion_id": cid, "status": "REVIEW_INCOMPLETE",
                        "reason": str(error), "candidate_retained": True}
                self.finish_call(record, "REVIEW_INCOMPLETE", str(error))

    def publish(self):
        new = self.state["published"]
        source = {"path": str(self.source), "sha256": self.identity["source_sha256"],
                  "harness": self.original["harness"],
                  "prompt_sha256": self.original["prompt_sha256"],
                  "review_prompt_sha256": self.original["review_prompt_sha256"]}
        provenance = []
        for cid, row in self.original_rows.items():
            provenance.append({"criterion_id": cid, "origin": "imported_original_publication",
                "source": source, "row_sha256": canonical_hash(row),
                "review_sha256": canonical_hash(self.original_reviews[cid])})
        for cid, item in new.items():
            provenance.append({"criterion_id": cid, "origin": "independent_recovery",
                "row_sha256": canonical_hash(item["row"]), "review_sha256": canonical_hash(item["review"]),
                "generation": item["generation"], "independent_review": item["independent_review"]})
        order = [r.id for r in self.request.rubrics]
        new_order = [cid for cid in order if cid in new]
        artifact = copy.deepcopy(self.original)
        artifact.pop("attempt", None)
        artifact.update(
            harness="mixed/import", review_mode="strict", assurance_mode="independent_review",
            publication="full" if len(self.original_rows) + len(new) == len(order) else "partial",
            prompt_sha256=hashlib.sha256(PROMPT.encode()).hexdigest(),
            review_prompt_sha256=hashlib.sha256(REVIEW_PROMPT.encode()).hexdigest(),
            revision_prompt_sha256=hashlib.sha256(REVISE_PROMPT.encode()).hexdigest(),
            parent_status=[self.state["parent_status"][cid] for cid in order],
            parent_provenance=provenance,
            recovery={"schema": "dataset-publication-recovery/v1",
                      "identity_sha256": canonical_hash(self.identity), "original_source": source,
                      "source_context": self.identity["source_provenance"],
                      "new_harness": self.identity["provider"]["harness"],
                      "notice": "New mixed-source recovery artifact; imported rows retain their original approvals."},
        )
        artifact["detailed_rubrics"]["rubrics"] = (
            copy.deepcopy(self.original["detailed_rubrics"]["rubrics"]) + [new[cid]["row"] for cid in new_order])
        artifact["semantic_review"]["rubrics"] = (
            copy.deepcopy(self.original["semantic_review"]["rubrics"]) + [new[cid]["review"] for cid in new_order])
        validate_rubric_specification(artifact)
        if artifact["input"] != self.original["input"]:
            raise ValueError("recovery changed the complete original request")
        for section in ("detailed_rubrics", "semantic_review"):
            old = self.original[section]["rubrics"]
            if artifact[section]["rubrics"][:len(old)] != old:
                raise ValueError("recovery changed an imported publication/review")
        # State is authoritative; this publication is a deterministic derived file.
        # Commit state first so either side of the file replacement is resumable.
        self.persist()
        save(self.output / "detailed_rubrics.json", artifact)
        return artifact

    async def run(self):
        for index, batch in enumerate(self.state["batches"], 1):
            for number in range(2):  # At most one semantic revision.
                if number == 1 and len(batch["rounds"]) == 1:
                    first = batch["rounds"][0]
                    rejected = [cid for cid in first["parent_ids"]
                                if first["reviews"].get(cid, {}).get("issues")]
                    if not rejected:
                        break
                    batch["rounds"].append(new_round(rejected))
                    self.persist()
                round_ = batch["rounds"][number]
                folder = self.output / f"batch-{index:02d}" / f"round-{number:02d}"
                await self.generate(round_, batch["rounds"][0] if number else None, folder)
                await self.review(round_, folder)
            self.publish()
        self.state["finished"] = True
        return self.publish()


async def recover_publication(source, output, *, harness="deepseek-api+step-5-preview",
                              timeout=180, batch_size=3, max_transport_attempts=3,
                              source_provenance=None, resume=False, prepare_only=False,
                              model_call=None):
    if not 1 <= batch_size <= 3 or not 1 <= max_transport_attempts <= 3 or timeout <= 0:
        raise ValueError("batch_size and max_transport_attempts must be 1..3; timeout positive")
    source, output = Path(source).resolve(), Path(output).resolve()
    if output == source.parent or source.is_relative_to(output) or output.is_relative_to(source.parent):
        raise ValueError("output must be outside the frozen source directory")
    original = validate_rubric_specification(read(source))
    if original.get("review_mode", "strict") != "strict" or original.get("assurance_mode", "independent_review") != "independent_review":
        raise ValueError("source must have genuine strict independent reviews")
    pending = [r["id"] for r in original["input"]["rubrics"]
               if r["id"] not in {row["criterion_id"] for row in original["detailed_rubrics"]["rubrics"]}]
    identity = {
        "schema": "dataset-publication-recovery/v1", "source": str(source), "source_sha256": sha(source),
        "original_request_sha256": canonical_hash(original["input"]),
        "source_provenance": source_provenance,
        "provider": provider_identity(harness), "timeout": timeout, "batch_size": batch_size,
        "max_transport_attempts": max_transport_attempts, "max_semantic_revisions": 1,
        "pending_parent_ids": pending, "code": code_identity(),
    }
    with output_lock(output):
        if resume:
            state = read(output / "state.json")
            if state["identity"] != identity:
                raise ValueError("resume identity/source/parameters/code changed")
            for name, digest in state["artifacts"].items():
                path = output / name
                if not path.is_file() or sha(path) != digest:
                    raise ValueError(f"saved output changed: {name}")
        else:
            if any(p.name != ".recovery.lock" for p in output.iterdir()):
                raise ValueError("output exists; use --resume with identical source and parameters")
            old_status = {r["criterion_id"]: r for r in original.get("parent_status", [])}
            state = {"identity": identity, "artifacts": {}, "published": {}, "finished": False,
                     "parent_status": {r["id"]: old_status.get(r["id"], {
                         "criterion_id": r["id"], "status": "PENDING" if r["id"] in pending else "PUBLISHED"})
                                       for r in original["input"]["rubrics"]},
                     "batches": [{"rounds": [new_round(pending[i:i + batch_size])]}
                                 for i in range(0, len(pending), batch_size)]}
        runner = Recovery(source, output, original, identity, state, model_call or invoke_json)
        if not resume:
            (output / "original-specification.json").write_bytes(source.read_bytes())
            runner.track(output / "original-specification.json")
            runner.write(output / "original-request.json", original["input"])
            runner.write(output / "identity.json", identity)
            runner.persist()
            runner.publish()
        if resume:
            runner.publish()
        if prepare_only or state["finished"]:
            return read(output / "detailed_rubrics.json")
        return await runner.run()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Exact selected frozen partial specification")
    parser.add_argument("--output", type=Path, required=True, help="Separate recovery output directory")
    parser.add_argument("--source-provenance", type=Path, help="Optional original generation-request/inventory metadata")
    parser.add_argument("--harness", default="deepseek-api+step-5-preview")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--batch-size", type=int, default=3)
    parser.add_argument("--max-transport-attempts", type=int, default=3)
    parser.add_argument("--prepare-only", action="store_true", help="Freeze inputs/identity without model calls")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    try:
        artifact = asyncio.run(recover_publication(args.source, args.output, harness=args.harness,
            timeout=args.timeout, batch_size=args.batch_size, max_transport_attempts=args.max_transport_attempts,
            source_provenance=({"path": str(args.source_provenance.resolve()), "sha256": sha(args.source_provenance),
                                "content": read(args.source_provenance)} if args.source_provenance else None),
            resume=args.resume, prepare_only=args.prepare_only))
    except Exception as error:
        print(f"Recovery stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"file": str(args.output.resolve() / "detailed_rubrics.json"),
                      "publication": artifact["publication"],
                      "published": len(artifact["detailed_rubrics"]["rubrics"]),
                      "pending": sum(r["status"] != "PUBLISHED" for r in artifact["parent_status"])},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
