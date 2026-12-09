"""ノード別の稼働 on the tagger dashboard (owner 2026-12-03: tonight trainer stopped tagging for three hours and nobody
noticed). Fake API with tonight's shape: trainer reports but has tagged nothing for 3 h, nodec has gone silent, nodeb is
slow, primary works. The stopped ones are red with since when, in a line above the table and in the table; the table sorts
and filters; one small chart per node shades its empty runs and tells the value under the pointer. Full width."""
import importlib.util, json, re, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import expect

spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name('compact-tag-filter.browser.py'))
f = importlib.util.module_from_spec(spec); spec.loader.exec_module(f)
NOW = datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)
STARTS = [(NOW - timedelta(minutes=5 * (287 - i))).isoformat() for i in range(288)]


def node(host, state, series, idle_from=None, reported=1, desc='wd14'):
    return dict(host=host, description=desc, liveness='active' if state not in ('silent',) else 'dead',
                reported_at=(NOW - timedelta(minutes=reported)).isoformat(), release_id=15, state=state,
                per_min_now=round(sum(series[-3:]) / 15, 1), per_min_pace=round(sum(v for v in series if v) / max(1, 5 * len([v for v in series if v])), 1),
                images_window=sum(series), last_image_at=NOW.isoformat() if series[-1] else (NOW - timedelta(hours=3)).isoformat(),
                idle_from=idle_from, idle_all_window=state in ('silent', 'stopped', 'missing') and not any(series), series=series)


DATA = dict(server_now=NOW.isoformat(), hours=24, step_min=5, starts=STARTS, age_s=4, query_ms=80, nodes=[
    node('nodec', 'silent', [0] * 288, reported=300),
    node('trainer', 'stopped', [90] * 252 + [0] * 36, idle_from=STARTS[252]),
    node('nodeb', 'slow', [100] * 280 + [10] * 8),
    node('primary', 'working', [100] * 288, desc='full'),
])
SLOW = {'available': True, 'schema': 'kura-slow-query/1', 'at': time.time() - 120, 'age_s': 120, 'interval_s': 600,
       'budgets_ms': {'aim': 40, 'incident': 200, 'background': 3000},
       'incidents': [{'queryid': 11, 'mean_ms': 209.2, 'calls': 170, 'total_s': 35.5, 'query': 'SELECT post_id, verdict FROM tagger_gt_label', 'background': False},
                     {'queryid': 12, 'mean_ms': 5164.0, 'calls': 3, 'total_s': 15.5, 'query': 'SELECT tagger_register_review_set($1)', 'background': True}],
       'watch': [{'queryid': 13, 'mean_ms': 58.1, 'calls': 900, 'total_s': 52.3, 'query': 'SELECT post.id FROM post JOIN pool_post', 'background': False}],
       'notified': {'11': 1796364310.19},
       'screen_requests': [{'at': 1796364300, 'method': 'GET', 'route': '/api/posts', 'ms': 412.6},
                           {'at': 1796364400, 'method': 'GET', 'route': '/api/tagger-review/N/posts/N', 'ms': 236.0}]}
before = f.response


def response(url):
    path = url.split('?')[0].split('8443')[-1]
    if path.endswith('/api/tagger-dashboard/node-activity'):
        return DATA
    if path.endswith('/api/tagger-dashboard/nodes'):
        return {'nodes': [], 'unexpected': []}
    return before(url)


f.response = response; f.f.response = response; f.f.f.response = response
ROWS = "() => [...document.querySelectorAll('.node-activity tbody tr[data-key]')].map(r => r.dataset.key)"


