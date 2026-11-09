from pathlib import Path

from app.config import browser_launch_args
from app.services.score_statistics import score_tracks, summarize_round_scores


def test_checkpoint_report_displays_three_tracks_bounds_and_missing_final():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=browser_launch_args())
        try:
            page = browser.new_page()
            page.set_content('<h2 id="trajectory-title"></h2><p id="trajectory-status"></p>'
                             '<div id="trajectory-report"></div><button id="trajectory-refresh"></button>')
            page.add_script_tag(content="const API=''; const currentTaskId='task'; "
                                "function esc(x){return String(x).replaceAll('&','&amp;').replaceAll('<','&lt;');} "
                                "function showResults(id){window.openedTask=id;}")
            page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / 'app/static/trajectory_eval.js'))
            tracks = score_tracks([
                {"criterion_id": "P", "rubric_track": "public", "verdict": "PASS", "weight": 1,
                 "processing_completed": True, "judgments_completed": True},
                {"criterion_id": "H", "rubric_track": "hidden", "verdict": "UNKNOWN", "weight": 1,
                 "processing_completed": True, "judgments_completed": True}])
            summary = summarize_round_scores([{"checkpoint": 1, "score_tracks": tracks}], 2)
            data = {**summary, "scoring_protocol": "rubric_cp_v1", "title": "Two CPs", "judge_harness": "Astra",
                    "complete": False, "finished": False, "trajectory": None, "final": None,
                    "rounds": [{"round": 1, "checkpoint": 1, "status": "completed", "score_tracks": tracks,
                                "score": None, "coverage": .5, "task_id": "task",
                                "counts": {"passed": 1, "failed": 0, "unknown": 1}},
                               {"round": 2, "checkpoint": 2, "status": "missing", "score_tracks": None,
                                "score": None, "coverage": 0, "counts": {"passed": 0, "failed": 0, "unknown": 0}}]}
            page.evaluate('(data) => loadTrajectory(data)', data)
            text = page.locator('#trajectory-report').inner_text()
            assert 'Public + Hidden' in text and '末轮 CP2' in text
            assert 'UNKNOWN' in text and '50.0%–100.0%（非精确分数）' in text
            assert '缺少本轮结果' in text
            assert 'UNKNOWN 保留在分母中' in text
            assert 'UNKNOWN 不进入已判定分母' not in text
            page.get_by_role('button', name='查看 cp1 详情').click()
            assert page.evaluate('window.openedTask') == 'task'
            data.update(final_checkpoint=None, final_checkpoint_declared=False, finished=True)
            page.evaluate('(data) => loadTrajectory(data)', data)
            assert '末轮未声明' in page.locator('#trajectory-report').inner_text()
            assert '部分 CP 缺少精确分数或末轮声明' in page.locator('#trajectory-status').inner_text()
            # Empty hidden is N/A, not a 0% penalty; an unfinished settled parent
            # keeps its zero interval but must not look like a completed score.
            assert page.evaluate('trajectoryTrackScore({applicable:false})') == 'N/A（无适用项）'
            assert page.evaluate('trajectoryTrackScore({applicable:true,score:null,score_exact:false,score_lower:0,score_upper:0,processing_completed:false})') == '0.0%–0.0%（评分未完成）'
        finally:
            browser.close()
