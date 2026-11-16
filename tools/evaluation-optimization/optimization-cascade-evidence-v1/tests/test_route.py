"""Escalation router unit tests (design item 4)."""
import json

import pytest

from cascade.gate import ESCALATE_L2, cascade_decide, admit_vote
from cascade.route import route_escalation, write_escalation_record, LEVEL_2_FLOW


def _votes(pkg_id, sha, status_pair, basis=None):
    return [
        {"vote_id": "r1", "status": status_pair[0], "failure_basis": basis,
         "package_id": pkg_id, "package_sha256": sha, "package_level": 1},
        {"vote_id": "r2", "status": status_pair[1], "failure_basis": basis,
         "package_id": pkg_id, "package_sha256": sha, "package_level": 1},
    ]


def test_route_record_shape(tmp_path):
    pkg_id = "T001.H01.atom.case-1.codepkg-l1"
    votes = _votes(pkg_id, "a" * 64, ("UNKNOWN", "UNKNOWN"))
    decision = cascade_decide("behavior", votes)
    record = route_escalation(decision, task="T001", parent_id="H01")
    data = record.to_json_dict()
    assert data["action"] == "escalate_level_2"
    assert data["schema_version"] == 2
    assert data["level_1_package_id"] == pkg_id
    assert data["level_1_package_sha256"] == "a" * 64
    assert data["level_2_flow"] == LEVEL_2_FLOW
    assert "P0-A" in data["level_2_flow"]
    assert data["criterion_id"] == "H01" and data["atom_id"] == "atom"
    assert len(data["frozen_level_1_votes"]) == 2
    assert data["frozen_level_1_votes"][0]["vote_id"] == "r1"


def test_lineage_policy_is_dual_independent_no_cross_import():
    """C2 fix: escalation = two independent complete lineages; no import
    of level-1 artifacts into the level-2 batch (P0-A identity XOR)."""
    pkg_id = "T001.H01.atom.case-1.codepkg-l1"
    votes = _votes(pkg_id, "a" * 64, ("UNKNOWN", "UNKNOWN"))
    decision = cascade_decide("behavior", votes)
    data = route_escalation(decision, task="T001", parent_id="H01").to_json_dict()
    policy = data["lineage_policy"]
    assert policy["cross_package_import"].startswith("forbidden")
    assert "fresh" in policy["level_2_lineage"]
    # The old identity.imports[] carry mechanism must be gone.
    serialized = json.dumps(data)
    assert "identity.imports" not in serialized
    assert policy["iron_rule_1"].startswith("enforced per package")


def test_route_rejects_terminal_decisions():
    pkg_id = "T001.H01.atom.case-1.codepkg-l1"
    votes = _votes(pkg_id, "a" * 64, ("FAIL", "FAIL"), basis="source_proven_missing")
    decision = cascade_decide("behavior", votes)
    with pytest.raises(ValueError, match="only routes escalate"):
        route_escalation(decision, task="T001", parent_id="H01")


def test_route_freezes_rejected_votes(tmp_path):
    pkg_id = "T001.H01.atom.case-1.codepkg-l1"
    votes = _votes(pkg_id, "a" * 64, ("PASS", "PASS"))
    decision = cascade_decide("behavior", votes)
    record = route_escalation(decision, task="T001", parent_id="H01", votes=votes)
    assert list(record.reason_codes) == ["invalid_scene_attempt"]
    assert all(v["status"] == "PASS" for v in record.frozen_level_1_votes)


def test_write_record_to_disk(tmp_path):
    pkg_id = "T001.H01.atom.case-1.codepkg-l1"
    votes = _votes(pkg_id, "a" * 64, ("PASS", "FAIL"))
    decision = cascade_decide("behavior", votes)
    record = route_escalation(decision, task="T001", parent_id="H01")
    target = write_escalation_record(record, tmp_path / "drill" / "escalation.json")
    assert target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["action"] == "escalate_level_2"
    assert data["level_1_package_sha256"] == "a" * 64
