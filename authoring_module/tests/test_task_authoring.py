import asyncio
import copy
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from arena_authoring.database import Base, get_db
from arena_authoring.main import app, preview_app
from arena_authoring.models import DraftRound, DraftScoringPoint


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

SPECLESS_EDGE_PROBES = ()


def _executable_javascript(source: str) -> str:
    """Mask comments and literal payloads while retaining template expressions."""
    output: list[str] = []
    index = 0
    while index < len(source):
        if source.startswith("//", index):
            end = source.find("\n", index)
            end = len(source) if end < 0 else end
            output.append(" " * (end - index))
            index = end
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            end = len(source) - 2 if end < 0 else end
            output.append(" " * (end + 2 - index))
            index = end + 2
        elif source[index] in "'\"":
            quote = source[index]
            output.append(" ")
            index += 1
            while index < len(source) and source[index] != quote:
                if source[index] == "\\":
                    output.append("  ")
                    index += 2
                else:
                    output.append("\n" if source[index] == "\n" else " ")
                    index += 1
            if index < len(source):
                output.append(" ")
                index += 1
        elif source[index] == "`":
            output.append(" ")
            index += 1
            while index < len(source) and source[index] != "`":
                if source.startswith("${", index):
                    depth, start = 1, index + 2
                    index = start
                    while index < len(source) and depth:
                        depth += (source[index] == "{") - (source[index] == "}")
                        index += 1
                    output.append(_executable_javascript(source[start:index - 1]))
                else:
                    output.append("\n" if source[index] == "\n" else " ")
                    index += 1
            if index < len(source):
                output.append(" ")
                index += 1
        else:
            output.append(source[index])
            index += 1
    return "".join(output)


