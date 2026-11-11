import asyncio
from copy import deepcopy
import json

import pytest

from app.services.scene_harness import InvalidAttempt, invoke_json
from app.services.scene_payload import (
    compact_judgment_material, compact_source_inventory, restore_source_inventory,
)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def material():
    files = {}
    for index in range(120):
        files[f"assets/文件.{index}/frame.png"] = {
            "sha256": f"{index:064x}", "bytes": index, "source_text_supplied": False,
            "omission": "outside_text_bundle", "byte_identical_repository_reference": None,
        }
    special = files["assets/文件.60/frame.png"]
    del special["byte_identical_repository_reference"]
    special.update(path="literal record path", typed=[False, 0, 1.0, None, {"null": None}])
    return {"request.json": {"entry": "index.html"}, "source_inventory": {
        "scope": "unchanged", "files": files, "policy": "unchanged"},
        "source_files": {"index.html": "unaltered source"},
        "runtime.json": [{"id": "s", "events": []}]}


def test_inventory_roundtrip_preserves_order_types_missing_null_and_literal_path():
    original = material()
    before = encoded(original)
    packed = compact_source_inventory(original)
    assert "files" not in packed["source_inventory"]
    assert len(packed["source_inventory"]["files_tables"]["tables"]) == 3
    assert len(encoded(packed)) < len(before)
    restored = restore_source_inventory(json.loads(encoded(packed)))
    assert encoded(restored) == before == encoded(original)
    assert compact_source_inventory(packed) is packed
    assert restore_source_inventory(original) is original
    assert restore_source_inventory(compact_judgment_material(original)) == original


@pytest.mark.parametrize("files", [{}, {"small": {}}, {"bad": []}, {1: {"bytes": 3}},
                                  {"bad": {None: 3}}])
def test_unprofitable_or_unsupported_inventories_remain_literal(files):
    original = {"source_inventory": {"files": files}}
    assert compact_source_inventory(original) is original


def test_reserved_inventory_metadata_is_not_overwritten():
    original = material()
    original["source_inventory"]["files_tables"] = {"literal": "existing data"}
    assert compact_source_inventory(original) is original


@pytest.mark.parametrize("defect", [
    "encoding", "files_collision", "duplicate_path", "duplicate_column", "short_row",
    "long_row", "path_type", "column_type", "extra_table_field", "empty_tables",
])
def test_inventory_restore_rejects_ambiguous_or_malformed_rows(defect):
    packed = deepcopy(compact_source_inventory(material()))
    inventory = packed["source_inventory"]
    metadata = inventory["files_tables"]
    table = metadata["tables"][0]
    if defect == "encoding":
        metadata["encoding"] = "unknown"
    elif defect == "files_collision":
        inventory["files"] = {}
    elif defect == "duplicate_path":
        metadata["tables"][-1]["rows"].append(deepcopy(table["rows"][0]))
    elif defect == "duplicate_column":
        table["columns"][2] = table["columns"][1]
    elif defect == "short_row":
        table["rows"][0].pop()
    elif defect == "long_row":
        table["rows"][0].append(None)
    elif defect == "path_type":
        table["rows"][0][0] = None
    elif defect == "column_type":
        table["columns"][1] = 0
    elif defect == "extra_table_field":
        table["discarded"] = "must not silently ignore"
    else:
        metadata["tables"] = []
    with pytest.raises(ValueError, match="source inventory"):
        restore_source_inventory(packed)


@pytest.mark.parametrize("phase", ["build", "review", "judgment"])
def test_dispatch_compacts_inventory_before_budget_checks_and_preserves_schema(
        tmp_path, monkeypatch, phase):
    import app.services.scene_harness as harness

    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original game</html>")
    request = {"entry": "index.html", "context": ""}
    (tmp_path / "runtime.json").write_text('[{"id":"s","events":[]}]')
    schema = {"title": "Plan", "required": ["scenarios"]}
    (tmp_path / "schema.json").write_text(encoded(schema))
    inventory = material()["source_inventory"]
    monkeypatch.setattr(harness, "source_inventory", lambda *args: deepcopy(inventory))
    captured = []

    class StopBeforeProvider(Exception):
        pass

    def inspect(path, value):
        if path.name == "judgment-capacity.json":
            assert phase == "judgment"
            assert value["batches"][0]["prompt_chars"] > value["limit"] == 950_000
            return
        assert path.name == f"{phase}-request.json"
        captured.append(value["prompt"])
        raise StopBeforeProvider

    monkeypatch.setattr(harness, "write_json", inspect)

    def call():
        (tmp_path / "request.json").write_text(encoded(request))
        return asyncio.run(invoke_json(tmp_path, "Unchanged prompt.", phase,
                                       "deepseek-api+offline", 10))

    with pytest.raises(StopBeforeProvider):
        call()
    prompt = captured[-1]
    payload = json.loads(prompt[prompt.index('{"request.json":'):])
    restored = restore_source_inventory(payload)
    assert encoded(restored["source_inventory"]) == encoded(inventory)
    assert restored["source_files"] == payload["source_files"]
    assert ("schema.json" in payload) == (phase != "judgment")
    if phase != "judgment":
        assert payload["schema.json"] == schema
    saving = len(encoded(restored)) - len(encoded(payload))
    assert saving > 0

    # The same complete input would exceed the limit with ordinary inventory.
    request["context"] = "x" * (950_000 - len(prompt) - saving // 2)
    with pytest.raises(StopBeforeProvider):
        call()
    assert len(captured[-1]) <= 950_000 < len(captured[-1]) + saving
    assert json.loads((tmp_path / "request.json").read_text()) == request

    # Packing does not bypass the unchanged complete-input budget.
    request["context"] += "x" * saving
    with pytest.raises(InvalidAttempt, match="input character budget"):
        call()
    assert len(captured) == 2
