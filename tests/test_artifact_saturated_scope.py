import asyncio
import json

import pytest

from app.services.saturated_parent_scope import MODELS, TREATMENT, load_saturated_parent_scope
from scripts import run_artifact_validation as driver
from test_artifact_validation import manifest_fixture, setup


def scope_document(specification_sha256):
    return {
        "schema": "golden20-combined-five-model-parent-scope/v1",
        "required_models": sorted(MODELS),
        "policy": {
            "purpose": "pre-frozen common hard subset only",
            "auto_pass": False,
            "unknown_or_missing_is_full": False,
            "unknown_or_missing_is_nonfull": False,
            "any_fail_or_partial_retains_parent": True,
            "contract_review_required": True,
            "full_original_score_must_be_reported_separately": True,
        },
        "parents": [{
            "task": "T1", "parent_id": "C1", "skip_eligible": True, "reviewed_for_skip": True,
            "contract_review": {"current_standard_text_equal": True, "current_standard_atom_ids_equal": True},
            "score_treatment": TREATMENT, "specification_sha256": specification_sha256,
            "model_verdicts": {model: ["PASS"] for model in MODELS},
        }],
    }


def test_all_saturated_batch_skips_without_credentials_or_evaluation(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, _ = setup
    specification_path = tmp_path / "spec.json"
    driver.write(specification_path, spec)
    skip_path = tmp_path / "skip.json"
    driver.write(skip_path, scope_document(driver.file_sha256(specification_path)))
    manifest_path = tmp_path / "manifest.json"
    driver.write(manifest_path, {
        "scope": "offline hard subset", "policy": policy, "saturated_parent_scope": "skip.json",
        "tasks": [{"id": "T1", "source": str(source), "entry": "index.html",
                   "specification": str(specification_path), "parent_ids": ["C1"]}],
    })
    monkeypatch.delenv("JUDGE_API_KEY")
    monkeypatch.setattr(driver.getpass, "getpass", lambda *_: pytest.fail("Unexpected credential request"))

    async def forbidden(*args, **kwargs):
        pytest.fail("Saturated parent reached evaluation")

    monkeypatch.setattr(driver, "run_parent", forbidden)
    output = tmp_path / "output"
    asyncio.run(driver.run(manifest_path, output))
    progress = driver.read(output / "progress.json")
    assert progress["status"] == "FINISHED"
    assert progress["tasks"]["T1"]["status"] == "COMPLETED_WITH_SKIPS"
    assert progress["tasks"]["T1"]["parents"][0]["status"] == "SKIPPED_SATURATED"
    assert progress["evaluated_parents"] == 0 and progress["skipped_saturated_parents"] == 1
    assert driver.read(output / "frozen-batch.json")["saturated_parent_scope"]["sha256"] == driver.file_sha256(skip_path)
    assert driver.read(output / "T1/C1/validation-status.json")["score_treatment"] == TREATMENT
    assert not calls


def test_saturated_scope_rejects_changed_specification(setup, tmp_path):
    source, spec, _, _, policy, _, _ = setup
    specification_path = tmp_path / "spec.json"
    driver.write(specification_path, spec)
    skip_path = tmp_path / "skip.json"
    driver.write(skip_path, scope_document("0" * 64))
    manifest_path = tmp_path / "manifest.json"
    driver.write(manifest_path, {
        "scope": "offline", "policy": policy, "saturated_parent_scope": "skip.json",
        "tasks": [{"id": "T1", "source": str(source), "entry": "index.html",
                   "specification": str(specification_path), "parent_ids": ["C1"]}],
    })
    with pytest.raises(ValueError, match="specification changed"):
        asyncio.run(driver.run(manifest_path, tmp_path / "output", prepare_only=True))


@pytest.mark.parametrize("active_sibling", [False, True])
def test_prepare_only_budgets_only_tasks_with_active_parents(setup, tmp_path, active_sibling):
    ids = ("T1", "T2") if active_sibling else ("T1",)
    manifest, tasks = manifest_fixture(setup, tmp_path, ids, parent_ids=("C1", "C2"))
    annotation = scope_document(driver.file_sha256(tasks[0]["specification"]))
    excluded = annotation["parents"][0]
    annotation["parents"].append({**excluded, "parent_id": "C2"})
    if active_sibling:
        annotation["parents"].append({**excluded, "task": "T2"})
    driver.write(tmp_path / "skip.json", annotation)
    driver.write(manifest, {**driver.read(manifest), "saturated_parent_scope": "skip.json"})
    (setup[0] / "index.html").write_text("x" * 950_001)

    output = tmp_path / "output"
    if active_sibling:
        with pytest.raises(ValueError, match=r"prompt budget: \['T2'\]"):
            asyncio.run(driver.run(manifest, output, prepare_only=True))
    else:
        asyncio.run(driver.run(manifest, output, prepare_only=True))
    report = driver.read(output / "preflight.json")
    assert report["status"] == ("SOURCE_OVER_BUDGET" if active_sibling else "PREPARED")
    assert set(report["source_prompt_chars"]) == ({"T2"} if active_sibling else set())
    assert report["evaluated_parents"] == int(active_sibling)
    assert report["model_calls"] == 0 and not setup[-2]


@pytest.mark.parametrize("verdicts", [
    {model: ["PASS"] for model in sorted(MODELS)[:-1]},
    {model: ["PASS", "UNKNOWN"] if model == "gpt6astra" else ["PASS"] for model in MODELS},
    {model: ["UNVERIFIABLE"] for model in MODELS},
    {model: ["PASS", "FAIL"] if model == "opus5.5" else ["PASS"] for model in MODELS},
])
def test_saturated_scope_rejects_missing_unknown_or_nonfull_history(tmp_path, verdicts):
    document = scope_document("0" * 64)
    document["parents"][0]["model_verdicts"] = verdicts
    path = tmp_path / "skip.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Invalid saturated parent"):
        load_saturated_parent_scope(tmp_path / "manifest.json", {"saturated_parent_scope": "skip.json"})


