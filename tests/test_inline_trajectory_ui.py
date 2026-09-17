"""The round summary belongs to the existing game results page."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def test_summary_and_round_details_share_results_page():
    static = Path(__file__).resolve().parents[1] / 'app' / 'static'
    tasks = [dict(id=f't{i}', prompt=f'Game cp{i}', status='completed',
                  created_at='2026-09-12T12:00:00', run_count=0, completed_count=0,
                  runs=[], criteria=[dict(description=f'Criterion cp{i}', check_type='interaction')])
             for i in range(1, 4)]
    counts = {key: dict(total=1, evaluated=1, passed=1, rate=1)
              for key in ('new', 'reg', 'rem_behavior', 'rem_field')}
    report = dict(id='report', title='All rounds', complete=True, judge_harness='judge',
                  record_video=True, survival=[], regression_events=[], notes=[],
                  trajectory=1, final=1, rounds=[
                      dict(round=i, task_id=f't{i}', status='completed', counts=counts)
                      for i in (1, 2)])

    def route_handler(route):
        path = route.request.url.split('arena.test', 1)[1].split('?', 1)[0]
        if path == '/api/eval':
            route.fulfill(json=tasks)
        elif path.startswith('/api/eval/'):
            route.fulfill(json=next(t for t in tasks if t['id'] == path.rsplit('/', 1)[1]))
        elif path == '/api/trajectories':
            route.fulfill(json=[dict(id='report', title='All rounds')])
        elif path == '/api/trajectories/report':
            route.fulfill(json=report)
        elif path.startswith('/api/'):
            route.fulfill(json=[])
        elif path == '/' or (static / path.lstrip('/')).is_file():
            file = static / ('index.html' if path == '/' else path.lstrip('/'))
            route.fulfill(path=str(file))
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            page.route('http://arena.test/**', route_handler)
            page.goto('http://arena.test/')
            page.get_by_role('button', name='Tasks', exact=True).click()
            expect(page.get_by_role('button', name='全轮统计', exact=True)).to_have_count(0)
            page.locator('.task-card[data-id="t1"]').get_by_role('button', name='游戏 / 评测详情').click()
            expect(page.locator('#results-section #task-trajectory')).to_be_visible()
            expect(page.locator('#results-title')).to_have_text('Game cp1')
            page.get_by_role('button', name='查看 cp2 详情', exact=True).click()
            expect(page.get_by_role('button', name='cp2 当前详情')).to_be_visible()
            expect(page.locator('#results-title')).to_have_text('Game cp2')
            expect(page.locator('#criteria-display')).to_contain_text('Criterion cp2')
            page.get_by_role('button', name='刷新汇总', exact=True).click()
            expect(page.get_by_role('button', name='cp2 当前详情')).to_be_visible()
            page.get_by_role('button', name='Tasks', exact=True).click()
            page.locator('.task-card[data-id="t3"]').get_by_role('button', name='游戏 / 评测详情').click()
            expect(page.locator('#results-title')).to_have_text('Game cp3')
            expect(page.locator('#task-trajectory')).to_be_hidden()
            page.goto('http://arena.test/?trajectory=report')
            expect(page.locator('#results-title')).to_have_text('Game cp2')
            expect(page.locator('#results-section #task-trajectory')).to_be_visible()
        finally:
            browser.close()
