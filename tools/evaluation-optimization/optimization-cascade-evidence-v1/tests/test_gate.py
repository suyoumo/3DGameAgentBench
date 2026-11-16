"""Gate rule tests (design item 3) -- the two iron rules and the
level-1 admission matrix."""
import pytest

from cascade.gate import (
    ESCALATE_L2, FINAL_FAIL_L1, FINAL_PASS_L1,
    INVALID_CROSS_PACKAGE_PAIR, INVALID_SCENE_ATTEMPT,
    admit_vote, cascade_decide,
)
from cascade.code_package import build_code_package

SPEC_STATIC = {"contract": {"evidence": [{"kind": "source", "requirement": "r"}],
                            "target": {"description": "t"}, "expected": "e"}}
SPEC_BEHAVIOR = {"contract": {"evidence": [{"kind": "source", "requirement": "r"},
                                           {"kind": "state", "requirement": "s"}],
                              "target": {"description": "t"}, "expected": "e"}}


def _vote(status, *, basis=None, vote_id="r1", package_id="P", sha="a" * 64, level=1):
    return {"vote_id": vote_id, "status": status, "failure_basis": basis,
            "package_id": package_id, "package_sha256": sha, "package_level": level}


def _pkg(tmp_path, spec_atom, static_source=True):
    (tmp_path / "index.html").write_text("function focusCleanup() { return true; }\n",
                                         encoding="utf-8")
    import hashlib
    digest = hashlib.sha256((tmp_path / "index.html").read_bytes()).hexdigest()
    return build_code_package(
        task="T001", criterion_id="H01", atom_id="a", case_id="case-1",
        spec_atom=spec_atom, source_root=tmp_path,
        source_refs=[{"path": "index.html", "sha256": digest,
                      "quote": "function focusCleanup() { return true; }"}],
        tests="t")


# ---------------- admission matrix ----------------

def test_behavior_code_pass_is_rejected(tmp_path):
    pkg = _pkg(tmp_path, SPEC_BEHAVIOR)
    a = admit_vote("behavior", _vote("PASS", package_id=pkg["package_id"],
                                     sha=pkg["package_sha256"]), package=pkg)
    assert not a.admitted
    assert a.reason_code == INVALID_SCENE_ATTEMPT
    assert a.escalate


@pytest.mark.parametrize("status,basis", [
    ("FAIL", "source_proven_missing"),
    ("UNKNOWN", None),
])
def test_behavior_code_fail_unknown_admitted(tmp_path, status, basis):
    pkg = _pkg(tmp_path, SPEC_BEHAVIOR)
    a = admit_vote("behavior", _vote(status, basis=basis,
                                     package_id=pkg["package_id"],
                                     sha=pkg["package_sha256"]), package=pkg)
    assert a.admitted and a.reason_code is None and not a.escalate


@pytest.mark.parametrize("status", ["PASS", "FAIL", "UNKNOWN"])
def test_static_code_all_admitted(tmp_path, status):
    pkg = _pkg(tmp_path, SPEC_STATIC)
    a = admit_vote("static", _vote(status, basis="source_proven_missing" if status == "FAIL" else None,
                                   package_id=pkg["package_id"],
                                   sha=pkg["package_sha256"]), package=pkg)
    assert a.admitted and not a.escalate


def test_uncertain_treated_as_behavior_for_pass(tmp_path):
    pkg = _pkg(tmp_path, SPEC_STATIC)  # package shape irrelevant to admission side
    a = admit_vote("uncertain", _vote("PASS", package_id=pkg["package_id"],
                                      sha=pkg["package_sha256"]), package=pkg)
    assert not a.admitted and a.reason_code == INVALID_SCENE_ATTEMPT


def test_level2_votes_always_admitted():
    for cls in ("static", "behavior", "uncertain"):
        for status in ("PASS", "FAIL", "UNKNOWN"):
            a = admit_vote(cls, _vote(status, level=2))
            assert a.admitted, (cls, status)


def test_vote_claiming_other_package_rejected(tmp_path):
    pkg = _pkg(tmp_path, SPEC_BEHAVIOR)
    a = admit_vote("behavior", _vote("FAIL", basis="source_proven_missing",
                                     package_id="OTHER", sha="b" * 64), package=pkg)
    assert not a.admitted and a.reason_code == INVALID_CROSS_PACKAGE_PAIR


# ---------------- cascade decisions ----------------