def _callable_inventory(source: str) -> list[tuple[str, str]]:
    executable = _executable_javascript(source)
    patterns = (
        r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{",
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function(?:\s+[A-Za-z_$][\w$]*)?\s*\([^)]*\)\s*\{",
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{",
        r"(?:[,{;]\s*)(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{",
    )
    found: dict[int, tuple[str, str]] = {}
    for pattern in patterns:
        for match in re.finditer(pattern, executable):
            start, depth = match.end() - 1, 0
            for end in range(start, len(executable)):
                depth += (executable[end] == "{") - (executable[end] == "}")
                if depth == 0:
                    found[start] = (match.group(1), executable[start + 1:end])
                    break
    return list(found.values())


def _authoring_role_counts(source: str) -> dict[str, list[str]]:
    roles = {"loader": [], "list": [], "workspace": []}
    for name, body in _callable_inventory(source):
        if "fetch(" in body and "draftState.drafts" in body and "renderDraftList" in body:
            roles["loader"].append(name)
        if "draftState.drafts" in body and "createElement" in body and "openDraft" in body:
            roles["list"].append(name)
        if "draftState.active" in body and "createElement" in body and "renderRound" in body:
            roles["workspace"].append(name)
    return roles


def _controlled_source_hashes(temporary_directory: Path) -> dict[str, str]:
    tracked = REPOSITORY_ROOT / "arena_authoring" / "vendor" / "three" / "LICENSE"
    temporary = temporary_directory / "authoring-test-sentinel.txt"
    if not temporary.exists():
        temporary.write_text("test-owned sentinel", encoding="utf-8")
    return {
        "arena_authoring/vendor/three/LICENSE": hashlib.sha256(tracked.read_bytes()).hexdigest(),
        "temporary-sentinel": hashlib.sha256(temporary.read_bytes()).hexdigest(),
    }


class TaskAuthoringTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "drafts.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def setup_database():
            async with self.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

        async def override_get_db():
            async with self.sessions() as session:
                yield session

        asyncio.run(setup_database())
        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)
        self.before_hashes = _controlled_source_hashes(Path(self.temporary_directory.name))

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(self.engine.dispose())
        self.assertEqual(self.before_hashes, _controlled_source_hashes(Path(self.temporary_directory.name)))
        self.temporary_directory.cleanup()

    def create_default_draft(self) -> dict:
        response = self.client.post("/api/drafts")
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    @staticmethod
    def snapshot_payload(draft: dict, title: str) -> dict:
        return {
            "base_revision": draft["revision"],
            "title": title,
            "rounds": [{
                "id": round_item["id"],
                "turn_type": round_item["turn_type"],
                "prompt": round_item["prompt"],
                "scoring_points": [{
                    "id": point["id"],
                    "point_id": point["point_id"],
                    "category": point["category"],
                    "operation": point["operation"],
                    "expected_result": point["expected_result"],
                } for point in round_item["scoring_points"]],
            } for round_item in draft["rounds"]],
        }

    def test_create_default_draft(self):
        draft = self.create_default_draft()

        self.assertEqual(draft["title"], "未命名任务")
        self.assertEqual(draft["revision"], 1)
        self.assertEqual(draft["validation_status"], "incomplete")
        self.assertEqual(len(draft["rounds"]), 1)
        self.assertEqual(draft["rounds"][0]["turn_type"], "build")
        self.assertEqual(draft["rounds"][0]["prompt"], "")
        self.assertEqual(draft["rounds"][0]["scoring_points"], [])
        self.assertTrue(draft["issues"])

    def test_incomplete_snapshot_survives_reopen(self):
        draft = self.create_default_draft()
        round_id = draft["rounds"][0]["id"]
        payload = {
            "base_revision": draft["revision"],
            "title": "存档标题",
            "rounds": [{
                "id": round_id,
                "turn_type": "build",
                "prompt": "保留这一段未完成的作者需求。",
                "scoring_points": [],
            }],
        }

        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["revision"], 2)

        reopened = self.client.get(f"/api/drafts/{draft['id']}")
        self.assertEqual(reopened.status_code, 200, reopened.text)
        snapshot = reopened.json()
        self.assertEqual(snapshot["title"], payload["title"])
        self.assertEqual(snapshot["rounds"][0]["id"], round_id)
        self.assertEqual(snapshot["rounds"][0]["prompt"], payload["rounds"][0]["prompt"])
        self.assertTrue(snapshot["issues"])

    def test_reopen_is_read_only(self):
        draft = self.create_default_draft()
        before_history = self.client.get(f"/api/drafts/{draft['id']}/history").json()

        listed_twice = [self.client.get("/api/drafts").json() for _ in range(2)]
        reopened_twice = [self.client.get(f"/api/drafts/{draft['id']}").json() for _ in range(2)]
        after_history = self.client.get(f"/api/drafts/{draft['id']}/history").json()

        self.assertEqual([item["id"] for item in listed_twice[0]], [draft["id"]])
        self.assertEqual(listed_twice[0], listed_twice[1])
        self.assertEqual(reopened_twice[0], reopened_twice[1])
        self.assertEqual(before_history, after_history)

    def test_history_is_factual_revision_bound_and_read_only(self):
        draft = self.create_default_draft()
        saved = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json=self.snapshot_payload(draft, "Renamed draft"),
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        first = self.client.get(f"/api/drafts/{draft['id']}/history?limit=1&offset=0")
        repeated = self.client.get(f"/api/drafts/{draft['id']}/history?limit=1&offset=0")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), repeated.json())
        self.assertTrue(first.json()["has_more"])
        self.assertEqual(len(first.json()["items"]), 1)
        all_events = self.client.get(f"/api/drafts/{draft['id']}/history?limit=20").json()["items"]
        self.assertIn("重命名任务", [event["action"] for event in all_events])
        self.assertNotIn("restore", " ".join(event["action"].lower() for event in all_events))

    def test_snapshot_history_classifies_title_round_and_scoring_changes(self):
        draft = self.create_default_draft()
        baseline_payload = self.snapshot_payload(draft, "Baseline")
        baseline_payload["rounds"][0].update({
            "prompt": "Build the base",
            "scoring_points": [{
                "point_id": "base-point", "category": "new",
                "operation": "build base", "expected_result": "base is visible",
            }],
        })
        baseline_payload["rounds"].append({"turn_type": "add", "prompt": "Add an item", "scoring_points": []})
        baseline = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=baseline_payload)
        self.assertEqual(baseline.status_code, 200, baseline.text)

        changed_payload = self.snapshot_payload(baseline.json(), "Renamed task")
        changed_payload["rounds"] = [
            changed_payload["rounds"][1],
            changed_payload["rounds"][0],
            {"turn_type": "remove", "prompt": "Remove the item", "scoring_points": []},
        ]
        changed_payload["rounds"][1]["prompt"] = "Build the revised base"
        changed_payload["rounds"][1]["scoring_points"][0]["operation"] = "build revised base"
        changed_payload["rounds"][1]["scoring_points"].append({
            "point_id": "absence-point", "category": "absence",
            "operation": "observe absence", "expected_result": "the item is gone",
        })
        changed = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=changed_payload)
        self.assertEqual(changed.status_code, 200, changed.text)
        snapshot = changed.json()
        event = next(item for item in self.client.get(f"/api/drafts/{draft['id']}/history").json()["items"] if item["revision"] == snapshot["revision"])

        self.assertEqual(event["action"], "重命名任务等 7 项更改")
        changes = event["detail_json"]["changes"]
        self.assertEqual(changes[0], {"entity": "task", "changed_fields": ["title"]})
        self.assertIn({
            "entity": "round", "id": baseline.json()["rounds"][1]["id"],
            "before_position": 2, "after_position": 1,
        }, changes)
        self.assertIn({
            "entity": "round", "id": baseline.json()["rounds"][0]["id"],
            "before_position": 1, "after_position": 2,
        }, changes)
        self.assertIn({"entity": "round", "id": snapshot["rounds"][2]["id"], "after_position": 3}, changes)
        self.assertIn({
            "entity": "round", "id": baseline.json()["rounds"][0]["id"],
            "before_position": 1, "after_position": 2, "changed_fields": ["prompt"],
        }, changes)
        self.assertIn({
            "entity": "scoring_point", "id": baseline.json()["rounds"][0]["scoring_points"][0]["id"],
            "point_id": "base-point", "round_id": baseline.json()["rounds"][0]["id"],
            "before_position": 1, "after_position": 1, "changed_fields": ["operation"],
        }, changes)
        added_point = snapshot["rounds"][1]["scoring_points"][1]
        self.assertIn({
            "entity": "scoring_point", "id": added_point["id"], "point_id": "absence-point",
            "round_id": baseline.json()["rounds"][0]["id"], "after_position": 2,
        }, changes)
        self.assertNotIn("Renamed task", repr(event["detail_json"]))
        self.assertNotIn("Build the revised base", repr(event["detail_json"]))

        removed_payload = self.snapshot_payload(snapshot, "Renamed task")
        removed_payload["rounds"].pop()
        removed_payload["rounds"][1]["scoring_points"].pop()
        removed = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=removed_payload)
        self.assertEqual(removed.status_code, 200, removed.text)
        removed_event = next(item for item in self.client.get(f"/api/drafts/{draft['id']}/history").json()["items"] if item["revision"] == removed.json()["revision"])
        self.assertEqual(removed_event["action"], "删除第 3 轮等 2 项更改")
        self.assertIn({
            "entity": "round", "id": snapshot["rounds"][2]["id"], "before_position": 3,
        }, removed_event["detail_json"]["changes"])
        self.assertIn({
            "entity": "scoring_point", "id": added_point["id"], "point_id": "absence-point",
            "round_id": baseline.json()["rounds"][0]["id"], "before_position": 2,
        }, removed_event["detail_json"]["changes"])

    def test_snapshot_history_uses_neutral_save_for_no_diff(self):
        draft = self.create_default_draft()
        saved = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json=self.snapshot_payload(draft, draft["title"]),
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        event = next(item for item in self.client.get(f"/api/drafts/{draft['id']}/history").json()["items"] if item["revision"] == saved.json()["revision"])
        self.assertEqual(event["action"], "保存草稿")
        self.assertEqual(event["detail_json"], {"changes": []})

    def test_authoring_ui_has_semantic_history_and_responsive_anchors(self):
        source = (REPOSITORY_ROOT / "arena_authoring" / "static" / "app.js").read_text(encoding="utf-8")
        styles = (REPOSITORY_ROOT / "arena_authoring" / "static" / "style.css").read_text(encoding="utf-8")
        for symbol in [
            "scheduleDraftValidation", "focusDraftIssue", "renderDraftHistory",
            "loadDraftHistory", "textContent", "aria-live",
        ]:
            self.assertIn(symbol, source)
        authoring_source = source[source.index("function renderDraftWorkspace"):source.index("// --- Harnesses ---")]
        self.assertNotIn("innerHTML", authoring_source)
        self.assertIn("264px minmax(520px, 1fr) 300px", styles)
        self.assertIn("@media (max-width: 899px)", styles)
        self.assertIn("@media (max-width: 720px)", styles)

    def test_history_uses_fixed_factual_kinds_not_author_text(self):
        draft = self.create_default_draft()
        hostile_title = '<img src=x onerror=alert(1)>'
        saved = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json=self.snapshot_payload(draft, hostile_title),
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        events = self.client.get(f"/api/drafts/{draft['id']}/history?limit=20").json()["items"]
        rename = next(event for event in events if event["action"] == "重命名任务")
        self.assertEqual(rename["detail_json"], {"changes": [{"entity": "task", "changed_fields": ["title"]}]})
        self.assertNotIn(hostile_title, repr(rename))

    def test_hostile_authored_values_round_trip_as_inert_data(self):
        draft = self.create_default_draft()
        hostile = '<script>alert("draft")</script>'
        payload = self.validation_document()
        payload["title"] = hostile
        for index, round_item in enumerate(payload["rounds"]):
            round_item["prompt"] = f"{hostile} operate {index} result {index}"
            point = round_item["scoring_points"][0]
            point["point_id"] = f"{hostile}-{index}"
            point["operation"] = f"operate {index}"
            point["expected_result"] = f"result {index}"
        payload["base_revision"] = draft["revision"]
        payload["rounds"][0]["id"] = draft["rounds"][0]["id"]

        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        reopened = self.client.get(f"/api/drafts/{draft['id']}").json()
        self.assertEqual(reopened["title"], hostile)
        self.assertEqual(reopened["rounds"][0]["prompt"], payload["rounds"][0]["prompt"])
        self.assertEqual(reopened["rounds"][0]["scoring_points"][0]["point_id"], f"{hostile}-0")

    def test_authoring_routes_are_control_only_and_sources_are_unchanged(self):
        self.assertEqual(self.client.get("/api/drafts").status_code, 200)
        self.assertEqual(TestClient(preview_app).get("/api/drafts").status_code, 404)
        self.assertEqual(self.before_hashes, _controlled_source_hashes(Path(self.temporary_directory.name)))
        source = Path(__file__).read_text(encoding="utf-8")
        helper = source[source.index("def _controlled_source_hashes"):source.index("class TaskAuthoringTests")]
        self.assertNotIn("rglob", helper)
        self.assertNotIn("author_kit", helper)

    def test_authoring_ui_has_one_active_implementation(self):
        source = (REPOSITORY_ROOT / "arena_authoring" / "static" / "app.js").read_text(encoding="utf-8")
        for discarded in (
            "discardedDraftLoader", "discardedDraftListRenderer", "discardedDraftWorkspace",
            "legacyRenderDraftWorkspace", "obsoleteLoadDrafts", "obsoleteRenderDraftList",
            "retiredDraftWorkspaceRenderer",
        ):
            self.assertNotIn(discarded, _executable_javascript(source))
        self.assertEqual(_authoring_role_counts(source), {
            "loader": ["loadDrafts"],
            "list": ["renderDraftList"],
            "workspace": ["renderDraftWorkspace"],
        })

        bodies = {
            "loader": "fetch('/api/drafts'); draftState.drafts = []; renderDraftList();",
            "list": "draftState.drafts; document.createElement('button'); openDraft('id');",
            "workspace": "draftState.active; document.createElement('input'); renderRoundRail(draftState.active);",
        }
        variants = (
            "function copy() { BODY }",
            "async function copy() { BODY }",
            "const copy = function() { BODY };",
            "const copy = async function() { BODY };",
            "const copy = () => { BODY };",
            "const copy = async () => { BODY };",
            "const owner = { copy() { BODY } }; document.addEventListener('click', () => owner.copy());",
            "class Owner { copy() { BODY } } const owner = new Owner(); document.addEventListener('click', () => owner.copy());",
            "document.addEventListener('click', () => { function copy() { BODY } copy(); });",
        )
        for role, body in bodies.items():
            for variant in variants:
                with self.subTest(role=role, variant=variant):
                    variant_source = variant.replace("BODY", body)
                    self.assertIn("copy", [name for name, _ in _callable_inventory(variant_source)])
                    self.assertIn("copy", _authoring_role_counts(variant_source)[role])
        decoys = "// fetch('/api/drafts') draftState.drafts renderDraftList()\nconst text = 'draftState.drafts createElement openDraft'; const note = `renderRound ${'text'}`; const harmless = () => 1;"
        self.assertEqual(_authoring_role_counts(decoys), {"loader": [], "list": [], "workspace": []})

    def test_concurrent_snapshot_compare_and_swap(self):
        draft = self.create_default_draft()
        winner = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json=self.snapshot_payload(draft, "赢家标题"),
        )
        loser = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json=self.snapshot_payload(draft, "失败者标题"),
        )

        self.assertEqual(winner.status_code, 200, winner.text)
        self.assertEqual(loser.status_code, 409, loser.text)
        self.assertEqual(loser.json()["detail"]["code"], "stale_revision")
        self.assertEqual(loser.json()["detail"]["submitted_revision"], 1)
        self.assertEqual(loser.json()["detail"]["current_revision"], 2)
        current = self.client.get(f"/api/drafts/{draft['id']}").json()
        self.assertEqual(current["title"], "赢家标题")
        self.assertEqual(current["revision"], 2)
        self.assertEqual(len(self.client.get(f"/api/drafts/{draft['id']}/history").json()["items"]), 2)

    def test_stale_snapshot_preserves_order(self):
        draft = self.create_default_draft()
        payload = self.snapshot_payload(draft, "带顺序的草稿")
        payload["rounds"].append({
            "turn_type": "add",
            "prompt": "第二轮",
            "scoring_points": [],
        })
        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
        stale = self.snapshot_payload(draft, "过期顺序")
        stale["rounds"] = list(reversed(stale["rounds"]))

        response = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=stale)

        self.assertEqual(response.status_code, 409, response.text)
        current = self.client.get(f"/api/drafts/{draft['id']}").json()
        self.assertEqual([round_item["id"] for round_item in current["rounds"]], [
            round_item["id"] for round_item in saved["rounds"]
        ])

    def test_absolute_snapshot_upserts_without_duplicate_children(self):
        draft = self.create_default_draft()
        payload = self.snapshot_payload(draft, "带评分点的草稿")
        payload["rounds"][0]["scoring_points"] = [{
            "point_id": "build-01",
            "category": "new",
            "operation": "开始游戏",
            "expected_result": "场景可见",
        }]
        first = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        repeat = self.snapshot_payload(first.json(), "同一评分点")
        second = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=repeat)

        self.assertEqual(second.status_code, 200, second.text)
        snapshot = second.json()
        self.assertEqual(len(snapshot["rounds"]), 1)
        self.assertEqual(len(snapshot["rounds"][0]["scoring_points"]), 1)
        self.assertEqual(snapshot["rounds"][0]["scoring_points"][0]["point_id"], "build-01")

    def test_injected_history_failure_rolls_back_the_aggregate(self):
        draft = self.create_default_draft()
        payload = self.snapshot_payload(draft, "不会写入")
        with patch("arena_authoring.services.task_authoring.DraftEditEvent", side_effect=RuntimeError("injected failure")):
            with self.assertRaises(RuntimeError):
                self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)

        current = self.client.get(f"/api/drafts/{draft['id']}").json()
        self.assertEqual(current["title"], "未命名任务")
        self.assertEqual(current["revision"], 1)
        self.assertEqual(len(self.client.get(f"/api/drafts/{draft['id']}/history").json()["items"]), 1)

    def test_draft_lifecycle_is_independent(self):
        source = self.create_default_draft()
        source_payload = self.snapshot_payload(source, "Source task")
        source_payload["rounds"][0]["prompt"] = "Keep this exact author text."
        source_payload["rounds"][0]["scoring_points"] = [{
            "point_id": "build-01",
            "category": "new",
            "operation": "Start the game",
            "expected_result": "A playable scene appears",
        }]
        saved_source = self.client.put(
            f"/api/drafts/{source['id']}/snapshot",
            json=source_payload,
        )
        self.assertEqual(saved_source.status_code, 200, saved_source.text)

        renamed_payload = self.snapshot_payload(saved_source.json(), "Renamed source")
        renamed = self.client.put(
            f"/api/drafts/{source['id']}/snapshot",
            json=renamed_payload,
        )
        self.assertEqual(renamed.status_code, 200, renamed.text)

        copied = self.client.post(
            f"/api/drafts/{source['id']}/duplicate",
            json={"base_revision": renamed.json()["revision"]},
        )
        self.assertEqual(copied.status_code, 201, copied.text)
        copied_snapshot = copied.json()
        source_snapshot = renamed.json()
        self.assertEqual(copied_snapshot["title"], "Renamed source \u526f\u672c")
        self.assertNotEqual(copied_snapshot["id"], source_snapshot["id"])
        self.assertEqual(copied_snapshot["revision"], 1)
        self.assertEqual(len(copied_snapshot["rounds"]), 1)
        self.assertNotEqual(copied_snapshot["rounds"][0]["id"], source_snapshot["rounds"][0]["id"])
        self.assertEqual(copied_snapshot["rounds"][0]["prompt"], source_snapshot["rounds"][0]["prompt"])
        self.assertEqual(copied_snapshot["rounds"][0]["scoring_points"][0]["point_id"], "build-01")
        self.assertNotEqual(
            copied_snapshot["rounds"][0]["scoring_points"][0]["id"],
            source_snapshot["rounds"][0]["scoring_points"][0]["id"],
        )
        self.assertEqual(
            copied_snapshot["rounds"][0]["scoring_points"][0]["operation"],
            "Start the game",
        )
        self.assertEqual(
            copied_snapshot["rounds"][0]["scoring_points"][0]["expected_result"],
            "A playable scene appears",
        )
        self.assertEqual(len(self.client.get(f"/api/drafts/{copied_snapshot['id']}/history").json()["items"]), 1)

        deleted = self.client.request(
            "DELETE",
            f"/api/drafts/{source['id']}",
            json={"base_revision": source_snapshot["revision"]},
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertEqual(self.client.get(f"/api/drafts/{source['id']}").status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/drafts/{copied_snapshot['id']}").status_code,
            200,
        )

    def test_delete_is_revision_checked_and_rolls_back_on_failure(self):
        draft = self.create_default_draft()
        stale = self.client.request(
            "DELETE",
            f"/api/drafts/{draft['id']}",
            json={"base_revision": 0},
        )
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(self.client.get(f"/api/drafts/{draft['id']}").status_code, 200)

        with patch("arena_authoring.services.task_authoring.DraftEditEvent", side_effect=RuntimeError("injected failure")):
            with self.assertRaises(RuntimeError):
                self.client.request(
                    "DELETE",
                    f"/api/drafts/{draft['id']}",
                    json={"base_revision": draft["revision"]},
                )

        current = self.client.get(f"/api/drafts/{draft['id']}")
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json()["revision"], draft["revision"])

    def test_cross_draft_references_are_rejected_before_mutation(self):
        first = self.create_default_draft()
        second = self.create_default_draft()
        payload = self.snapshot_payload(first, "Cross-draft reference")
        payload["rounds"][0]["id"] = second["rounds"][0]["id"]

        rejected = self.client.put(f"/api/drafts/{first['id']}/snapshot", json=payload)

        self.assertEqual(rejected.status_code, 400, rejected.text)
        unchanged = self.client.get(f"/api/drafts/{first['id']}").json()
        self.assertEqual(unchanged["title"], first["title"])
        self.assertEqual(unchanged["revision"], first["revision"])

    def test_round_structure_round_trip(self):
        draft = self.create_default_draft()
        payload = self.snapshot_payload(draft, "Structured draft")
        payload["rounds"][0].update({"turn_type": "build", "prompt": "Build the base"})
        payload["rounds"].extend([
            {
                "turn_type": "add",
                "prompt": "Add the first feature",
                "scoring_points": [{
                    "point_id": "add-01",
                    "category": "new",
                    "operation": "Use the new control",
                    "expected_result": "The new behavior is visible",
                }],
            },
            {
                "turn_type": "modify",
                "prompt": "Modify the feature",
                "scoring_points": [],
            },
        ])
        first = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        first_snapshot = first.json()
        original_ids = [round_item["id"] for round_item in first_snapshot["rounds"]]

        moved_payload = self.snapshot_payload(first_snapshot, "Structured draft")
        moved_payload["rounds"] = [
            moved_payload["rounds"][1],
            moved_payload["rounds"][0],
            moved_payload["rounds"][2],
        ]
        duplicated = {
            **moved_payload["rounds"][0],
            "id": None,
            "scoring_points": [{**point, "id": None} for point in moved_payload["rounds"][0]["scoring_points"]],
        }
        moved_payload["rounds"].insert(1, duplicated)
        second = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=moved_payload)
        self.assertEqual(second.status_code, 200, second.text)
        second_snapshot = second.json()
        self.assertEqual(
            [round_item["id"] for round_item in second_snapshot["rounds"] if round_item["id"] in original_ids],
            [original_ids[1], original_ids[0], original_ids[2]],
        )
        self.assertNotIn(second_snapshot["rounds"][1]["id"], original_ids)
        self.assertEqual(second_snapshot["rounds"][1]["prompt"], "Add the first feature")
        self.assertNotEqual(
            second_snapshot["rounds"][1]["scoring_points"][0]["id"],
            second_snapshot["rounds"][0]["scoring_points"][0]["id"],
        )

        async def stored_positions():
            async with self.sessions() as session:
                rounds = (await session.execute(
                    DraftRound.__table__.select()
                    .where(DraftRound.draft_id == draft["id"])
                    .order_by(DraftRound.position)
                )).mappings().all()
                points = (await session.execute(
                    DraftScoringPoint.__table__.select()
                    .order_by(DraftScoringPoint.round_id, DraftScoringPoint.position)
                )).mappings().all()
                return [row["position"] for row in rounds], points

        round_positions, point_rows = asyncio.run(stored_positions())
        self.assertEqual(round_positions, list(range(len(second_snapshot["rounds"]))))
        self.assertEqual(
            [row["position"] for row in point_rows if row["round_id"] == second_snapshot["rounds"][0]["id"]],
            [0],
        )

    def test_scoring_point_round_trip_preserves_author_text(self):
        draft = self.create_default_draft()
        exact_text = "  \u591a\u884c\nresult: <keep>& punctuation!  "
        payload = self.snapshot_payload(draft, "Precision draft")
        payload["rounds"][0]["prompt"] = "Describe the exact result"
        payload["rounds"][0]["scoring_points"] = [{
            "point_id": " first-id ",
            "category": "absence",
            "operation": exact_text,
            "expected_result": exact_text,
        }, {
            "point_id": "last-id",
            "category": "regression",
            "operation": "",
            "expected_result": "",
        }]
        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        reopened = self.client.get(f"/api/drafts/{draft['id']}")
        self.assertEqual(reopened.status_code, 200, reopened.text)
        points = reopened.json()["rounds"][0]["scoring_points"]
        self.assertEqual(points[0]["point_id"], " first-id ")
        self.assertEqual(points[0]["operation"], exact_text)
        self.assertEqual(points[0]["expected_result"], exact_text)
        self.assertEqual(points[1]["category"], "regression")
        self.assertEqual(points[1]["operation"], "")
        self.assertEqual(points[1]["expected_result"], "")

    def test_round_and_scoring_point_controls_are_exposed_without_drag_only_ui(self):
        source = (REPOSITORY_ROOT / "arena_authoring" / "static" / "app.js").read_text(encoding="utf-8")
        for name in [
            "insertRound",
            "moveRound",
            "duplicateRound",
            "deleteRound",
            "addScoringPoint",
            "deleteScoringPoint",
            "renderRoundRail",
            "renderRoundEditor",
            "renderScoringPoints",
        ]:
            self.assertIn(f"function {name}", source)
        self.assertNotIn("dragstart", source)

    @staticmethod
    def validation_document(round_count: int = 5) -> dict:
        rounds = []
        for index in range(round_count):
            operation = f"operate {index}"
            expected = f"result {index}"
            rounds.append({
                "turn_type": "remove" if index == round_count - 1 else "build",
                "prompt": f"Please {operation} and confirm {expected}.",
                "scoring_points": [{
                    "point_id": f"point-{index}",
                    "category": "absence" if index == round_count - 1 else "new",
                    "operation": operation,
                    "expected_result": expected,
                }],
            })
        return {"title": "Validation draft", "rounds": rounds}

    def test_validation_is_deterministic_located_and_non_mutating(self):
        document = self.validation_document(round_count=4)
        document["rounds"][0].update({"turn_type": "unknown", "prompt": ""})
        document["rounds"][0]["scoring_points"] = [{
            "point_id": "duplicate",
            "category": "absence",
            "operation": "missing from prompt",
            "expected_result": "",
        }]
        document["rounds"][1]["scoring_points"][0]["point_id"] = "duplicate"
        submitted = copy.deepcopy(document)

        first = self.client.post("/api/drafts/validate", json=document)
        second = self.client.post("/api/drafts/validate", json=document)

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(document, submitted)
        codes = [issue["code"] for issue in first.json()]
        self.assertEqual(
            codes,
            sorted(codes, key=lambda code: codes.index(code)),
        )
        self.assertTrue({
            "round_count", "turn_type", "missing_prompt", "missing_expected_result",
            "duplicate_point_id", "prompt_absent", "absence_requires_remove",
        }.issubset(codes))
        duplicate = next(issue for issue in first.json() if issue["code"] == "duplicate_point_id")
        self.assertEqual(len(duplicate["locations"]), 2)
        self.assertEqual(duplicate["field"], "point_id")

    def test_absence_category_allows_modify_and_remove_only(self):
        for turn_type, expected_error in (
            ("modify", False),
            ("remove", False),
            ("build", True),
            ("add", True),
        ):
            with self.subTest(turn_type=turn_type):
                document = self.validation_document()
                document["rounds"][-1]["turn_type"] = turn_type

                validation = self.client.post("/api/drafts/validate", json=document)

                self.assertEqual(validation.status_code, 200, validation.text)
                self.assertEqual(
                    "absence_requires_remove" in [issue["code"] for issue in validation.json()],
                    expected_error,
                )

    def test_invalid_category_is_located_and_never_ready(self):
        document = self.validation_document()
        document["rounds"][2]["scoring_points"][0]["category"] = "unknown"

        validation = self.client.post("/api/drafts/validate", json=document)
        self.assertEqual(validation.status_code, 200, validation.text)
        invalid = [issue for issue in validation.json() if issue["code"] == "invalid_category"]
        self.assertEqual(len(invalid), 1)
        self.assertEqual(invalid[0]["field"], "category")
        self.assertEqual(invalid[0]["round_position"], 3)
        self.assertEqual(invalid[0]["scoring_point_position"], 1)

        draft = self.create_default_draft()
        persisted = {**document, "base_revision": draft["revision"]}
        persisted["rounds"][0]["id"] = draft["rounds"][0]["id"]
        rejected = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=persisted)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        reopened = self.client.get(f"/api/drafts/{draft['id']}").json()
        self.assertEqual(reopened["revision"], draft["revision"])
        self.assertNotEqual(reopened["validation_status"], "ready")

    def test_advisory_category_null_blank_and_omitted_are_located(self):
        for label, value in (("null", None), ("blank", ""), ("omitted", None)):
            with self.subTest(category=label):
                document = self.validation_document()
                point = document["rounds"][2]["scoring_points"][0]
                if label == "omitted":
                    del point["category"]
                else:
                    point["category"] = value

                response = self.client.post("/api/drafts/validate", json=document)

                self.assertEqual(response.status_code, 200, response.text)
                issues = [issue for issue in response.json() if issue["code"] == "invalid_category"]
                self.assertEqual(len(issues), 1)
                self.assertEqual(issues[0]["field"], "category")
                self.assertEqual(issues[0]["round_position"], 3)
                self.assertEqual(issues[0]["scoring_point_position"], 1)

        draft = self.create_default_draft()
        invalid_snapshot = self.validation_document()
        invalid_snapshot["base_revision"] = draft["revision"]
        invalid_snapshot["rounds"][0]["id"] = draft["rounds"][0]["id"]
        invalid_snapshot["rounds"][0]["scoring_points"][0]["category"] = "unknown"
        before_history = self.client.get(f"/api/drafts/{draft['id']}/history").json()

        rejected = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=invalid_snapshot)

        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.client.get(f"/api/drafts/{draft['id']}").json()["revision"], draft["revision"])
        self.assertEqual(self.client.get(f"/api/drafts/{draft['id']}/history").json(), before_history)

    def test_round_count_boundaries_are_advisory(self):
        for count, expected_issue in ((4, True), (5, False), (12, False), (13, True)):
            document = self.validation_document(round_count=count)
            validation = self.client.post("/api/drafts/validate", json=document)
            self.assertEqual(validation.status_code, 200, validation.text)
            self.assertEqual(
                "round_count" in [issue["code"] for issue in validation.json()],
                expected_issue,
            )

            draft = self.create_default_draft()
            payload = {**document, "base_revision": draft["revision"]}
            payload["rounds"][0]["id"] = draft["rounds"][0]["id"]
            saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
            self.assertEqual(saved.status_code, 200, saved.text)

    def test_rubric_prompt_normalization_precision(self):
        document = self.validation_document()
        document["rounds"][0]["prompt"] = "Use FULLWIDTH ＡＢＣ and review   visible   result."
        document["rounds"][0]["scoring_points"][0]["operation"] = "fullwidth abc"
        document["rounds"][0]["scoring_points"][0]["expected_result"] = "VISIBLE result"
        equivalent = self.client.post("/api/drafts/validate", json=document)
        self.assertEqual(equivalent.status_code, 200, equivalent.text)
        self.assertNotIn("prompt_absent", [issue["code"] for issue in equivalent.json()])

        document["rounds"][0]["scoring_points"][0]["expected_result"] = "genuinely absent"
        absent = self.client.post("/api/drafts/validate", json=document)
        self.assertEqual(absent.status_code, 200, absent.text)
        issue = next(issue for issue in absent.json() if issue["code"] == "prompt_absent")
        self.assertEqual(issue["field"], "expected_result")
        self.assertEqual(issue["round_position"], 1)

    def test_prompt_absent_is_a_warning_and_draft_stays_ready(self):
        document = self.validation_document()
        document["rounds"][0]["scoring_points"][0]["expected_result"] = "genuinely absent"

        validation = self.client.post("/api/drafts/validate", json=document)

        self.assertEqual(validation.status_code, 200, validation.text)
        self.assertEqual([issue["code"] for issue in validation.json()], ["prompt_absent"])
        self.assertEqual(validation.json()[0]["severity"], "warning")

        draft = self.create_default_draft()
        payload = {**document, "base_revision": draft["revision"]}
        payload["rounds"][0]["id"] = draft["rounds"][0]["id"]
        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)

        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["validation_status"], "ready")
        self.assertEqual(
            [(issue["code"], issue["severity"]) for issue in saved.json()["issues"]],
            [("prompt_absent", "warning")],
        )

    def test_blocking_issue_keeps_draft_incomplete(self):
        document = self.validation_document()
        document["rounds"][1]["scoring_points"][0]["operation"] = ""

        validation = self.client.post("/api/drafts/validate", json=document)

        self.assertEqual(validation.status_code, 200, validation.text)
        blocking = [issue for issue in validation.json() if issue["code"] == "missing_operation"]
        self.assertEqual(len(blocking), 1)
        self.assertEqual(blocking[0]["severity"], "error")

        draft = self.create_default_draft()
        payload = {**document, "base_revision": draft["revision"]}
        payload["rounds"][0]["id"] = draft["rounds"][0]["id"]
        saved = self.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)

        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["validation_status"], "incomplete")

    def test_specless_edge_probe_matrix_01_through_19(self):
        expected = (
            ("PROBE-01", "AUTH-01", "idempotency"),
            ("PROBE-02", "AUTH-01", "concurrency"),
            ("PROBE-03", "AUTH-02", "adjacency"),
            ("PROBE-04", "AUTH-02", "empty"),
            ("PROBE-05", "AUTH-02", "ordering"),
            ("PROBE-06", "AUTH-02", "idempotency"),
            ("PROBE-07", "AUTH-02", "concurrency"),
            ("PROBE-08", "AUTH-03", "idempotency"),
            ("PROBE-09", "AUTH-03", "concurrency"),
            ("PROBE-10", "AUTH-04", "boundary"),
            ("PROBE-11", "AUTH-04", "adjacency"),
            ("PROBE-12", "AUTH-04", "empty"),
            ("PROBE-13", "AUTH-04", "ordering"),
            ("PROBE-14", "AUTH-04", "precision"),
            ("PROBE-15", "AUTH-05", "idempotency"),
            ("PROBE-16", "AUTH-05", "concurrency"),
            ("PROBE-17", "AUTH-06", "boundary"),
            ("PROBE-18", "AUTH-06", "precision"),
            ("PROBE-19", "AUTH-07", "unclassified"),
        )

        def assert_contract(probes):
            self.assertEqual([entry[:3] for entry in probes], list(expected))
            self.assertTrue(all(callable(entry[3]) for entry in probes))

        placeholder = lambda _: {"result": "pass"}
        with self.assertRaises(AssertionError):
            assert_contract(())
        with self.assertRaises(AssertionError):
            assert_contract([(expected[0][0], expected[0][1], expected[0][2], placeholder)] * 19)
        with self.assertRaises(AssertionError):
            assert_contract([*[(probe_id, requirement, edge, placeholder) for probe_id, requirement, edge in expected], ("PROBE-20", "AUTH-07", "extra", placeholder)])
        with self.assertRaises(AssertionError):
            assert_contract([*[(probe_id, requirement, edge, placeholder) for probe_id, requirement, edge in expected[:-1]], (*expected[-1], "not-callable")])

        assert_contract(SPECLESS_EDGE_PROBES)
        completed = []
        for probe_id, requirement_id, edge_kind, predicate in SPECLESS_EDGE_PROBES:
            evidence = predicate(self)
            self.assertEqual(evidence["result"], "pass")
            completed.append((probe_id, requirement_id, edge_kind, evidence))
        self.assertEqual([entry[0] for entry in completed], [entry[0] for entry in expected])
        self.assertEqual(completed[-1][3]["classification"], "controlled-sentinel; human-needed; non-exhaustive")


