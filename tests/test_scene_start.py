import copy

import pytest

from app.services import start_mapping as sm
from app.services.progress_plugin import fingerprint
from app.services.scene_start import START_FIELDS, check_start_binding, evaluation_items, progress_plan
from test_progress_plugins import fixture  # noqa: F401
from test_start_mapping import plugin_job, sample_items

CRITERIA = [{"id": "r1", "description": "左键发射1颗子弹。", "weight": 3},
            {"id": "r2", "description": "Boss 出现后显示血条。", "weight": None}]


def refingerprint(binding):
    binding["binding_id"] = fingerprint({k: v for k, v in binding.items() if k != "binding_id"})


def bound(fixture):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",))
    _, status, attempt, package = sm.select_plugin(job, "attempt-1")
    items = sample_items()
    binding = sm.make_binding(status, package, attempt, items, harness="mock", prompt_sha256="0" * 64,
        assignments=[{"item_id": "r1", "start": "start", "reason": "fit"},
                     {"item_id": "r2", "start": None, "reason": "fresh"}])
    return root, {"binding": binding, "package": package}


def test_evaluation_items_and_public_contract(fixture):
    root, start_binding = bound(fixture)
    assert evaluation_items(CRITERIA, "prompt", None) == sample_items()
    assert START_FIELDS == ("binding_id", "plugin_id", "plugin_job", "plugin_attempt")
    assert progress_plan(start_binding["package"]).controls[0].id == "start"
    binding = start_binding["binding"]
    binding["assignments"].reverse()
    refingerprint(binding)
    starts = check_start_binding(start_binding, sample_items(), source=root, entry="index.html")
    assert starts == {"r1": "start", "r2": None}
    assert list(starts) == ["r1", "r2"]


@pytest.mark.parametrize("case,message", [
    ("items", "different item list"),
    ("plugin", "different plugin"),
    ("source", "Game source differs"),
    ("entry", "entry differs"),
    ("assignment", "missing item ids"),
    ("unvalidated", "validated control id"),
    ("package", "完整性"),
])
def test_check_start_binding_refusals(fixture, case, message):
    root, start_binding = bound(fixture)
    binding, package = start_binding["binding"], start_binding["package"]
    items, entry = sample_items(), "index.html"
    if case == "items":
        items = [{**items[0], "text": "changed"}, items[1]]
    elif case == "plugin":
        start_binding["package"] = None
    elif case == "source":
        (root / "index.html").write_text("changed", encoding="utf-8")
    elif case == "entry":
        entry = "other.html"
    elif case == "assignment":
        binding["assignments"].pop()
        refingerprint(binding)
    elif case == "unvalidated":
        binding["assignments"][1]["start"] = "next"
        refingerprint(binding)
    elif case == "package":
        start_binding["package"] = copy.deepcopy(package)
        start_binding["package"]["plan"]["summary"] = "tampered"
    with pytest.raises(ValueError, match=message):
        check_start_binding(start_binding, items, source=root, entry=entry)