def test_dual_spm_fail_is_final_l1_behavior_atom(tmp_path):
    pkg = _pkg(tmp_path, SPEC_BEHAVIOR)
    votes = [_vote("FAIL", basis="source_proven_missing", vote_id="r1",
                   package_id=pkg["package_id"], sha=pkg["package_sha256"]),
             _vote("FAIL", basis="source_proven_missing", vote_id="r2",
                   package_id=pkg["package_id"], sha=pkg["package_sha256"])]
    d = cascade_decide("behavior", votes, package=pkg)
    assert d.outcome == FINAL_FAIL_L1
    assert d.evidence_package_level == 1 and not d.escalate


def test_dual_pass_static_is_final_l1(tmp_path):
    pkg = _pkg(tmp_path, SPEC_STATIC)
    votes = [_vote("PASS", vote_id="r1", package_id=pkg["package_id"], sha=pkg["package_sha256"]),
             _vote("PASS", vote_id="r2", package_id=pkg["package_id"], sha=pkg["package_sha256"])]
    d = cascade_decide("static", votes, package=pkg)
    assert d.outcome == FINAL_PASS_L1 and d.evidence_package_level == 1


def test_dual_pass_behavior_escalates(tmp_path):
    pkg = _pkg(tmp_path, SPEC_BEHAVIOR)
    votes = [_vote("PASS", vote_id="r1", package_id=pkg["package_id"], sha=pkg["package_sha256"]),
             _vote("PASS", vote_id="r2", package_id=pkg["package_id"], sha=pkg["package_sha256"])]
    d = cascade_decide("behavior", votes, package=pkg)
    assert d.outcome == ESCALATE_L2 and d.escalate
    assert all(not a.admitted for a in d.votes)
    assert d.votes[0].reason_code == INVALID_SCENE_ATTEMPT


def test_dual_unknown_escalates():
    d = cascade_decide("behavior", [_vote("UNKNOWN", vote_id="r1"),
                                    _vote("UNKNOWN", vote_id="r2")])
    assert d.outcome == ESCALATE_L2


@pytest.mark.parametrize("v1,v2", [
    ("PASS", "FAIL"), ("PASS", "UNKNOWN"), ("FAIL", "UNKNOWN"),
    ("UNKNOWN", "PASS"), ("FAIL", "PASS"), ("UNKNOWN", "FAIL"),
])
def test_mixed_outcomes_escalate(v1, v2):
    d = cascade_decide("behavior", [_vote(v1, vote_id="r1"), _vote(v2, vote_id="r2")])
    assert d.outcome == ESCALATE_L2


def test_dual_plain_fail_without_spm_escalates():
    d = cascade_decide("behavior", [_vote("FAIL", vote_id="r1"),
                                    _vote("FAIL", vote_id="r2")])
    assert d.outcome == ESCALATE_L2
    assert "source_proven_missing" in d.reason


def test_one_spm_one_plain_fail_escalates():
    d = cascade_decide("behavior", [_vote("FAIL", basis="source_proven_missing", vote_id="r1"),
                                    _vote("FAIL", vote_id="r2")])
    assert d.outcome == ESCALATE_L2


# ---------------- iron rule 1 ----------------

def test_cross_package_pair_is_invalid():
    d = cascade_decide("behavior", [_vote("FAIL", basis="source_proven_missing",
                                          vote_id="r1", package_id="P1", sha="a" * 64),
                                    _vote("FAIL", basis="source_proven_missing",
                                          vote_id="r2", package_id="P2", sha="b" * 64)])
    assert d.outcome == ESCALATE_L2 and d.invalid_pair
    assert "iron rule 1" in d.reason and "different evidence packages" in d.reason


def test_same_id_different_sha_is_invalid():
    d = cascade_decide("behavior", [_vote("FAIL", basis="source_proven_missing",
                                          vote_id="r1", package_id="P", sha="a" * 64),
                                    _vote("FAIL", basis="source_proven_missing",
                                          vote_id="r2", package_id="P", sha="b" * 64)])
    assert d.invalid_pair and d.outcome == ESCALATE_L2


def test_exactly_two_votes_required():
    with pytest.raises(ValueError):
        cascade_decide("behavior", [_vote("FAIL", basis="source_proven_missing")])
    with pytest.raises(ValueError):
        cascade_decide("behavior", [_vote("UNKNOWN", vote_id="r1")] * 3)


def test_bad_failure_basis_rejected():
    with pytest.raises(ValueError, match="unsupported failure_basis"):
        admit_vote("behavior", _vote("FAIL", basis="runtime_observed"))