def _probe_result(**evidence):
    return {"result": "pass", **evidence}


def _probe_child_counts(case: TaskAuthoringTests, draft_id: str) -> tuple[int, int]:
    async def counts():
        async with case.sessions() as session:
            rounds = (await session.execute(
                DraftRound.__table__.select().where(DraftRound.draft_id == draft_id)
            )).mappings().all()
            points = (await session.execute(
                DraftScoringPoint.__table__.select().where(
                    DraftScoringPoint.round_id.in_([row["id"] for row in rounds])
                )
            )).mappings().all()
            return len(rounds), len(points)

    return asyncio.run(counts())


def _probe_01(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    history_before = case.client.get(f"/api/drafts/{draft['id']}/history").json()
    listed = [case.client.get("/api/drafts").json() for _ in range(2)]
    reopened = [case.client.get(f"/api/drafts/{draft['id']}").json() for _ in range(2)]
    case.assertEqual(listed[0], listed[1])
    case.assertEqual(reopened[0], reopened[1])
    case.assertEqual(case.client.get(f"/api/drafts/{draft['id']}/history").json(), history_before)
    return _probe_result(draft_id=draft["id"])


def _probe_02(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    winner = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(draft, "winner"))
    loser = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(draft, "loser"))
    case.assertEqual(winner.status_code, 200, winner.text)
    case.assertEqual(loser.status_code, 409, loser.text)
    case.assertEqual(case.client.get(f"/api/drafts/{draft['id']}").json()["title"], "winner")
    return _probe_result(winner="winner")


