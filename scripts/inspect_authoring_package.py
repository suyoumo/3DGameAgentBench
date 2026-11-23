"""Explain manifest differences in an authoring export without running a judge."""
import argparse
import hashlib
import json
from pathlib import Path

from arena_authoring.services import authoring_packages as packages


def inspect(root: Path) -> dict:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected an authoring export directory, not a link")
    for name in (packages.MANIFEST_NAME, packages.MARKER_NAME):
        if (root / name).is_symlink() or not (root / name).is_file():
            raise ValueError(f"Missing or linked {name}")
    manifest = json.loads((root / packages.MANIFEST_NAME).read_bytes())
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise ValueError("Malformed export manifest")
    expected = {}
    for row in manifest["files"]:
        name = row.get("path") if isinstance(row, dict) else None
        if not isinstance(name, str) or not packages._safe_relative(name) or name in expected:
            raise ValueError("Invalid or duplicate manifest path")
        expected[name] = row
    observed, unsafe = {}, []
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            unsafe.append(name)
        elif path.is_file() and name not in (packages.MARKER_NAME, packages.MANIFEST_NAME):
            with path.open("rb") as stream:
                observed[name] = {"path": name, "size": path.stat().st_size,
                                  "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    marker = json.loads((root / packages.MARKER_NAME).read_bytes())
    version = marker.get("version") if isinstance(marker, dict) else None
    header = {"format": packages.FORMAT_NAME, "version": version,
              "package_id": manifest.get("package_id")}
    header_matches = bool(header["package_id"] and type(version) is int
                          and version in packages.SUPPORTED_VERSIONS and header == marker
                          and all(manifest.get(k) == v for k, v in header.items()))
    missing = sorted(expected.keys() - observed.keys())
    extra = sorted(observed.keys() - expected.keys())
    changed = sorted(k for k in expected.keys() & observed.keys() if expected[k] != observed[k])
    return {"diagnostic_only": True, "usable_for_ranking": False, "header_matches": header_matches,
            "manifest_matches": header_matches and not (missing or extra or changed or unsafe),
            "missing": missing, "unlisted": extra, "changed": changed, "unsafe": sorted(unsafe)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export_root", type=Path)
    try:
        result = inspect(parser.parse_args().export_root)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Invalid export: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["manifest_matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
