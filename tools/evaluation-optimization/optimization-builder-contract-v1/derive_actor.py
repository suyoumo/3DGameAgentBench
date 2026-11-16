"""Copy only the frozen v61 code allowlist; no execution, no network, no secrets.

Derived actor-bc-v1 differs from actor-evidence-v61 in exactly one production
file: app/services/scene_harness.py (P3-1 builder contract v2 appended to the
BUILD_PROMPT constant; both frozen driver composition points
run_artifact_validation.py:951 and scene_harness.evaluate_scenes inherit it;
judgment prompts, schemas, gates and validators unchanged).

Fingerprint discipline (v91 / optimization-prompt-evidence-v1 precedent):
* every evaluator file pinned by frozen-actor-v61.json must match its sha
  before anything is copied (pinned-source drift is fatal);
* the copy allowlist is the independently reviewed v81 code-only allowlist
  (app/, scripts/, tests/, runtime_module/, authoring_module vendor three.js
  builds, AGENTS.md) -- never data/, .env*, .credentials*, outputs or caches;
* the allowlist inventory (all copied files with their base shas) is recorded
  in base-copy.json and becomes the new actor identity in finalize_identity.py;
* only app/services/scene_harness.py stays writable for the prompt edit.
"""
import hashlib
import json
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-bc-v1"
IDENTITY = BASE / "frozen-actor-v61.json"
RELATIVE = "app/services/scene_harness.py"

# The independently reviewed v81 code-only allowlist.
ALLOWED_ROOTS = ("app", "scripts", "tests")
ALLOWED_PREFIXES = ("runtime_module/", "authoring_module/arena_authoring/vendor/three/build/")
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".venv", "data", "results",
                 "sandbox", "docs", "games", "benchmarks", "annotator",
                 "probe_longhorizon", ".planning", ".agents", ".github", ".benchmarks"}


def safe(relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or any(
        part == "data" or part.startswith((".env", ".credentials"))
        for part in path.parts
    ):
        raise ValueError("Forbidden path")
    if path.parts[0] not in ALLOWED_ROOTS and relative != "AGENTS.md" and not relative.startswith(
            ALLOWED_PREFIXES):
        raise ValueError(f"Not on code-only allowlist: {relative}")
    return path


def inventory():
    """Every allowlisted file of the frozen base actor, pinned by its sha."""
    rows = {}
    for path in sorted(BASE.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(BASE).as_posix()
        head = relative.split("/", 1)[0]
        if head in EXCLUDED_DIRS or relative.split("/")[0].startswith("."):
            continue
        if head not in ALLOWED_ROOTS and relative != "AGENTS.md" and not relative.startswith(
                ALLOWED_PREFIXES):
            continue
        rows[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    if not rows.get(RELATIVE):
        raise ValueError("Planned builder-contract file is not on the allowlist")
    return rows


def main():
    if ACTOR.exists():
        raise ValueError("Never overwrite an existing isolated actor")
    raw = IDENTITY.read_bytes()
    identity = json.loads(raw)
    frozen = identity["evaluator_files_sha256"]
    for relative, expected in sorted(frozen.items()):
        actual = hashlib.sha256((BASE / relative).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Pinned source drift: {relative}")
    copied = {}
    for relative, digest in sorted(inventory().items()):
        safe(relative)
        source = BASE / relative
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Base actor changed during copy: {relative}")
        if relative in frozen and digest != frozen[relative]:
            raise ValueError(f"Allowlist file left the frozen pin: {relative}")
        target = ACTOR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
        if relative != RELATIVE:
            target.chmod(0o444)
        copied[relative] = digest
    with (WORK / "base-copy.json").open("x") as stream:
        json.dump({
            "base_identity": str(IDENTITY),
            "base_identity_sha256": hashlib.sha256(raw).hexdigest(),
            "base_evaluator_fingerprint": identity["evaluator_fingerprint_sha256"],
            "actor": str(ACTOR), "copied_files_sha256": copied,
            "frozen_evaluator_pins_verified": len(frozen),
            "planned_changed_file": RELATIVE,
            "no_api_capture_or_launch": True,
            "excluded": ["data/", ".env*", ".credentials*", "credentials", "old outputs",
                         "games/", "benchmarks/", "annotator/", "probe_longhorizon/",
                         "docs/", "sandbox/", ".venv/", "caches"],
        }, stream, indent=2)
        stream.write("\n")
    print(f"Copied {len(copied)} pinned code/test/vendor files to {ACTOR}")
    print(f"Verified {len(frozen)} frozen-actor-v61.json evaluator pins")
    print(f"Writable for the builder-contract edit: {RELATIVE}")


if __name__ == "__main__":
    main()