def _probe_03(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "adjacent rounds")
    payload["rounds"].extend([
        {"turn_type": "add", "prompt": "before", "scoring_points": []},
        {"turn_type": "modify", "prompt": "after", "scoring_points": []},
    ])
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    original_ids = [item["id"] for item in saved["rounds"]]
    changed = case.snapshot_payload(saved, "adjacent rounds")
    duplicate = {**changed["rounds"][1], "id": None, "scoring_points": []}
    changed["rounds"].insert(2, duplicate)
    reopened = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=changed).json()
    case.assertEqual([item["id"] for item in reopened["rounds"] if item["id"] in original_ids], original_ids)
    return _probe_result(unaffected_ids=original_ids)


def _probe_04(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    round_item = case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"]
    case.assertEqual(round_item, [{"id": draft["rounds"][0]["id"], "turn_type": "build", "prompt": "", "scoring_points": []}])
    return _probe_result(round_count=1)


def _probe_05(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "ordered rounds")
    payload["rounds"].extend([
        {"turn_type": "add", "prompt": "second", "scoring_points": []},
        {"turn_type": "remove", "prompt": "third", "scoring_points": []},
    ])
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    reopened = case.client.get(f"/api/drafts/{draft['id']}").json()
    case.assertEqual([item["prompt"] for item in reopened["rounds"]], ["", "second", "third"])
    case.assertEqual([item["id"] for item in reopened["rounds"]], [item["id"] for item in saved["rounds"]])
    return _probe_result(order=[item["id"] for item in reopened["rounds"]])


def _probe_06(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    first = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(draft, "stable"))
    case.assertEqual(first.status_code, 200, first.text)
    before_counts = _probe_child_counts(case, draft["id"])
    second = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(first.json(), "stable"))
    case.assertEqual(second.status_code, 200, second.text)
    case.assertEqual(_probe_child_counts(case, draft["id"]), before_counts)
    return _probe_result(rows=before_counts)


