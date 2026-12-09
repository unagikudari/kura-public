"""The tagger dashboard on the dashboards' build (#94): every category renders itself (no iframe), from JSON.

Checks: the nav strip and the category menu; each category shows its own heading and content; the tag table filters and
keeps its filter across category switches; the settings value typed into a row stays while moving around; the overview's
詳細 shows the server panels and says so when they cannot be read; back/reload keep the category; no page overflow."""
import importlib.util
import json
from pathlib import Path
from playwright.sync_api import expect

spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name('compact-tag-filter.browser.py'))
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)

CATEGORIES = {'tags': 'タグ・学習', 'automation': '自動化', 'held': '保留中', 'activity': '処理実績', 'settings': '設定',
              'nodes': 'ノード'}
GROUPS = [{'key': 'serving', 'label': '配備設定のみ確認', 'color': '#71b58b', 'next': ''},
          {'key': 'held', 'label': '隔離・修復待ち', 'color': '#d96969', 'next': ''}]


def tag_row(tag, group, violations):
    return {'tag': tag, 'role': 'logit-patch', 'group': group, 'group_label': group, 'serving': True, 'st': ['live'],
            'precision': None, 'corrections': 1, 'violations': violations, 'unwanted_present': 0, 'wanted_missing': 0,
            'pos': 3, 'neg': 4, 'auto_add': 0, 'auto_rm': 0, 'man_add': 0, 'man_rm': 0, 'rounds': 0, 'round_pct': -1,
            'reap': -1, 'task': {'action': f'{tag} の次工程'},
            'html': {'state': '<span class=sb>🟢</span>', 'reap': '—', 'eval': '<span class=mut>未測定</span>',
                     'rounds': '—', 'drive': f'<b>{tag} の次工程</b>'}}


TAGS = {'count': 2, 'css': '', 'groups': GROUPS, 'rows': [tag_row('fixture_tag', 'serving', 3), tag_row('other_tag', 'held', 9)],
        'overview_html': '<section class=panel><p>overview fixture</p></section>',
        'lifecycle_html': '<div class=panel><h1>ライフサイクルの健康状態</h1><p>lifecycle fixture</p></div>'}
FRAME = {'automation': {'release_id': 15, 'sweep_pct': 50.0, 'remaining': 10, 'pending': 2, 'processed': 10, 'total': 20,
                        'done_1h': 1, 'reap_1h': 0, 'done_24h': 3, 'reap_24h': 1, 'reap_min': 0.85, 'reap_authorized': [],
                        'reap_tags': [], 'character': {'covered': 1, 'total': 2, 'pct': 50.0, 'applied_24h': [], 'pixai_hosts': []}},
         'held': [{'tag': 'held_tag', 'reason_class': 'insufficient_gt', 'reason': 'GT 不足', 'auto_release': True,
                   'p_deploy': None, 'gt_hold': [1, 2], 'gt_now': [1, 2], 'grew': False, 'measurements': 1, 'reject': ''}],
         'activity': [{'actor_id': 'actor-a', 'host': 'primary', 'release_id': 15, 'n24h': 1, 'n7d': 2, 'added_7d': 1,
                       'removed_7d': 0, 'last_seen': '2026-12-05T00:00:00Z'},
                      {'actor_id': 'actor-a', 'host': 'nodeb', 'release_id': 15, 'n24h': 2, 'n7d': 3, 'added_7d': 1,
                       'removed_7d': 0, 'last_seen': '2026-12-05T00:00:00Z'}],
         'settings': [{'key': 'min_precision', 'value': 0.85, 'description': 'floor', 'updated_at': None, 'updated_by': None}],
         'deploy_html': '<details class=panel><summary>配備構成の内訳と処理件数</summary></details>', 'experiment_html': ''}
NODES = {'nodes': [{'host': 'primary', 'description': 'full', 'release_id': 15, 'verified': True, 'detail': None,
                    'reported_at': '2026-12-05T00:00:00Z', 'liveness': 'active'},
                   {'host': 'primary', 'description': 'wd14', 'release_id': 15, 'verified': True, 'detail': None,
                    'reported_at': '2026-12-05T00:00:00Z', 'liveness': 'active'}], 'unexpected': []}


