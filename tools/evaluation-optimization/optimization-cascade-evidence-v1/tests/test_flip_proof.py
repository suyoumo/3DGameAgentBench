"""Flip proof (verification 1): replay historical votes through the new
cascade gate and require direction-consistency with the historical
outcomes.

Historical ground truth (frozen outputs, never modified here):
* T115/H01 v51: dual FAIL via source_proven_missing on a code-only plan
  for a behavior atom ({source,state}) -> ACCEPTED, parent terminal FAIL.
* T099/H12 v65: same shape -> ACCEPTED, terminal FAIL.
* T011/H05 v79: code-only plan for a behavior atom ({state,image})
  -> REJECTED invalid_scene_attempt at review (a code package cannot
  relax the contract's PASS evidence requirements).

The new gate must reproduce all three directions, and (flip side) must
REJECT a hypothetical PASS where the historical run had accepted FAIL --
proving the gate actually tightens, not just passes through.
"""
import pytest

from cascade.gate import FINAL_FAIL_L1, ESCALATE_L2, INVALID_SCENE_ATTEMPT
from flip_replay import PRECEDENTS, replay, historical_votes, simulated_votes


@pytest.fixture(scope="module")
def t115():
    return replay(PRECEDENTS["T115/H01"], task="T115", criterion_id="H01",
                  atom_id="T115.cp10.H01.a01")


@pytest.fixture(scope="module")
def t099():
    return replay(PRECEDENTS["T099/H12"], task="T099", criterion_id="H12",
                  atom_id="T099.cp10.H12.review27_cover")


@pytest.fixture(scope="module")
def t011():
    # The v79 run died at review; simulate the dual PASS the plan was
    # aiming for (the plan's own summary says it does NOT execute the
    # trajectory, i.e. it claims the case from code alone).
    from flip_replay import rebuild_package
    package = rebuild_package(PRECEDENTS["T011/H05"], task="T011",
                              criterion_id="H05", atom_id="T011.cp6.H05.a01")
    votes = simulated_votes(package, "PASS")
    return replay(PRECEDENTS["T011/H05"], task="T011", criterion_id="H05",
                  atom_id="T011.cp6.H05.a01", votes=votes)


# -------- classification of the historical atoms --------

def test_t115_classifies_behavior(t115):
    assert t115["spec_evidence_kinds"] == ["source", "state"]
    assert t115["atom_class"] == "behavior"


def test_t099_classifies_behavior(t099):
    assert t099["spec_evidence_kinds"] == ["source", "state"]
    assert t099["atom_class"] == "behavior"


def test_t011_classifies_behavior(t011):
    assert t011["spec_evidence_kinds"] == ["state", "image"]
    assert t011["atom_class"] == "behavior"


# -------- direction consistency: accepted FAIL stays accepted --------

def test_t115_dual_fail_terminal_at_level_1(t115):
    """Flip proof A: T115's accepted dual spm-FAIL must remain accepted."""
    assert [v["status"] for v in t115["votes"]] == ["FAIL", "FAIL"]
    assert all(v["failure_basis"] == "source_proven_missing" for v in t115["votes"])
    d = t115["decision"]
    assert d.outcome == FINAL_FAIL_L1
    assert d.evidence_package_level == 1 and not d.escalate
    assert all(a.admitted for a in d.votes)


def test_t099_dual_fail_terminal_at_level_1(t099):
    """Flip proof B: T099's accepted dual spm-FAIL must remain accepted."""
    assert [v["status"] for v in t099["votes"]] == ["FAIL", "FAIL"]
    d = t099["decision"]
    assert d.outcome == FINAL_FAIL_L1
    assert d.evidence_package_level == 1 and not d.escalate
    assert all(a.admitted for a in d.votes)


# -------- direction consistency: rejected PASS stays rejected --------

def test_t011_code_pass_rejected_and_escalates(t011):
    """Flip proof C: T011/H05's code-only package cannot PASS the behavior
    atom -- the gate rejects both votes as invalid_scene_attempt and
    escalates, matching the historical invalid_scene_attempt rejection."""
    d = t011["decision"]
    assert d.outcome == ESCALATE_L2 and d.escalate
    assert all(not a.admitted for a in d.votes)
    assert all(a.reason_code == INVALID_SCENE_ATTEMPT for a in d.votes)
    assert "T011/H05 v79" in d.votes[0].detail


def test_t011_package_rebuilds_from_frozen_plan(t011):
    """The replayed package is a genuine rebuild: KB-scale quotes that
    byte-verify against the frozen source (verify ran at construction)."""
    assert t011["package_quote_bytes"] <= 24_576
    assert t011["package_id"].endswith("codepkg-l1")
    assert t011["package_sha256"]


# -------- flip side: the gate genuinely tightens --------

def test_flip_t115_pass_would_now_be_rejected():
    """Counterfactual flip: if the T115 votes had come back PASS on the
    code package, the new gate REJECTS them -- the historical accept
    cannot be replayed into a level-1 PASS. This is the tightening proof."""
    from flip_replay import rebuild_package, simulated_votes
    package = rebuild_package(PRECEDENTS["T115/H01"], task="T115",
                              criterion_id="H01", atom_id="T115.cp10.H01.a01")
    votes = simulated_votes(package, "PASS")
    d = replay(PRECEDENTS["T115/H01"], task="T115", criterion_id="H01",
               atom_id="T115.cp10.H01.a01", votes=votes)["decision"]
    assert d.outcome == ESCALATE_L2
    assert all(a.reason_code == INVALID_SCENE_ATTEMPT for a in d.votes)


def test_flip_t115_mixed_fail_unknown_escalates():
    """One FAIL(spm) + one UNKNOWN on the code package: not terminal,
    escalates (design: mixed = level 2)."""
    from flip_replay import rebuild_package
    package = rebuild_package(PRECEDENTS["T115/H01"], task="T115",
                              criterion_id="H01", atom_id="T115.cp10.H01.a01")
    votes = [
        {"vote_id": "0001-r1", "status": "FAIL",
         "failure_basis": "source_proven_missing",
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
        {"vote_id": "0001-r2", "status": "UNKNOWN", "failure_basis": None,
         "package_id": package["package_id"],
         "package_sha256": package["package_sha256"], "package_level": 1},
    ]
    d = replay(PRECEDENTS["T115/H01"], task="T115", criterion_id="H01",
               atom_id="T115.cp10.H01.a01", votes=votes)["decision"]
    assert d.outcome == ESCALATE_L2 and not d.invalid_pair