def _probe_07(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    winner_payload = case.snapshot_payload(draft, "ordered winner")
    winner_payload["rounds"].append({"turn_type": "add", "prompt": "winner second", "scoring_points": []})
    winner = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=winner_payload)
    stale_payload = case.snapshot_payload(draft, "stale reorder")
    stale_payload["rounds"] = list(reversed(stale_payload["rounds"]))
    stale = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=stale_payload)
    case.assertEqual(stale.status_code, 409, stale.text)
    case.assertEqual(case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"], winner.json()["rounds"])
    return _probe_result(winner_revision=winner.json()["revision"])


def _probe_08(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    changed = case.snapshot_payload(draft, "structural")
    changed["rounds"].append({"turn_type": "add", "prompt": "new round", "scoring_points": []})
    first = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=changed)
    case.assertEqual(first.status_code, 200, first.text)
    before_counts = _probe_child_counts(case, draft["id"])
    repeated = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(first.json(), "structural"))
    case.assertEqual(repeated.status_code, 200, repeated.text)
    case.assertEqual(_probe_child_counts(case, draft["id"]), before_counts)
    return _probe_result(rows=before_counts)


def _probe_09(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    winner_payload = case.snapshot_payload(draft, "structural winner")
    winner_payload["rounds"].append({"turn_type": "modify", "prompt": "winner branch", "scoring_points": []})
    winner = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=winner_payload)
    loser_payload = case.snapshot_payload(draft, "structural loser")
    loser_payload["rounds"].append({"turn_type": "remove", "prompt": "loser branch", "scoring_points": []})
    loser = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=loser_payload)
    case.assertEqual(loser.status_code, 409, loser.text)
    case.assertEqual(case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"], winner.json()["rounds"])
    return _probe_result(winner_tree=[item["id"] for item in winner.json()["rounds"]])


def _point(point_id: str, operation: str, expected_result: str, category: str = "new") -> dict:
    return {"point_id": point_id, "category": category, "operation": operation, "expected_result": expected_result}


def _probe_10(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "scoring bounds")
    payload["rounds"][0]["scoring_points"] = [_point("first", "first operation", "first result"), _point("last", "last operation", "last result")]
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    reopened = case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"][0]["scoring_points"]
    case.assertEqual(reopened, saved["rounds"][0]["scoring_points"])
    return _probe_result(first=reopened[0]["id"], last=reopened[-1]["id"])


def _probe_11(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "scoring neighbors")
    payload["rounds"][0]["scoring_points"] = [_point("first", "a", "a"), _point("middle", "b", "b"), _point("last", "c", "c")]
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    stable_ids = [saved["rounds"][0]["scoring_points"][index]["id"] for index in (0, 2)]
    changed = case.snapshot_payload(saved, "scoring neighbors")
    del changed["rounds"][0]["scoring_points"][1]
    reopened = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=changed).json()["rounds"][0]["scoring_points"]
    case.assertEqual([point["id"] for point in reopened], stable_ids)
    return _probe_result(unaffected_ids=stable_ids)


