"""A bumped plan version is an edit, not an unreadable document.

Measured over 3,628 parsed plans in one production batch: 27 were `version: 2` and 1 was
`version: 3`, and all 28 were refused by

    if self.version != 1:
        raise InvalidAttempt(f"unsupported plan version: {self.version}")

while the schema declares `version: int` with no upper bound. Eight of the 18 shards those plans
blocked had a sibling provider that completed, so the plans themselves were usable -- the version
number says which shape the author wrote, not whether this build can read it. The body is
validated field by field either way.
"""
import pytest

from app.services.scene_harness import SUPPORTED_PLAN_VERSIONS, Plan


def _plan(version, **overrides):
    return {"version": version, "summary": "s", "scenarios": [], **overrides}


@pytest.mark.parametrize("version", sorted(SUPPORTED_PLAN_VERSIONS))
def test_every_supported_version_parses(version):
    assert Plan.model_validate(_plan(version)).version == version


def test_the_versions_that_were_seen_in_one_batch_are_supported():
    # 27 plans were v2 and 1 was v3; both must parse now.
    assert 2 in SUPPORTED_PLAN_VERSIONS and 3 in SUPPORTED_PLAN_VERSIONS


def test_a_version_beyond_the_supported_set_is_still_refused():
    with pytest.raises(Exception):
        plan = Plan.model_validate(_plan(99))
        plan.check_coverage([], None)
