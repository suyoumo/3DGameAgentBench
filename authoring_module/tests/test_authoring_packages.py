import json
import time
import zipfile
from pathlib import Path

from tests.test_authoring_execution import _AuthoringExecutionFixture
from arena_authoring.services import authoring_packages


class AuthoringTaskPackageRoundTripTests(_AuthoringExecutionFixture):
    def test_package_session_continuity_marks_reconstructed_fallback(self):
        marker = {
            "type": "arena_session_continuity",
            "mode": "session_reconstructed",
            "session_id": "new-session",
            "previous_session_id": "old-session",
            "reason": "acp_session_load_failed",
        }

        continuity = authoring_packages._session_continuity([
            json.dumps(marker),
        ])

        self.assertEqual(continuity["final"], {
            "mode": "session_reconstructed",
            "session_id": "new-session",
            "previous_session_id": "old-session",
            "reason": "acp_session_load_failed",
        })

    def _run_first_round(self):
        draft, lane_set = self.ready_lane()
        lane = lane_set["lanes"][0]
        started = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane['id']}/rounds/1/attempts",
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(started.status_code, 202, started.text)
        terminal = self.wait_for_lane_status(draft, lane_set, lane["id"])
        self.assertEqual(terminal["status"], "succeeded")
        return draft, lane_set, lane, started.json()["attempt_id"], terminal

    def test_complete_attempt_writes_durable_input_and_jsonl_log(self):
        draft, lane_set, lane, attempt_id, _terminal = self._run_first_round()
        log_path = (
            self.root / "sandbox" / "authoring-lanes" / lane_set["id"]
            / "lane-1" / "logs" / f"attempt-{attempt_id}.jsonl"
        )
        self.assertTrue(log_path.is_file())
        first = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(first["type"], "arena_user_message")
        self.assertEqual(first["role"], "user")
        self.assertIn("ROUND-ONE-EXACT-PROMPT", first["content"])

    def test_two_builds_from_one_lane_set_import_together(self):
        draft, lane_set = self.ready_lanes()
        first_lane = lane_set["lanes"][0]
        started = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{first_lane['id']}/rounds/1/attempts",
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(started.status_code, 202, started.text)
        self.assertEqual(self.wait_for_lane_status(draft, lane_set, first_lane["id"])["status"], "succeeded")

        exported = self.client.post(f"/api/drafts/{draft['id']}/task-package/export")
        self.assertEqual(exported.status_code, 201, exported.text)
        self.assertEqual(exported.json()["build_count"], 2)
        imported = self.client.post(
            "/api/drafts/task-packages/import/folder",
            json={"folder_path": exported.json()["folder_path"]},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        history = self.client.get(f"/api/drafts/{imported.json()['draft_id']}/lane-set-history")
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(len(history.json()), 1)
        self.assertEqual([lane["ordinal"] for lane in history.json()[0]["lanes"]], [1, 2])
        execution = self.client.get(
            f"/api/drafts/{imported.json()['draft_id']}/lane-sets/{history.json()[0]['id']}/execution"
        )
        self.assertEqual(execution.status_code, 200, execution.text)
        self.assertEqual(len(execution.json()["lanes"]), 2)
        self.assertEqual([len(lane["checkpoints"]) for lane in execution.json()["lanes"]], [1, 0])

    def test_folder_and_zip_package_round_trip_restore_build_checkpoint_and_history(self):
        draft, lane_set, lane, attempt_id, terminal = self._run_first_round()
        checkpoint = terminal["checkpoints"][0]
        point = draft["rounds"][0]["scoring_points"][0]
        reviewed = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/review/cells/"
            f"{lane['id']}/1/{checkpoint['id']}/{point['id']}/original_round",
            json={
                "reviewer_display_name": "Package reviewer",
                "verdict": "pass",
                "note": "survives package round trip",
                "expected_generation": 0,
            },
        )
        self.assertEqual(reviewed.status_code, 201, reviewed.text)
        exported = self.client.post(f"/api/drafts/{draft['id']}/task-package/export")
        self.assertEqual(exported.status_code, 201, exported.text)
        package = exported.json()
        self.assertEqual(package["build_count"], 1)
        self.assertEqual(package["checkpoint_count"], 1)
        folder = Path(package["folder_path"])
        self.assertTrue((folder / "task.json").is_file())
        self.assertTrue((folder / "rounds-and-scoring.json").is_file())
        self.assertTrue((folder / "assets" / "manifest.json").is_file())
        build = next((folder / "builds").iterdir())
        self.assertTrue((build / "build.json").is_file())
        self.assertTrue((build / "token-usage.json").is_file())
        self.assertTrue((build / "conversations" / "round-01" / "attempt-01.json").is_file())
        self.assertTrue((build / "logs" / "round-01" / "attempt-01.jsonl").is_file())
        self.assertTrue((build / "checkpoints" / "cp1" / "index.html").is_file())

        downloaded = self.client.get(
            f"/api/drafts/{draft['id']}/task-package/{package['package_id']}/download"
        )
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        archive = self.root / "download.zip"
        archive.write_bytes(downloaded.content)
        with zipfile.ZipFile(archive) as opened:
            self.assertIn("package.json", opened.namelist())
            self.assertIn("manifest.json", opened.namelist())

        imported = self.client.post(
            "/api/drafts/task-packages/import/folder",
            json={"folder_path": str(folder)},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        imported_task = imported.json()
        self.assertNotEqual(imported_task["draft_id"], draft["id"])
        self.assertEqual(imported_task["build_count"], 1)
        self.assertEqual(imported_task["checkpoint_count"], 1)
        imported_draft = self.client.get(f"/api/drafts/{imported_task['draft_id']}")
        self.assertEqual(imported_draft.status_code, 200, imported_draft.text)
        self.assertTrue(imported_draft.json()["title"].endswith("（导入）"))
        history = self.client.get(
            f"/api/drafts/{imported_task['draft_id']}/lane-set-history"
        )
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(len(history.json()), 1)
        restored_set = history.json()[0]
        execution = self.client.get(
            f"/api/drafts/{imported_task['draft_id']}/lane-sets/{restored_set['id']}/execution"
        )
        self.assertEqual(execution.status_code, 200, execution.text)
        restored_lane = execution.json()["lanes"][0]
        self.assertEqual(len(restored_lane["attempts"]), 1)
        self.assertEqual(len(restored_lane["checkpoints"]), 1)
        self.assertTrue(restored_lane["checkpoints"][0]["preview_url"])
        restored_review = self.client.get(
            f"/api/drafts/{imported_task['draft_id']}/lane-sets/{restored_set['id']}/review?"
            f"lane_id={restored_set['lanes'][0]['id']}&round_position=1&"
            f"checkpoint_id={restored_lane['checkpoints'][0]['id']}"
        )
        self.assertEqual(restored_review.status_code, 200, restored_review.text)
        restored_cells = restored_review.json()["ordinary_rows"][0]["cells"]
        self.assertEqual(restored_cells[0]["cell"]["latest_revision"]["verdict"], "pass")
        self.assertEqual(restored_cells[0]["cell"]["latest_revision"]["note"], "survives package round trip")

        imported_zip = self.client.post(
            "/api/drafts/task-packages/import/zip",
            content=downloaded.content,
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(imported_zip.status_code, 201, imported_zip.text)
        self.assertNotEqual(imported_zip.json()["draft_id"], imported_task["draft_id"])