def _probe_12(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    reopened = case.client.get(f"/api/drafts/{draft['id']}").json()
    case.assertEqual(reopened["rounds"][0]["scoring_points"], [])
    case.assertEqual(reopened["validation_status"], "incomplete")
    case.assertTrue(reopened["issues"])
    return _probe_result(validation=reopened["validation_status"])


def _probe_13(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "scoring order")
    payload["rounds"][0]["scoring_points"] = [_point("one", "a", "a"), _point("two", "b", "b"), _point("three", "c", "c")]
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    reopened = case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"][0]["scoring_points"]
    case.assertEqual([point["point_id"] for point in reopened], ["one", "two", "three"])
    case.assertEqual([point["id"] for point in reopened], [point["id"] for point in saved["rounds"][0]["scoring_points"]])
    return _probe_result(order=[point["id"] for point in reopened])


def _probe_14(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    exact = "  Unicode 多行\\n<keep>& punctuation!  "
    payload = case.snapshot_payload(draft, exact)
    payload["rounds"][0].update({"prompt": exact, "scoring_points": [_point(" id ", exact, exact)]})
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload)
    case.assertEqual(saved.status_code, 200, saved.text)
    reopened = case.client.get(f"/api/drafts/{draft['id']}").json()
    case.assertEqual(reopened["title"], exact)
    case.assertEqual(reopened["rounds"][0]["prompt"], exact)
    case.assertEqual(reopened["rounds"][0]["scoring_points"][0]["operation"], exact)
    return _probe_result(exact_text=exact)


def _probe_15(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    payload = case.snapshot_payload(draft, "category stable")
    payload["rounds"][0]["scoring_points"] = [_point("category", "operate", "result", "absence")]
    first = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=payload).json()
    before_counts = _probe_child_counts(case, draft["id"])
    second = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=case.snapshot_payload(first, "category stable")).json()
    case.assertEqual(_probe_child_counts(case, draft["id"]), before_counts)
    case.assertEqual(second["rounds"][0]["scoring_points"][0], first["rounds"][0]["scoring_points"][0])
    return _probe_result(point_id=second["rounds"][0]["scoring_points"][0]["id"])


