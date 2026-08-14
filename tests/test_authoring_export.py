import asyncio
from unittest.mock import patch

from tests.test_authoring_review import AuthoringRegressionChecklistTests


class AuthoringExportTracerTests(AuthoringRegressionChecklistTests):
    def _export_path(self, suffix: str = "") -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/export{suffix}"
        )

    def _save_complete_review(self) -> None:
        original = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "original_round"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "original review",
            "expected_generation": 0,
        })
        ordinary = self.client.post(self._cell_path(2, self.final_checkpoint_id, self.final_point_id, "original_round"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "final round review",
            "expected_generation": 0,
        })
        regression = self.client.post(self._cell_path(2, self.final_checkpoint_id, self.point_id, "final_regression"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "final regression review",
            "expected_generation": 0,
        })
        self.assertEqual(original.status_code, 201, original.text)
        self.assertEqual(ordinary.status_code, 201, ordinary.text)
        self.assertEqual(regression.status_code, 201, regression.text)

    def test_complete_one_lane_preflights_freezes_and_reloads_same_version(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self.client.post(self._export_path("/preflight"), json={
                "selected_lane_ids": [self.lane_id],
            })
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertEqual(preflight.json()["state"], "ready_to_freeze")
        fingerprint = preflight.json()["source_fingerprint_sha256"]

        frozen = self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": [self.lane_id],
            "expected_source_fingerprint": fingerprint,
        })
        self.assertEqual(frozen.status_code, 201, frozen.text)
        self.assertEqual(frozen.json()["state"], "frozen")

        reopened = self.client.get(self._export_path(f"/{frozen.json()['id']}"))
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["id"], frozen.json()["id"])
        self.assertEqual(reopened.json()["source_fingerprint_sha256"], fingerprint)
