"""Code package constructor unit tests (design item 2)."""
import hashlib
import json

import pytest

from cascade.code_package import (
    CodePackageError,
    build_code_package,
    canonical_json,
    package_is_code_only,
    parse_legacy_source_evidence,
    verify_code_package,
)

SPEC_ATOM = {
    "id": "T001.cp1.H01.a01",
    "contract": {
        "target": {"description": "focus cleanup"},
        "conditions": ["round 10"],
        "expected": "no stale charge",
        "evidence": [{"kind": "source", "requirement": "r1"},
                     {"kind": "state", "requirement": "r2"}],
    },
}


@pytest.fixture()
def source_tree(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    body = ("window.addEventListener('keydown', function (e) {\n"
            "  inputQueue.push({ type: 'down', code: c });\n"
            "});\n")
    (game / "index.html").write_text(body, encoding="utf-8")
    return game


def _quote(game):
    text = (game / "index.html").read_text(encoding="utf-8")
    return text.splitlines()[1].strip()


def _ref(game, quote):
    return {"path": "index.html",
            "sha256": hashlib.sha256((game / "index.html").read_bytes()).hexdigest(),
            "quote": quote}


def test_build_and_verify_roundtrip(source_tree):
    pkg = build_code_package(
        task="T001", criterion_id="H01", atom_id="T001.cp1.H01.a01", case_id="case-1",
        spec_atom=SPEC_ATOM, source_root=source_tree,
        source_refs=[_ref(source_tree, _quote(source_tree))],
        tests="Inspect the pinned keydown listener.")
    assert pkg["level"] == 1 and pkg["modality"] == "code-only"
    assert package_is_code_only(pkg)
    assert pkg["package_id"] == "T001.H01.T001.cp1.H01.a01.case-1.codepkg-l1"
    assert pkg["quote_bytes"] == len(_quote(source_tree).encode())
    assert verify_code_package(pkg, source_tree) == []
    # Identity is canonical-JSON stable.
    assert pkg["package_sha256"] == hashlib.sha256(canonical_json(
        {k: v for k, v in pkg.items() if k != "package_sha256"})).hexdigest()


def test_kb_scale_budget_is_loud(source_tree):
    # A real (substring-valid) quote that blows the 24 KiB budget: grow the
    # source file itself so the quote stays byte-verbatim.
    big_line = "function pad() { return 1; }\n"
    big_body = big_line * 900  # ~24.3 KB
    (source_tree / "index.html").write_text(big_body, encoding="utf-8")
    quote = big_body.rstrip("\n")
    assert len(quote.encode()) > 24_576
    with pytest.raises(CodePackageError, match="quote budget exceeded"):
        build_code_package(
            task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
            spec_atom=SPEC_ATOM, source_root=source_tree,
            source_refs=[_ref(source_tree, quote)], tests="t")


def test_quote_substring_verification(source_tree):
    bad = dict(_ref(source_tree, _quote(source_tree)))
    bad["quote"] = bad["quote"] + " // not in source"
    with pytest.raises(CodePackageError, match="not a substring"):
        build_code_package(
            task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
            spec_atom=SPEC_ATOM, source_root=source_tree, source_refs=[bad], tests="t")


def test_sha_pin_verification(source_tree):
    bad = dict(_ref(source_tree, _quote(source_tree)))
    bad["sha256"] = "0" * 64
    with pytest.raises(CodePackageError, match="does not match its pinned sha256"):
        build_code_package(
            task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
            spec_atom=SPEC_ATOM, source_root=source_tree, source_refs=[bad], tests="t")


def test_path_traversal_blocked(source_tree):
    ref = _ref(source_tree, _quote(source_tree))
    ref["path"] = "../escape.html"
    with pytest.raises(CodePackageError, match="forbidden source path"):
        build_code_package(
            task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
            spec_atom=SPEC_ATOM, source_root=source_tree, source_refs=[ref], tests="t")


def test_legacy_format_parses_t115_shape():
    entry = ('index.html (sha256 478905cedd1539e88a2c3cd448f4b39ba3e906a5702d21c160960c36f01cfae8), '
             'T115.cp10.H01.a01/case-1 original focus-loss listener: '
             '"window.addEventListener(\'blur\', function () { if (game.spaceHeld) inputQueue.push({ type: \'up\', code: \'Space\' }); });"')
    refs = parse_legacy_source_evidence(entry)
    assert len(refs) == 1
    ref = refs[0]
    assert ref["path"] == "index.html"
    assert ref["sha256"] == "478905cedd1539e88a2c3cd448f4b39ba3e906a5702d21c160960c36f01cfae8"
    assert ref["anchor"].startswith("T115.cp10.H01.a01/case-1")
    assert ref["quote"].startswith("window.addEventListener('blur'")


def test_legacy_format_parses_t099_plain_sha_shape():
    entry = ('index.html sha256 c2af6d83f7bd58fc3c5fddff3e8ea04f20374501fe5e2374c974f503ff112a1f, '
             'exact original source: "function knightStrike(kind) {\\n  const k = G.knight;\\n}"')
    refs = parse_legacy_source_evidence(entry)
    assert len(refs) == 1
    assert refs[0]["sha256"].startswith("c2af6d83")
    assert refs[0]["quote"] == "function knightStrike(kind) {\n  const k = G.knight;\n}"


def test_legacy_format_parses_t011_multi_quote_shape():
    entry = ('index.html sha256 dc1ef907e7d0fd576765eb2dbe817d18666a93018f3717ded00ed424cd4416a7, '
             'original lines388-390: "const torso = new THREE.Group(); torso.position.y = 0.07;" '
             'and "const chest = cyl(0.205, 0.152, 0.16);"')
    refs = parse_legacy_source_evidence(entry)
    assert len(refs) == 2
    assert refs[0]["quote"] != refs[1]["quote"]
    assert all(r["anchor"] == "original lines388-390" for r in refs)


def test_verify_detects_tampering(source_tree):
    pkg = build_code_package(
        task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
        spec_atom=SPEC_ATOM, source_root=source_tree,
        source_refs=[_ref(source_tree, _quote(source_tree))], tests="t")
    issues = verify_code_package(pkg, source_tree)
    assert issues == []
    # Tamper the package identity.
    broken = json.loads(json.dumps(pkg))
    broken["package_sha256"] = "f" * 64
    assert any("package_sha256" in i for i in verify_code_package(broken, source_tree))
    # Tamper the source tree.
    (source_tree / "index.html").write_text("changed", encoding="utf-8")
    issues = verify_code_package(pkg, source_tree)
    assert issues and any("sha" in i or "substring" in i for i in issues)


def test_contract_included_verbatim(source_tree):
    pkg = build_code_package(
        task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
        spec_atom=SPEC_ATOM, source_root=source_tree,
        source_refs=[_ref(source_tree, _quote(source_tree))], tests="t")
    assert pkg["contract"]["target"]["description"] == "focus cleanup"
    assert [e["kind"] for e in pkg["contract"]["evidence"]] == ["source", "state"]
    assert any("source_proven_missing" in rule for rule in pkg["forbidden"])
