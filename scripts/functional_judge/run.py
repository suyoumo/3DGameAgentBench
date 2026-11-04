"""Read-only functional judge: pinned evidence, local checks, cached review, reports."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
import json
import math
import os
import pathlib
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from app.services.folder_eval import web_files
from app.services.evidence_contract import (
    CONTRACT_VERSION, FUNCTIONAL_PROTOCOL_VERSION, METHOD_MODES, validate_evidence_contract,
)


def digest(path):
    h = hashlib.sha256()
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def stable_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def write(path, value):
    path = pathlib.Path(path)
    tmp = path.with_suffix(path.suffix + ".writing")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def resolve_adapter(config, base, refs):
    value = config.get("adapter")
    if value == "u008-opus-cp6":
        definition = {"id": value, "checker": HERE/"adapters/u008_checks.mjs",
                      "capture": HERE/"adapters/u008_capture.py"}
    elif value == "t155-state-evidence":
        definition = {"id": value, "checker": HERE/"adapters/t155_checks.py"}
    elif isinstance(value, dict):
        path = (base/value["path"]).resolve()
        if digest(path) != value["sha256"]:
            raise ValueError("Adapter descriptor SHA mismatch")
        raw = read(path)
        if raw.get("schema") != "functional-judge-adapter/v1":
            raise ValueError("Unsupported adapter descriptor schema")
        definition = {"id": raw["id"]}
        refs["adapter"] = {"path":str(path),"sha256":value["sha256"]}
        for name in ("checker", "capture"):
            if name not in raw:
                continue
            ref = raw[name]
            script = (path.parent/ref["path"]).resolve()
            if digest(script) != ref["sha256"]:
                raise ValueError("Adapter script SHA mismatch: "+name)
            definition[name] = script
    else:
        raise ValueError("Specify a supported adapter ID or pinned adapter descriptor")
    if "checker" not in definition:
        raise ValueError("Adapter requires a checker")
    for name in ("checker", "capture"):
        if name in definition:
            path = pathlib.Path(definition[name])
            if path.suffix not in {".py", ".mjs", ".js"}:
                raise ValueError("Adapter script must be Python or JavaScript")
            refs["adapter_"+name] = {"path":str(path),"sha256":digest(path)}
    return definition


def adapter_command(script, *arguments):
    if script.suffix == ".py":
        return [sys.executable, str(script), *map(str, arguments)]
    return ["node", "--experimental-default-type=module", str(script), *map(str, arguments)]


def load_inputs(config_path):
    config_path = pathlib.Path(config_path).resolve()
    config, base = read(config_path), config_path.parent
    if config.get("schema") != "functional-judge/v1":
        raise ValueError("config schema must be functional-judge/v1")
    source = (base / config["source"]).resolve()
    work = (base / config["work"]).resolve()
    if work == source or work.is_relative_to(source) or source.is_relative_to(work):
        raise ValueError("work must be separate from original Source")
    entry = (source / config["entry"]).resolve()
    if not entry.is_relative_to(source) or not entry.is_file():
        raise ValueError("entry is not a file inside original Source")
    refs, material = {}, {}
    for name, ref in config["inputs"].items():
        path = (base / ref["path"]).resolve()
        if digest(path) != ref["sha256"]:
            raise ValueError("Input SHA mismatch: " + name)
        refs[name] = {"path": str(path), "sha256": ref["sha256"]}
        value = read(path)
        pointer = ref.get("json_pointer", "")
        if pointer and not pointer.startswith("/"):
            raise ValueError("Input JSON pointer must begin with /")
        for part in pointer[1:].split("/") if pointer else []:
            part = part.replace("~1", "/").replace("~0", "~")
            value = value[int(part)] if isinstance(value, list) else value[part]
        if pointer:
            refs[name]["json_pointer"] = pointer
        material[name] = value
    # Verify referenced media as well as the review JSON that names it.
    def check_nested(value, directory):
        if isinstance(value, list):
            for item in value:
                check_nested(item, directory)
        elif isinstance(value, dict):
            if "path" in value and "sha256" in value and isinstance(value["path"], str):
                candidate = pathlib.Path(value["path"])
                if not candidate.is_absolute():
                    candidate = directory / candidate
                    if not candidate.is_file():
                        candidate = source / value["path"]
                candidate = candidate.resolve()
                if not candidate.is_file() or digest(candidate) != value["sha256"]:
                    raise ValueError("Nested evidence changed: " + str(candidate))
            for item in value.values():
                check_nested(item, directory)
    for name, value in material.items():
        check_nested(value, pathlib.Path(refs[name]["path"]).parent)
    required = {"source_manifest", "spec", "policy", "review", "native_input"}
    if required - material.keys():
        raise ValueError("Missing pinned inputs: " + str(sorted(required - material.keys())))
    manifest = material["source_manifest"]
    for name, expected in manifest.items():
        path = (source / name).resolve()
        if not path.is_relative_to(source) or not path.is_file() or digest(path) != expected:
            raise ValueError("Original Source differs from manifest: " + name)
    actual = {p.relative_to(source).as_posix() for p in web_files(source)}
    if actual != set(manifest):
        raise ValueError("Original Source file universe changed")
    adapter = resolve_adapter(config, base, refs)
    checker = adapter["checker"]
    if any(pathlib.Path(adapter[n]).is_relative_to(source)
           for n in ("checker","capture") if n in adapter):
        raise ValueError("Evaluator adapter must be outside candidate Source")
    review = material["review"]
    source_id = stable_hash(manifest)
    if (review["source_identity"] != source_id
            or review["spec_sha256"] != refs["spec"]["sha256"]
            or review["policy_sha256"] != refs["policy"]["sha256"]):
        raise ValueError("Review is for another Source/spec/policy")
    if review.get("entry", config["entry"]) != config["entry"]:
        raise ValueError("Review entry does not match evaluated entry")
    parents = material["spec"]["input"]["rubrics"]
    ids = [p["id"] for p in parents]
    if len(ids) != len(set(ids)) or set(review["parents"]) - set(ids):
        raise ValueError("Duplicate or foreign parent IDs")
    for parent in parents:
        weight = parent.get("weight", 1)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("Parent weights must be finite and positive")
    fingerprint = stable_hash({"refs": refs, "source": source_id, "adapter": adapter["id"],
                               "entry":config["entry"],"task":config.get("task"),
                               "checkpoint":config.get("checkpoint"),
                               "runner_sha": digest(__file__), "checker_sha": digest(checker),
                               "limits": config.get("limits", {})})
    return config, source, work, refs, material, checker, fingerprint


def report(work, result):
    summary = result["summary"]
    rows = []
    for row in result["parents"]:
        rows.append("<tr><td>" + html.escape(row["id"]) + "</td><td>"
                    + row["status"] + "</td><td>" + html.escape(row["reason"]) + "</td></tr>")
    page = ('<!doctype html><html lang="zh"><meta charset="utf-8"><title>Functional judge</title>'
            '<style>body{max-width:1100px;margin:32px auto;padding:0 20px;font:16px/1.7 system-ui}'
            'td,th{border:1px solid #ddd;padding:10px;text-align:left}table{border-collapse:collapse}</style>'
            '<h1>代码／状态优先功能判断</h1><p>' + html.escape(str(summary)) +
            '</p><p>原评分点保留；UNKNOWN 不按失败或零分。旧严格评分不改，当前不是正式排名。</p>'
            '<table><tr><th>父项</th><th>结果</th><th>依据或缺口</th></tr>'
            + "".join(rows) + "</table></html>")
    (work / "report.html").write_text(page, encoding="utf-8")


def packets(material, result, fingerprint, max_chars):
    """Only unresolved atoms; undefined requirements must not trigger LLM retries."""
    details = {p["criterion_id"]: p for p in material["spec"]["detailed_rubrics"]["rubrics"]}
    output = []
    for row in result["parents"]:
        if row["status"] != "UNKNOWN":
            continue
        parent = details.get(row["id"])
        if parent is None:
            output.append({"parent_id":row["id"],"fingerprint":fingerprint,
                           "send_to_model":False,"reason":"Detailed specification not published"})
            continue
        if row.get("resolution_kind") == "specification":
            output.append({"parent_id": row["id"], "fingerprint": fingerprint,
                           "send_to_model": False, "reason": row["reason"],
                           "unresolved": parent.get("unresolved", [])})
            continue
        for atom in parent["atoms"]:
            packet = {"parent_id": row["id"], "fingerprint": fingerprint,
                      "atom_id": atom["id"], "contract": atom["contract"],
                      "reason": row["reason"], "source_refs": row.get("evidence_refs", [])}
            if len(json.dumps(packet, ensure_ascii=False)) > max_chars:
                raise ValueError("Atom packet too large; declare a smaller evidence window")
            output.append(packet)
    return output


def execute(config_path, command):
    started = time.monotonic()
    config, source, work, refs, material, checker, fingerprint = load_inputs(config_path)
    if command == "preflight":
        return {"status": "ready", "fingerprint": fingerprint, "parents": len(material["spec"]["input"]["rubrics"]),
                "browser_calls": 0, "model_calls": 0, "work": str(work)}
    if command == "capture":
        capture_dir = work / "native"
        definition = resolve_adapter(config, pathlib.Path(config_path).resolve().parent, {})
        if "capture" not in definition:
            raise ValueError("This adapter has no native collector; provide a task capture plan")
        adapter = definition["capture"]
        capture_id = stable_hash({"source": material["source_manifest"],
                                 "adapter_sha": digest(adapter),
                                 "entry":config["entry"],"inputs":refs})
        receipt = capture_dir / "receipt.json"
        if receipt.exists():
            old = read(receipt)
            if old["fingerprint"] != capture_id:
                raise ValueError("Native capture inputs changed; use a new work directory")
            if old.get("status") == "completed":
                if digest(capture_dir/"native-state.json") != old["sha256"]:
                    raise ValueError("Native capture checkpoint corrupted")
                return {"status":"cached_capture","browser_calls_this_run":0,"model_tokens":0}
            raise ValueError("Native capture already failed or is active; no silent repeat")
        capture_dir.mkdir(parents=True, exist_ok=True)
        write(receipt, {"fingerprint":capture_id,"status":"running","browser_calls":1,
                        "model_calls":0,"model_tokens":0})
        env = {**os.environ, "GAME_JUDGE_WORK":str(capture_dir),
               "GAME_JUDGE_SOURCE":str(source), "GAME_JUDGE_ENTRY":config["entry"]}
        for name in ("capture_plan", "capture_review", "spec"):
            if name in refs:
                env["GAME_JUDGE_"+name.upper()] = refs[name]["path"]
        try:
            proc = subprocess.run(adapter_command(adapter),env=env,cwd=source,
                                  capture_output=True,text=True,timeout=300)
            value = read(capture_dir/"native-state.json")
            if proc.returncode or value.get("status") != "completed" or value.get("page_errors"):
                (capture_dir/"error.txt").write_text(proc.stderr,encoding="utf-8")
                raise ValueError("Native acquisition failed; not an automatic game FAIL")
            load_inputs(config_path)
            browser_calls = value.get("browser_calls", 1)
            write(receipt, {"fingerprint":capture_id,"status":"completed","browser_calls":browser_calls,
                            "model_calls":0,"model_tokens":0,
                            "sha256":digest(capture_dir/"native-state.json")})
            return {"status":"captured","events":len(value["events"]),"browser_calls":browser_calls,
                    "model_calls":0,"model_tokens":0,"work":str(capture_dir),
                    "next":"Review new native evidence; historical verdicts were not applied to it"}
        except BaseException:
            write(receipt, {"fingerprint":capture_id,"status":"failed","browser_calls":1,
                            "model_calls":0,"model_tokens":0})
            raise
    work.mkdir(parents=True, exist_ok=True)
    marker = work / "manifest.json"
    if marker.exists():
        previous = read(marker)
        if previous["fingerprint"] != fingerprint:
            raise ValueError("Inputs/policy/checker changed: use a new work directory")
        if previous.get("status") == "completed":
            for name, expected in previous["outputs"].items():
                if digest(work / name) != expected:
                    raise ValueError("Cached output corrupted: " + name)
            result = read(work / "results.json")
            return {"status": "cached", **result["summary"], "work": str(work),
                    "local_check_calls_this_run": 0, "model_calls_this_run": 0,
                    "browser_calls_this_run": 0, "elapsed_seconds": round(time.monotonic()-started, 3)}
    elif any(p.name != ".pipeline.lock" for p in work.iterdir()):
        raise ValueError("Work directory is not an owned run; use an empty directory")
    write(marker, {"fingerprint": fingerprint, "status": "running", "inputs": refs})
    checks_path = work / "checks.json"
    checkpoint = work / "checks.receipt.json"
    if checkpoint.exists():
        receipt = read(checkpoint)
        if receipt["fingerprint"] != fingerprint or receipt["sha256"] != digest(checks_path):
            raise ValueError("Check checkpoint corrupted or belongs to other inputs")
        checks = read(checks_path)
        local_calls = 0
    else:
        timeout = config.get("limits", {}).get("local_check_timeout_seconds", 30)
        proc = subprocess.run(adapter_command(checker, source, refs["native_input"]["path"]),
                              cwd=source, capture_output=True, text=True, timeout=timeout)
        if proc.returncode:
            (work / "checker-error.txt").write_text(proc.stderr, encoding="utf-8")
            raise ValueError("Local adapter failed; this is not a game FAIL")
        checks = json.loads(proc.stdout)
        write(checks_path, checks)
        write(checkpoint, {"fingerprint": fingerprint, "sha256": digest(checks_path)})
        local_calls = 1
    by_name = {c["name"]: c for c in checks["checks"]}
    if (len(by_name) != len(checks["checks"])
            or any(c["status"] not in {"PASS","FAIL","UNKNOWN"} for c in checks["checks"])):
        raise ValueError("Invalid checker output; do not score adapter errors")
    review = material["review"]
    reviewed_at = review.get("reviewed_at") or datetime.now(timezone.utc).isoformat()
    source_sha256 = stable_hash(material["source_manifest"])
    result = {"schema": "functional-judge-results/v1", "fingerprint": fingerprint,
              "evidence_contract_version": CONTRACT_VERSION,
              "protocol_version": FUNCTIONAL_PROTOCOL_VERSION,
              "judge_model": review.get("judge_model", "not_recorded"),
              "judge_harness": review.get("judge_harness", "functional_judge"),
              "reasoning_effort": review.get("reasoning_effort", "not_recorded"),
              "spec_sha256": refs["spec"]["sha256"], "source_sha256": source_sha256,
              "plan_sha256": refs.get("capture_plan", {}).get("sha256"),
              "runtime_sha256": refs["native_input"]["sha256"],
              "evaluator_code_sha256": fingerprint, "reviewed_at": reviewed_at,
              "execution_status": "completed", "admission_status": "diagnostic",
              "formal_ranking": False, "parents": [], "evidence_inputs": refs}
    mode_counts = {}
    for parent in material["spec"]["input"]["rubrics"]:
        row = {"id": parent["id"], "weight": parent.get("weight", 1)}
        reviewed = review["parents"].get(parent["id"])
        if not reviewed:
            row.update(status="UNKNOWN", reason="No reviewed evidence for this parent")
        else:
            allowed = {"status", "reason", "evidence_basis", "required_checks",
                       "resolution_kind", "evidence_refs", "covered_atoms",
                       "evidence_method", "evidence_protocol", "dimension", "reviewed_by"}
            if set(reviewed) - allowed:
                raise ValueError("Review cannot override parent weights/IDs")
            row.update(reviewed)
            if row["status"] not in {"PASS", "FAIL", "UNKNOWN", "CHECKS"}:
                raise ValueError("Invalid reviewed status")
            requirements = row.get("required_checks", {})
            if row["status"] == "CHECKS":
                if not requirements or any(expected != "PASS" for expected in requirements.values()):
                    raise ValueError("CHECKS requires nonempty required PASS predicates")
                detailed = next((p for p in material["spec"]["detailed_rubrics"]["rubrics"]
                                 if p["criterion_id"] == row["id"]), None)
                if detailed is None:
                    raise ValueError("Cannot auto-score a parent without its published atom specification")
                expected_atoms = {a["id"] for a in detailed["atoms"]}
                if set(row.get("covered_atoms", [])) != expected_atoms:
                    raise ValueError("CHECKS rule must cover every published atom of its parent")
                values = [by_name.get(name, {}).get("status", "UNKNOWN") for name in requirements]
                row["status"] = ("FAIL" if "FAIL" in values else
                                 "PASS" if all(v == "PASS" for v in values) else "UNKNOWN")
                row["resolution_kind"] = "local_checks"
                row["reason"] += " ["+", ".join(name+"="+by_name.get(name, {}).get("status", "missing")
                                               for name in requirements)+"]"
            else:
                for name, expected in requirements.items():
                    if name not in by_name or by_name[name]["status"] != expected:
                        row.update(status="UNKNOWN", reason="Local checks contradict the reviewed evidence: " + name)
                        break
        row["score"] = 1 if row["status"] == "PASS" else 0 if row["status"] == "FAIL" else None
        method = row.get("evidence_method", "offline_codejudge")
        mode = METHOD_MODES.get(method, "code")
        mode_counts[mode] = mode_counts.get(mode, 0) + 1
        detailed = next((p for p in material["spec"]["detailed_rubrics"]["rubrics"]
                         if p["criterion_id"] == row["id"]), None)
        required_evidence = {entry["kind"] for parent_detail in [detailed] if parent_detail
                             for atom in parent_detail["atoms"] for entry in atom["contract"]["evidence"]}
        contract = {
            "contract_version": CONTRACT_VERSION,
            "protocol_version": FUNCTIONAL_PROTOCOL_VERSION,
            "evaluation_mode": mode, "evidence_method": method,
            "evidence_protocol": row.get("evidence_protocol", FUNCTIONAL_PROTOCOL_VERSION),
            "judge_model": result["judge_model"], "judge_harness": result["judge_harness"],
            "reasoning_effort": result["reasoning_effort"],
            "spec_sha256": result["spec_sha256"], "source_sha256": source_sha256,
            "plan_sha256": result["plan_sha256"], "runtime_sha256": result["runtime_sha256"],
            "evidence_refs": row.get("evidence_refs", []),
            "observed_verdict": row["status"], "execution_status": "completed",
            "coverage": 1.0 if row["status"] in {"PASS", "FAIL"} else 0.0,
            "admission_status": "diagnostic",
            "unknown_reason": row["reason"] if row["status"] == "UNKNOWN" else None,
            "evaluator_code_sha256": fingerprint, "reviewed_at": reviewed_at,
            "dimension": row.get("dimension"), "required_evidence": sorted(required_evidence),
        }
        if row.get("reviewed_by"):
            contract["reviewed_by"] = row["reviewed_by"]
        validate_evidence_contract(contract, expected_protocol=FUNCTIONAL_PROTOCOL_VERSION)
        row["evidence_contract"] = contract
        result["parents"].append(row)
    result["evaluation_mode_counts"] = mode_counts
    total = sum(p["weight"] for p in result["parents"])
    passed = sum(p["weight"] for p in result["parents"] if p["status"] == "PASS")
    unknown = sum(p["weight"] for p in result["parents"] if p["status"] == "UNKNOWN")
    result["summary"] = {"parents_total": len(result["parents"]),
                         **{s.lower(): sum(p["status"] == s for p in result["parents"])
                            for s in ["PASS", "FAIL", "UNKNOWN"]},
                         "full_score_percent": None if unknown else round(passed/total*100, 4),
                         "score_lower_percent": round(passed/total*100, 4),
                         "score_upper_percent": round((passed+unknown)/total*100, 4),
                         "local_checks": len(by_name), "model_calls": 0, "model_tokens": 0,
                         "native_browser_calls": 0, "imported_evidence_not_new_execution": True}
    result["score_signature"] = stable_hash(result["parents"])
    # Source/input changes during processing invalidate the attempt before publication.
    if load_inputs(config_path)[-1] != fingerprint:
        raise ValueError("Source or inputs changed during check")
    write(work / "results.json", result)
    write(work / "review-packets.json", packets(material, result, fingerprint,
          config.get("limits", {}).get("max_atom_packet_chars", 12000)))
    report(work, result)
    outputs = {n: digest(work/n) for n in ["checks.json", "checks.receipt.json", "results.json",
                                          "review-packets.json", "report.html"]}
    write(marker, {"fingerprint": fingerprint, "status": "completed", "inputs": refs, "outputs": outputs})
    return {"status": "completed", **result["summary"], "local_check_calls_this_run": local_calls,
            "work": str(work), "elapsed_seconds": round(time.monotonic()-started, 3)}


def run(config_path, command):
    if command == "preflight":
        return execute(config_path, command)
    path = pathlib.Path(config_path).resolve()
    config = read(path)
    work, source = (path.parent/config["work"]).resolve(), (path.parent/config["source"]).resolve()
    if work == source or work.is_relative_to(source) or source.is_relative_to(work):
        raise ValueError("work must be separate from original Source")
    work.mkdir(parents=True, exist_ok=True)
    with (work/".pipeline.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This work directory is already being processed; no duplicate execution")
        return execute(config_path, command)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preflight", "run", "capture"])
    parser.add_argument("--config", required=True)
    parser.add_argument("--execute", action="store_true",
                        help="Required for a fresh native browser capture")
    args = parser.parse_args()
    try:
        if args.command == "capture" and not args.execute:
            print(json.dumps(run(args.config, "preflight"), ensure_ascii=False))
            sys.exit(0)
        print(json.dumps(run(args.config, args.command), ensure_ascii=False))
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        print(json.dumps({"status": "ERROR", "not_game_failure": True, "reason": str(error)},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
