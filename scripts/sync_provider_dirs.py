"""Copy missing sibling files into provider-specific prepared dirs.

    python scripts/sync_provider_dirs.py <spec-root> [--apply]

A shard keeps one `prepared/` plus a `prepared_<provider>/` per provider. Older driver versions
created the provider dir with only `trajectory.json`, so the trajectory references a candidate that
is not there and the run dies in one second with FileNotFoundError. This copies every missing
sibling from `prepared/`, the way the current driver does before dispatch.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    fixed = missing = 0
    for prepared in sorted(args.spec_root.glob("*/*/parent_shards/**/prepared")):
        if not prepared.is_dir():
            continue
        sources = {p.name: p for p in prepared.iterdir() if p.is_file()}
        for sibling in sorted(prepared.parent.glob("prepared_*")):
            if not sibling.is_dir() or sibling == prepared:
                continue
            try:
                round_row = json.loads((sibling / "trajectory.json").read_text())["rounds"][-1]
            except (OSError, ValueError, KeyError):
                continue
            wanted = round_row.get("rubric_candidate_file")
            if wanted and not (sibling / wanted).is_file():
                source = sources.get(wanted)
                if source is None:
                    missing += 1
                    continue
                print(json.dumps({"copied": str(sibling / wanted), "from": str(source)},
                                 ensure_ascii=False))
                if args.apply:
                    (sibling / wanted).write_bytes(source.read_bytes())
                fixed += 1
    print(json.dumps({"copied": fixed, "unrecoverable": missing, "applied": bool(args.apply)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
