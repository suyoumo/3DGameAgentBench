"""Level-1 code-only evidence package constructor (P3-5 design item 2).

A code package carries source-code references (verbatim quotes pinned by
file sha256, byte-exact substring verified at construction time -- the
P0-B C1 precedent) plus the frozen atom contract text and read-only
analysis instructions. It contains no browser, no screenshots, no
runtime capture, and stays KB-scale by a hard quote budget.

Package identity: ``package_sha256`` over canonical JSON. Iron rule 1
(dual judgment inside the same evidence package) is enforced downstream
by requiring both votes to cite one identical package_sha256.

Precedents for the package shape:
* output-minimax-t115-h01-sourceproof-v51/T115/H01/plan.json (source_evidence
  strings: ``path (sha256 <hex>), <anchor>: "<quote>"``; forbidden list;
  tests text) -- the accepted dual-FAIL sourceproof layout.
* output-minimax-t099-h12-sourceproof-v65/ -- same layout, second precedent.
* output-step-t011-h05-sourceproof-v79/ -- the rejected behavior-atom
  code-package attempt (the gate precedent, handled in gate.py).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Mapping, Sequence

# KB-scale budget: total quoted bytes across all source references.
DEFAULT_QUOTE_BUDGET_BYTES = 24_576  # 24 KiB of raw quote text

PACKAGE_SCHEMA_VERSION = 1
PACKAGE_LEVEL = 1
PACKAGE_MODALITY = "code-only"

FORBIDDEN_BASE = [
    "No browser, headless or otherwise: this package is judged from source text only.",
    "No screenshots, no canvas reads, no DOM inspection, no runtime execution of the game.",
    "Do not install hooks, adapters, wrappers, or instrumentation; read the original source as pinned.",
    "Every source claim must cite one of this package's sha-pinned verbatim quotes.",
    "The narrow FAIL route is failure_basis=source_proven_missing with the frozen "
    "missing_feature_evidence shape; otherwise report UNKNOWN (historical capture "
    "errors are not evidence of game FAIL).",
]


class CodePackageError(ValueError):
    """Raised when a code package cannot be built or verified."""


def canonical_json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unescape_legacy_quote(quote: str) -> str:
    """Unescape the JSON-style escapes used inside legacy plan quotes.

    Historical sourceproof plans (T115/T099) embed quotes with literal
    ``\\n``/``\\t``/``\\"``/``\\\\`` sequences; the pinned source files carry
    the real control characters. Verification requires the unescaped form.
    """
    out = []
    i = 0
    while i < len(quote):
        ch = quote[i]
        if ch == "\\" and i + 1 < len(quote):
            nxt = quote[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            elif nxt == '"':
                out.append('"')
            elif nxt == "\\":
                out.append("\\")
            else:  # unknown escape: keep both characters verbatim
                out.append(ch)
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_QUOTED_SEGMENT = re.compile(r'"((?:[^"\\]|\\.)*)"')
_LEGACY_HEAD = re.compile(
    r"^(?P<path>[^ (]+)(?: \(\s*sha256\s+(?P<sha_paren>[0-9a-f]{64})\)"
    r"| sha256 (?P<sha_plain>[0-9a-f]{64})), (?P<rest>.*)$",
    flags=re.DOTALL)


def parse_legacy_source_evidence(entry: str, *, unescape: bool = True) -> list[dict]:
    """Parse the historical sourceproof string formats into structured refs.

    Supported layouts (all verified against the frozen outputs, 2026-11-16):

    * T115/H01 v51: ``<path> (sha256 <hex>), <anchor>: "<quote>"``
    * T099/H12 v65: ``<path> sha256 <hex>, exact original source: "<quote>"``
    * T011/H05 v79: ``<path> sha256 <hex>, <anchor>: "<quote1>" and "<quote2>"``

    Each quoted segment becomes one ref (same path/sha/anchor). With
    ``unescape=True`` (default) JSON-style escapes inside quotes are
    converted to the real control characters so quotes byte-verify
    against the pinned source file.
    """
    if not isinstance(entry, str) or not entry.strip():
        raise CodePackageError("legacy source_evidence entry must be a non-empty string")
    match = _LEGACY_HEAD.match(entry)
    if not match:
        raise CodePackageError(f"legacy source_evidence format not recognized: {entry[:80]!r}")
    digest = match.group("sha_paren") or match.group("sha_plain")
    rest = match.group("rest")
    segments = _QUOTED_SEGMENT.findall(rest)
    if not segments:
        # Descriptive sha pin without a quoted excerpt (T011/H05 v79 entry 1
        # shape: an inspection instruction pinning the file). It contributes
        # no verifiable quote; callers treat it as inventory-only.
        return []
    anchor = rest[:rest.find('"' + segments[0])]
    anchor = anchor.rstrip(" :,").strip()
    refs = []
    for quote in segments:
        if unescape:
            quote = _unescape_legacy_quote(quote)
        refs.append({"kind": "source", "path": match.group("path"), "sha256": digest,
                     "anchor": anchor, "quote": quote})
    return refs


def _resolve_source_file(source_root: Path, path: str) -> Path:
    candidate = Path(path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise CodePackageError(f"forbidden source path: {path!r}")
    resolved = source_root / candidate
    if not resolved.is_file():
        raise CodePackageError(f"source file not found under {source_root}: {path!r}")
    return resolved


def _structured_ref(ref: Mapping, *, source_root: Path | None) -> dict:
    path = ref.get("path")
    quote = ref.get("quote")
    if not isinstance(path, str) or not path:
        raise CodePackageError("source reference requires a non-empty path")
    if not isinstance(quote, str) or not quote:
        raise CodePackageError(f"source reference for {path!r} requires a non-empty quote")
    digest = ref.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise CodePackageError(f"source reference for {path!r} requires a 64-hex sha256")
    out = {"kind": "source", "path": path, "sha256": digest, "quote": quote}
    if ref.get("line_start") is not None and ref.get("line_end") is not None:
        out["line_start"] = int(ref["line_start"])
        out["line_end"] = int(ref["line_end"])
    if isinstance(ref.get("anchor"), str) and ref["anchor"]:
        out["anchor"] = ref["anchor"]
    if source_root is not None:
        verify_quote(source_root, out)
    return out


def verify_quote(source_root: Path, ref: Mapping) -> None:
    """Byte-verify one quote against its sha-pinned source file (P0-B C1)."""
    path = ref.get("path")
    digest = ref.get("sha256")
    quote = ref.get("quote")
    source = _resolve_source_file(Path(source_root), path)
    data = source.read_bytes()
    if sha256_bytes(data) != digest:
        raise CodePackageError(
            f"source file {path!r} does not match its pinned sha256 {digest}")
    text = data.decode("utf-8", errors="strict")
    if quote not in text:
        raise CodePackageError(
            f"quote is not a substring of the pinned source file {path!r} "
            f"(quote head: {quote[:60]!r})")


def _contract_view(spec_atom: Mapping) -> dict:
    contract = spec_atom.get("contract") or {}
    keep = {}
    for key in ("target", "conditions", "input_or_trigger", "expected",
                "observation", "evidence", "evidence_any_of", "tolerance"):
        if key in contract:
            keep[key] = contract[key]
    if not keep:
        raise CodePackageError("spec atom contract is empty; nothing to judge")
    return keep


def build_code_package(
    *,
    task: str,
    criterion_id: str,
    atom_id: str,
    case_id: str | None,
    spec_atom: Mapping,
    source_root: str | Path,
    source_refs: Sequence[Mapping | str],
    tests: str,
    source_inventory: Sequence[str] | None = None,
    forbidden: Sequence[str] | None = None,
    quote_budget_bytes: int = DEFAULT_QUOTE_BUDGET_BYTES,
) -> dict:
    """Build one level-1 code-only evidence package for an atom-case.

    ``source_refs`` are structured refs (``path``/``sha256``/``quote``) or
    legacy sourceproof strings (parsed by :func:`parse_legacy_source_evidence`).
    Every quote is byte-verified against its sha-pinned file under
    ``source_root`` at construction time; total quote bytes must stay
    within ``quote_budget_bytes`` (KB-scale, loud failure on overflow).
    """
    root = Path(source_root)
    if not root.is_dir():
        raise CodePackageError(f"source root not found: {root}")

    refs = []
    for ref in source_refs:
        if isinstance(ref, str):
            refs.extend(_structured_ref(parsed, source_root=root)
                        for parsed in parse_legacy_source_evidence(ref))
        else:
            refs.append(_structured_ref(dict(ref), source_root=root))
    if not refs:
        raise CodePackageError("a code package needs at least one pinned source quote")

    total_quote_bytes = sum(len(ref["quote"].encode("utf-8")) for ref in refs)
    if total_quote_bytes > quote_budget_bytes:
        raise CodePackageError(
            f"quote budget exceeded: {total_quote_bytes} bytes > {quote_budget_bytes} "
            f"across {len(refs)} quotes; select narrower evidence slices")

    inventory = []
    for rel in sorted(set(ref["path"] for ref in refs)
                      | set(source_inventory or [])):
        source = _resolve_source_file(root, rel)
        inventory.append({"path": rel, "sha256": sha256_bytes(source.read_bytes()),
                          "bytes": source.stat().st_size})

    case_key = case_id or "case-1"
    package_id = f"{task}.{criterion_id}.{atom_id}.{case_key}.codepkg-l1"
    package = {
        "schema_version": PACKAGE_SCHEMA_VERSION,
        "package_id": package_id,
        "level": PACKAGE_LEVEL,
        "modality": PACKAGE_MODALITY,
        "task": task,
        "criterion_id": criterion_id,
        "atom_id": atom_id,
        "case_id": case_key,
        "contract": _contract_view(spec_atom),
        "source_inventory": inventory,
        "source_evidence": refs,
        "tests": tests,
        "forbidden": list(forbidden) if forbidden is not None else list(FORBIDDEN_BASE),
        "quote_bytes": total_quote_bytes,
        "quote_budget_bytes": quote_budget_bytes,
    }
    package["package_sha256"] = sha256_bytes(canonical_json(package))
    return package


def verify_code_package(package: Mapping, source_root: str | Path) -> list[str]:
    """Re-verify a built package against the source tree.

    Returns a list of issues (empty == package verifies). Checks: schema
    fields, sha256 pins, quote substrings, quote budget, and package
    identity recomputation.
    """
    issues = []
    required = ("package_id", "package_sha256", "level", "modality",
                "contract", "source_inventory", "source_evidence", "tests")
    for field in required:
        if field not in package:
            issues.append(f"missing field: {field}")
    if issues:
        return issues
    if package.get("level") != PACKAGE_LEVEL or package.get("modality") != PACKAGE_MODALITY:
        issues.append(f"not a level-1 code package: level={package.get('level')!r} "
                      f"modality={package.get('modality')!r}")
    root = Path(source_root)
    for entry in package.get("source_inventory", []):
        try:
            source = _resolve_source_file(root, entry.get("path", ""))
            if sha256_bytes(source.read_bytes()) != entry.get("sha256"):
                issues.append(f"inventory sha mismatch: {entry.get('path')}")
        except CodePackageError as error:
            issues.append(f"inventory: {error}")
    for ref in package.get("source_evidence", []):
        try:
            verify_quote(root, ref)
        except CodePackageError as error:
            issues.append(f"quote: {error}")
    total = sum(len(str(ref.get("quote", "")).encode("utf-8"))
                for ref in package.get("source_evidence", []))
    budget = package.get("quote_budget_bytes", DEFAULT_QUOTE_BUDGET_BYTES)
    if total > budget:
        issues.append(f"quote budget exceeded: {total} > {budget}")
    body = {k: v for k, v in package.items() if k != "package_sha256"}
    recomputed = sha256_bytes(canonical_json(body))
    if recomputed != package.get("package_sha256"):
        issues.append("package_sha256 does not match canonical recomputation")
    return issues


def package_is_code_only(package: Mapping) -> bool:
    """Structural check: level 1 and modality code-only."""
    return (package.get("level") == PACKAGE_LEVEL
            and package.get("modality") == PACKAGE_MODALITY)