def _probe_16(case: TaskAuthoringTests):
    draft = case.create_default_draft()
    winner = case.snapshot_payload(draft, "category winner")
    winner["rounds"][0]["scoring_points"] = [_point("category", "operate", "result", "absence")]
    saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=winner)
    stale = case.snapshot_payload(draft, "category loser")
    stale["rounds"][0]["scoring_points"] = [_point("category", "operate", "result", "regression")]
    rejected = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=stale)
    case.assertEqual(rejected.status_code, 409, rejected.text)
    case.assertEqual(case.client.get(f"/api/drafts/{draft['id']}").json()["rounds"], saved.json()["rounds"])
    return _probe_result(winner_category="absence")


def _probe_17(case: TaskAuthoringTests):
    outcomes = {}
    for count, expected_issue in ((4, True), (5, False), (12, False), (13, True)):
        document = case.validation_document(count)
        issues = case.client.post("/api/drafts/validate", json=document).json()
        case.assertEqual("round_count" in [issue["code"] for issue in issues], expected_issue)
        draft = case.create_default_draft()
        document["base_revision"] = draft["revision"]
        document["rounds"][0]["id"] = draft["rounds"][0]["id"]
        saved = case.client.put(f"/api/drafts/{draft['id']}/snapshot", json=document)
        case.assertEqual(saved.status_code, 200, saved.text)
        outcomes[count] = saved.json()["round_count"]
    return _probe_result(round_counts=outcomes)