def test_saturated_scope_requires_contract_review(tmp_path):
    document = scope_document("0" * 64)
    document["parents"][0]["reviewed_for_skip"] = False
    path = tmp_path / "skip.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Invalid saturated parent"):
        load_saturated_parent_scope(tmp_path / "manifest.json", {"saturated_parent_scope": "skip.json"})


def test_hard_bench_three_model_parent_scope_is_accepted(tmp_path):
    from app.services.saturated_parent_scope import HARD_BENCH_MODELS, HARD_BENCH_SCHEMA
    document = scope_document("0" * 64)
    document["schema"] = HARD_BENCH_SCHEMA
    document["required_models"] = sorted(HARD_BENCH_MODELS)
    document["parents"][0]["model_verdicts"] = {model: ["PASS"] for model in HARD_BENCH_MODELS}
    path = tmp_path / "skip.json"
    path.write_text(json.dumps(document))
    scope = load_saturated_parent_scope(tmp_path / "manifest.json", {"saturated_parent_scope": "skip.json"})
    assert set(scope["parents"]) == {("T1", "C1")}


def test_saturated_scope_rejects_unknown_schema_with_empty_models(tmp_path):
    document = scope_document("0" * 64)
    document["schema"] = "unknown-schema/v999"
    document["required_models"] = []
    document["parents"][0]["model_verdicts"] = {}
    path = tmp_path / "skip.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="unsafe schema"):
        load_saturated_parent_scope(tmp_path / "manifest.json", {"saturated_parent_scope": "skip.json"})


@pytest.mark.parametrize("verdicts", [
    {model: [] for model in ("gpt6astra", "opus5.5", "opus5")},
    {model: ["PASS", "UNKNOWN"] for model in ("gpt6astra", "opus5.5", "opus5")},
    {model: ["PASS", "PARTIAL"] for model in ("gpt6astra", "opus5.5", "opus5")},
    {model: ["PASS"] for model in ("gpt6astra", "opus5.5")},
])
def test_hard_bench_scope_rejects_nonfull_or_missing_history(tmp_path, verdicts):
    from app.services.saturated_parent_scope import HARD_BENCH_MODELS, HARD_BENCH_SCHEMA
    document = scope_document("0" * 64)
    document["schema"] = HARD_BENCH_SCHEMA
    document["required_models"] = sorted(HARD_BENCH_MODELS)
    document["parents"][0]["model_verdicts"] = verdicts
    path = tmp_path / "skip.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Invalid saturated parent"):
        load_saturated_parent_scope(tmp_path / "manifest.json", {"saturated_parent_scope": "skip.json"})