def exercise(context, base, width, phone, evidence):
    p = context.new_page(); errors = []; p.on('pageerror', lambda e: errors.append(str(e)))
    p.route('**/api/tagger-dashboard/node-activity*', lambda r: r.fulfill(json=DATA))
    p.goto(base + '/tagger-dashboard#nodes', wait_until='load')   # the dashboard keeps polling: never network-idle
    box = p.locator('section.node-activity')
    box.locator('tbody tr').first.wait_for()
    alarm = box.locator('.alarm')
    expect(alarm).to_contain_text('止まっているノード 2 台')
    expect(alarm).to_contain_text('trainer (報告はあるが止まっている')
    expect(alarm).to_contain_text('nodec (報告が途絶えた・24 時間以上')
    assert p.evaluate(ROWS) == ['nodec', 'trainer', 'nodeb', 'primary'], p.evaluate(ROWS)      # red first
    assert box.locator('tr.red').count() == 2
    expect(box.get_by_role('button', name='更新', exact=True)).to_be_enabled()          # loading settles (no reload loop)
    expect(box.locator("tr[data-key='trainer']")).to_contain_text('2 時間 55 分')
    # sort by いま, descending
    box.locator('th', has_text='いま (枚/分)').get_by_role('button').click()
    assert p.evaluate(ROWS)[0] == 'primary'
    # filter by a state from the legend, then by text
    box.locator('.dt-legend button', has_text='ふだんより遅い').click()
    assert p.evaluate(ROWS) == ['nodeb']
    box.locator('.dt-legend button', has_text='ふだんより遅い').click()
    box.locator('input.dt-q').fill('full')   # the role text is searched too
    assert p.evaluate(ROWS) == ['primary']
    box.locator('input.dt-q').fill('')
    # one chart per node; trainer's 3 h without images is a shaded run; the pointer tells the value
    assert box.locator('figure.card').count() == 4
    card = box.locator('figure.card', has_text='trainer')
    assert card.locator('rect.gap').count() == 1 and card.locator('.gap-label').count() == 1
    if not phone:
        plot = card.locator('.plot'); b = plot.bounding_box()
        p.mouse.move(b['x'] + b['width'] * 0.99, b['y'] + b['height'] / 2)
        expect(card.locator('.tip')).to_contain_text('0.0 枚/分 (0 枚)')
        t, c = card.locator('.tip').bounding_box(), card.bounding_box(); assert t['x'] + t['width'] <= c['x'] + c['width'] + 1, (t, c)
    assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')
    if not phone:   # full width: the section spans the content area, not a fixed column
        sec = box.bounding_box(); assert sec['width'] > width * 0.7, (sec['width'], width)
    if evidence: p.screenshot(path=str(evidence / f'node-activity-{width}.png'), full_page=False)
    assert not errors, errors
    p.close()
    slow = slow_queries(context, base, width, evidence)
    return {'width': width, 'rows': 4, 'red': 2, 'slow_queries': slow}


def slow_queries(context, base, width, evidence):
    """遅い SQL on the 画面の評価 tab (kura-cc-tagger's slow-query watch, 1.449.0): incidents (over 200 ms) red, the
    40–200 ms watch list amber, background statements grey, each with its label in the shared table, sorted by mean and
    filterable; a missing watch file is said, never shown as "no slow queries"."""
    keys = lambda box: box.locator('[aria-label="遅い SQL"] tbody tr[data-key]').evaluate_all('es => es.map(e => e.dataset.key)')
    screens = lambda box: box.locator('[aria-label="遅かった画面の要求"] tbody tr[data-key]')
    out = {}
    for doc in (SLOW, {'available': False, 'reason': 'not_written'}):
        p = context.new_page(); errors = []; p.on('pageerror', lambda e: errors.append(str(e)))
        p.route('**/api/client-timing/slow-queries', (lambda d: lambda r: r.fulfill(json=d))(doc))   # playwright passes the request as a 2nd arg
        # the tab's own evaluation data is not this test's subject; unanswered, the fixture's default made the pane crash
        p.route('**/api/tagger-dashboard/evaluation**', lambda r: r.fulfill(status=503, json={'detail': 'not in this fixture'}))
        p.goto(base + '/tagger-dashboard#evaluation', wait_until='load')
        box = p.locator('section.slow-queries')
        if doc['available']:
            # the screen requests (notified at once) are their own table, newest first, above the DB statements
            expect(screens(box)).to_have_count(2, timeout=15000)
            expect(screens(box).first).to_contain_text('/api/tagger-review/N/posts/N')
            expect(screens(box).first).to_contain_text('236')
            expect(box.locator('[aria-label="遅い SQL"] tbody tr[data-key]')).to_have_count(3, timeout=15000)
            assert keys(box) == ['12', '11', '13'], keys(box)            # by mean, largest first
            expect(box.locator("tr[data-key='11']")).to_have_class(re.compile(r'\bred\b'))
            for label in ('200ms 超 (インシデント) 1', '40〜200ms (追跡) 1', '裏の処理 (3 秒まで可) 1'):
                expect(box.locator('.dt-legend')).to_contain_text(label)
            expect(box.locator("tr[data-key='11']")).not_to_contain_text('1796364310')   # unix seconds shown as a time
            box.locator('.dt-legend button', has_text='40〜200ms').click()
            assert keys(box) == ['13']
            box.locator('.dt-legend button', has_text='40〜200ms').click()
            box.locator('[aria-label="遅い SQL"] input.dt-q').fill('gt_label')
            assert keys(box) == ['11']
            out['table'] = True
        else:
            expect(box.locator('.warn')).to_contain_text('「遅い SQL なし」ではありません')
            assert box.locator('table').count() == 0
            out['missing_said'] = True
        assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if evidence: p.screenshot(path=str(evidence / f"slow-queries-{'table' if doc['available'] else 'missing'}-{width}.png"))
        assert not errors, errors
        p.close()
    return out


f.exercise = exercise
if __name__ == '__main__':
    f.main()