def exercise(context, base, width, phone, evidence):
    page = context.new_page(); errors = []; console = []
    page.set_default_timeout(5000)
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.on('console', lambda m: console.append(m.text) if m.type == 'error' else None)
    page.route('**/m/client-timing', lambda route: route.fulfill(status=204))
    state = {'overview_fails': False}

    def dashboard(route):
        url = route.request.url
        if 'part=overview' in url:
            if state['overview_fails']:
                return route.fulfill(status=503, body='unavailable')
            return route.fulfill(json={k: TAGS[k] for k in ('overview_html', 'lifecycle_html', 'css')})
        if 'part=tags' in url:
            return route.fulfill(json=TAGS)
        if 'part=frame' in url and 'format=json' in url:
            return route.fulfill(json=FRAME)
        assert False, f'the page asked for server HTML: {url}'
    page.route('**/api/tagger-dashboard?*', dashboard)
    page.route('**/api/tagger-dashboard/nodes', lambda route: route.fulfill(json=NODES))
    page.route('**/api/tagger-dashboard/experiment', lambda route: route.fulfill(
        content_type='text/html', body='<div id=experiment-observation><time datetime="2026-11-15T12:00:00Z">UTC</time></div>'))
    page.route('**/api/dashboards/summary', lambda route: route.fulfill(json={'cards': {}}))
    page.route('**/api/tagger-dashboard/node-activity', lambda route: route.fulfill(json={
        'server_now': '2026-12-05T00:00:00Z', 'hours': 24, 'step_min': 5, 'starts': [], 'nodes': []}))

    page.goto(base + '/tagger-dashboard#tags', wait_until='networkidle')
    nav = page.get_by_role('navigation', name='tagger カテゴリ')
    expect(page.get_by_role('navigation', name='ダッシュボード')).to_be_visible()
    expect(page.locator('iframe')).to_have_count(0)
    table = page.get_by_role('region', name='タグ状況')
    expect(table.get_by_role('link', name='fixture_tag')).to_be_visible()
    search = table.get_by_role('searchbox')
    search.fill('other'); expect(table.get_by_role('link', name='fixture_tag')).to_have_count(0)

    def go(label):
        # the 運用詳細 group folds away on the primary categories; open it when the link is inside it
        link = nav.get_by_role('link', name=label, exact=True)
        if not link.is_visible():
            nav.get_by_text('運用詳細', exact=True).click()
        link.click()

    for key, label in CATEGORIES.items():
        go(label)
        expect(page.get_by_role('heading', name=label, exact=True)).to_be_visible()
    expect(page.get_by_text('稼働中').first).to_be_visible()                        # nodes: two primary rows, no key clash
    go('設定')
    value = page.get_by_role('spinbutton', name='min_precision の値')
    value.fill('0.9')
    go('タグ・学習')
    expect(search).to_have_value('other')                                          # the filter survived the trip
    go('設定')
    expect(value).to_have_value('0.9')
    page.go_back(); expect(page.get_by_role('heading', name='タグ・学習', exact=True)).to_be_visible()
    page.reload(wait_until='networkidle'); expect(page.get_by_role('heading', name='タグ・学習', exact=True)).to_be_visible()

    go('概要')
    page.get_by_text('詳細', exact=True).first.click()
    expect(page.get_by_text('lifecycle fixture')).to_be_visible()
    expect(page.get_by_text('overview fixture')).to_be_visible()
    state['overview_fails'] = True
    page.get_by_role('button', name='更新', exact=True).click()
    expect(page.get_by_role('alert').filter(has_text='概要の詳細集計を読めません')).to_be_visible()
    expect(page.get_by_text('lifecycle fixture')).to_be_visible()                  # the last reading stays

    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not [m for m in console if 'duplicate' in m], console
    if evidence: page.screenshot(path=str(evidence / f'tagger-dashboard-{width}.png'))
    assert not errors, errors
    page.close()
    return {'width': width, 'no_iframe': True, 'categories': len(CATEGORIES) + 1, 'filter_kept': True,
            'settings_input_kept': True, 'back_and_reload': True, 'overview_error_keeps_last': True}


f.exercise = exercise
if __name__ == '__main__': f.main()
