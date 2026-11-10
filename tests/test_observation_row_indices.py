"""Explicit original row labels preserve literal observations and old archives."""
from copy import deepcopy
import json

import pytest

from app.services.scene_payload import _compact_readable_runtime
from test_scene_payload import expand


def same(left, right):
    assert type(left) is type(right)
    if isinstance(left, dict):
        assert list(left) == list(right)
        for key in left:
            same(left[key], right[key])
    elif isinstance(left, list):
        assert len(left) == len(right)
        for a, b in zip(left, right, strict=True):
            same(a, b)
    elif isinstance(left, float):
        assert left.hex() == right.hex()
    else:
        assert left == right


def independent_decode(material):
    metadata = material["runtime_observation_blocks"]

    def resolve(value):
        if isinstance(value, dict):
            if set(value) == {metadata["reference_key"]}:
                table = metadata["tables"][value[metadata["reference_key"]]]
                restored = []
                for block in table["blocks"]:
                    for record in block["rows"]:
                        assert record["row_index"] == len(restored)
                        changing = {tuple(path): item for path, item in
                                    zip(block["columns"], record["values"], strict=True)}
                        row = {}
                        for path in block["field_order"]:
                            if tuple(path) in changing:
                                item = changing[tuple(path)]
                            else:
                                item = block["fixed"]
                                for key in path:
                                    item = item[key]
                            if not path:
                                row = deepcopy(item)
                                continue
                            target = row
                            for key in path[:-1]:
                                target = target.setdefault(key, {})
                            target[path[-1]] = deepcopy(item)
                        restored.append(row)
                assert len(restored) == table["row_count"]
                return restored
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        return value

    return resolve(material["runtime.json"])


@pytest.mark.parametrize("shape_change", [False, True])
def test_every_compressed_row_names_original_index_across_blocks_and_tables(shape_change):
    values = [None, 1, 1.0, True, False, -0.0, 5e-324, 10**70]
    samples = []
    for index in range(193):
        row = {"row_index": "original game data", "values": {"literal": index},
               "state": {"windActive": 64 <= index < 89, "number": values[index % len(values)]},
               "t_ms": index + 0.123456789012345,
               "literal": {"$arena_observation_blocks": 0, "a.b": -0.0, "": {}},
               "constant": "unchanged captured metadata " * 30}
        if shape_change and index >= 130:
            row["optional"] = None
        samples.append(row)
    value = {"runtime.json": [{
        "events": [{"state": {"windActive": False}, "capture": {"end": -0.0}, "screenshot": "original.png"}],
        "samples": samples,
        "actions": [{"input_edges": [{"kind": "press", "key": "e"}],
                     "condition_wait": {"checks": deepcopy(samples[17:147])}}],
    }]}
    before = deepcopy(value)
    encoded = _compact_readable_runtime(value)
    metadata = encoded["runtime_observation_blocks"]
    assert metadata["encoding"] == "literal_numeric_rows_with_fixed_fields_v2"
    assert metadata["reference_key"] != "$arena_observation_blocks"
    assert len(metadata["tables"]) == 2
    for table in metadata["tables"]:
        indices = []
        for block in table["blocks"]:
            assert block["rows_inclusive"] == [len(indices), len(indices) + len(block["rows"]) - 1]
            assert len(block["rows"]) <= 64
            indices.extend(record["row_index"] for record in block["rows"])
            assert all(set(record) == {"row_index", "values"} for record in block["rows"])
        assert indices == list(range(table["row_count"]))
    serialized = json.loads(json.dumps(encoded, ensure_ascii=False))
    same(independent_decode(serialized), before["runtime.json"])
    same(expand(serialized), before["runtime.json"])
    same(encoded["runtime.json"][0]["events"], before["runtime.json"][0]["events"])
    same(value, before)
    assert _compact_readable_runtime(encoded) is encoded


def test_legacy_v1_archive_remains_untouched_and_decodes():
    old = {
        "runtime.json": [{"samples": {"$arena_observation_blocks": 0}}],
        "runtime_observation_blocks": {
            "encoding": "literal_numeric_rows_with_fixed_fields_v1",
            "reference_key": "$arena_observation_blocks",
            "tables": [{"row_count": 2, "blocks": [{
                "rows_inclusive": [0, 1], "field_order": [["state", "windActive"]],
                "fixed": {}, "columns": [["state", "windActive"]], "rows": [[True], [False]],
            }]}],
        },
    }
    assert _compact_readable_runtime(old) is old
    assert expand(old) == [{"samples": [{"state": {"windActive": True}}, {"state": {"windActive": False}}]}]


def test_small_uncompressed_rows_stay_literal():
    value = {"runtime.json": [{"samples": [{"state": {"windActive": False}}]}]}
    assert _compact_readable_runtime(value) is value
