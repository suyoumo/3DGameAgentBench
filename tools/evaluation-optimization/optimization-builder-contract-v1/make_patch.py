"""Generate and apply the single-hunk additive builder-contract patch (step 3).

Produces builder-contract.patch (unified diff, one hunk, insert-only) against the
frozen base file, then applies it to actor-bc-v1/app/services/scene_harness.py by
exact-unique-anchor insertion (the frozen actor's own insert_bytes semantics: the
anchor must occur exactly once). Re-running is refused once the patch exists.
"""
import difflib
import hashlib
import json
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-bc-v1"
RELATIVE = "app/services/scene_harness.py"
ANCHOR = b"field you just assigned; observe the ORIGINAL game responding to real browser input/time.\n"


def main():
    patch_path = WORK / "builder-contract.patch"
    if patch_path.exists():
        raise ValueError("patch already published; never regenerate a shipped diff")
    contract = (WORK / "builder_contract_v2.txt").read_bytes()
    if not contract.endswith(b"\n"):
        raise ValueError("contract text must end with a newline")
    if b"\r" in contract:
        raise ValueError("contract text must be LF-only ASCII")
    contract.decode("ascii")

    old = (BASE / RELATIVE).read_bytes()
    if old.count(ANCHOR) != 1:
        raise ValueError(f"insertion anchor must be unique in {RELATIVE}")
    new = old.replace(ANCHOR, ANCHOR + contract, 1)

    diff = difflib.unified_diff(
        old.decode("utf-8").splitlines(keepends=True),
        new.decode("utf-8").splitlines(keepends=True),
        fromfile=f"a/{RELATIVE}", tofile=f"b/{RELATIVE}", n=3,
    )
    patch_path.write_text("".join(diff), encoding="utf-8")

    # Apply to the derived actor by the same unique-anchor semantics.
    target = ACTOR / RELATIVE
    live = target.read_bytes()
    if live != old:
        raise ValueError("derived actor file drifted from the frozen base")
    if live.count(ANCHOR) != 1:
        raise ValueError("anchor not unique in the derived actor copy")
    target.write_bytes(live.replace(ANCHOR, ANCHOR + contract, 1))
    target.chmod(0o444)

    hunks = sum(1 for line in patch_path.read_text().splitlines()
                if line.startswith("@@"))
    record = {
        "changed_file": RELATIVE,
        "base_sha256": hashlib.sha256(old).hexdigest(),
        "derived_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "patch_sha256": hashlib.sha256(patch_path.read_bytes()).hexdigest(),
        "contract_text_sha256": hashlib.sha256(contract).hexdigest(),
        "hunks": hunks,
        "inserted_lines": len(contract.decode().splitlines()),
        "removed_lines": 0,
        "anchor_unique": True,
        "applied_to": str(target),
        "file_now_readonly": True,
    }
    (WORK / "patch-application.json").open("x").write(
        json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