def _probe_18(case: TaskAuthoringTests):
    document = case.validation_document()
    original = "Use FULLWIDTH ＡＢＣ and review   visible   result."
    document["rounds"][0]["prompt"] = original
    document["rounds"][0]["scoring_points"][0].update({"operation": "fullwidth abc", "expected_result": "VISIBLE result"})
    equivalent = case.client.post("/api/drafts/validate", json=document).json()
    case.assertNotIn("prompt_absent", [issue["code"] for issue in equivalent])
    document["rounds"][0]["scoring_points"][0]["expected_result"] = "genuinely absent"
    absent = case.client.post("/api/drafts/validate", json=document).json()
    case.assertIn("prompt_absent", [issue["code"] for issue in absent])
    return _probe_result(authored_prompt=original)


def _probe_19(case: TaskAuthoringTests):
    temporary_directory = Path(case.temporary_directory.name)
    case.assertEqual(case.before_hashes, _controlled_source_hashes(temporary_directory))
    case.assertEqual(case.client.get("/api/drafts").status_code, 200)
    case.assertEqual(TestClient(preview_app).get("/api/drafts").status_code, 404)
    for path in (
        REPOSITORY_ROOT / "arena_authoring" / "static" / "app.js",
        REPOSITORY_ROOT / "arena_authoring" / "services" / "task_authoring.py",
        REPOSITORY_ROOT / "arena_authoring" / "routers" / "authoring_router.py",
    ):
        case.assertTrue(path.is_file())
    return _probe_result(classification="controlled-sentinel; human-needed; non-exhaustive")


SPECLESS_EDGE_PROBES = (
    ("PROBE-01", "AUTH-01", "idempotency", _probe_01),
    ("PROBE-02", "AUTH-01", "concurrency", _probe_02),
    ("PROBE-03", "AUTH-02", "adjacency", _probe_03),
    ("PROBE-04", "AUTH-02", "empty", _probe_04),
    ("PROBE-05", "AUTH-02", "ordering", _probe_05),
    ("PROBE-06", "AUTH-02", "idempotency", _probe_06),
    ("PROBE-07", "AUTH-02", "concurrency", _probe_07),
    ("PROBE-08", "AUTH-03", "idempotency", _probe_08),
    ("PROBE-09", "AUTH-03", "concurrency", _probe_09),
    ("PROBE-10", "AUTH-04", "boundary", _probe_10),
    ("PROBE-11", "AUTH-04", "adjacency", _probe_11),
    ("PROBE-12", "AUTH-04", "empty", _probe_12),
    ("PROBE-13", "AUTH-04", "ordering", _probe_13),
    ("PROBE-14", "AUTH-04", "precision", _probe_14),
    ("PROBE-15", "AUTH-05", "idempotency", _probe_15),
    ("PROBE-16", "AUTH-05", "concurrency", _probe_16),
    ("PROBE-17", "AUTH-06", "boundary", _probe_17),
    ("PROBE-18", "AUTH-06", "precision", _probe_18),
    ("PROBE-19", "AUTH-07", "unclassified", _probe_19),
)


if __name__ == "__main__":
    unittest.main()
