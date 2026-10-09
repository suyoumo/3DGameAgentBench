from pathlib import Path

from app.config import browser_launch_args


def test_checkpoint_report_displays_unknown_and_no_partial_total():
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
            data = {"scoring_protocol": "rubric_cp_v1", "title": "Two CPs", "judge_harness": "Astra",
                    "complete": False, "finished": True, "trajectory": None, "final": None,
                    "rounds": [{"round": 1, "status": "completed", "score": .5, "coverage": 2 / 3,
                                "task_id": "task", "counts": {"passed": 1, "failed": 1, "unknown": 1}}]}
            page.evaluate('(data) => loadTrajectory(data)', data)
            assert page.locator('#trajectory-report').inner_text().startswith('题目总分：N/A')
            assert 'UNKNOWN' in page.locator('table').inner_text()
            assert '50.0%' in page.locator('tbody').inner_text()
            assert '66.7%' in page.locator('tbody').inner_text()
            assert '部分 CP 无有效分数' in page.locator('#trajectory-status').inner_text()
            page.get_by_role('button', name='查看 cp1 详情').click()
            assert page.evaluate('window.openedTask') == 'task'
        finally:
            browser.close()
