import html
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

import cnki_downloader as cnki


REPO = Path(__file__).resolve().parents[1]


def _row(title, metadata):
    return f'<dd><span class="name"><a href="/paper">{html.escape(title)}</a></span><span class="company">{html.escape(metadata)}</span></dd>'


def _catalog(*rows, active=True):
    cls = 'cur' if active else ''
    return f'<div id="YearIssueTree"><dl id="NetFirstYear" class="{cls}"></dl></div><dl id="CataLogContent">{"".join(rows)}</dl>'


class _Page:
    def __init__(self, *frames):
        self.frames = iter(frames)
        self.frame = ''
        self.clicks = 0

    def locator(self, _selector):
        return self

    def click(self, **_kwargs):
        self.clicks += 1

    def content(self):
        self.frame = next(self.frames, self.frame)
        return self.frame


@pytest.fixture
def short_wait(monkeypatch):
    ticks = [0.0]

    def sleep(seconds):
        ticks[0] += seconds

    monkeypatch.setattr(cnki, 'time', SimpleNamespace(monotonic=lambda: ticks[0], sleep=sleep))
    monkeypatch.setattr(cnki, 'NET_FIRST_SWITCH_WAIT_SECS', 8)
    return dict(poll_secs=0.5, stable_secs=1)


def test_tab_highlight_and_same_rows_are_not_a_ready_catalog(short_wait):
    # Even date-bearing rows already present before the click are not proof of a transition.
    old = _row('before', '2026-11-30')
    page = _Page(_catalog(old, active=False), _catalog(old))
    assert cnki._activate_net_first_view(page, **short_wait) is None
    assert page.clicks == 1


def test_accepts_replacement_with_same_row_count(short_wait):
    stale = _row('old', '401-408')
    fresh = _row('new', '2026-12-01 10:10:10')
    page = _Page(_catalog(stale, active=False), _catalog(stale), _catalog(), _catalog(fresh))
    soup = cnki._activate_net_first_view(page, **short_wait)
    assert soup is not None
    assert soup.select_one('span.name').get_text() == 'new'
    assert page.clicks == 1


def test_default_net_first_waits_for_rows_without_clicking(short_wait):
    page = _Page(_catalog(), _catalog(_row('new', '2026-12-01')))
    assert cnki._activate_net_first_view(page, **short_wait) is not None
    assert page.clicks == 0


@pytest.mark.parametrize('metadata', ['401-408', '1-3+30', '496', '', '2026-13-01'])
def test_print_metadata_rejected_even_when_default_tab_is_selected(short_wait, metadata):
    page = _Page(_catalog(_row('old', metadata)))
    assert cnki._activate_net_first_view(page, **short_wait) is None


def test_mixed_catalog_waits_for_all_rows_to_be_verified(short_wait):
    page = _Page(_catalog(_row('new', '2026-12-01'), _row('old', '401-408')))
    assert cnki._activate_net_first_view(page, **short_wait) is None


def test_unverified_net_first_does_not_block_print_directory(monkeypatch):
    page = _Page('<span class="date-list">2026年05期</span>' + _catalog(_row('正刊', '401-408'), active=False))
    monkeypatch.setattr(cnki, '_activate_net_first_view', lambda p: None)
    monkeypatch.setattr(cnki, '_open_latest_issue', lambda p, has_printed: ('2026年05期', True))
    monkeypatch.setattr(cnki, '_record_layout', lambda *args: None)
    monkeypatch.setattr(cnki, 'dump_debug_page', lambda *args: None)
    items, status, reason = cnki._scrape_journal_views(page, 'SYPF', 'Test', time.time(), True, True, True)
    assert status == 'INCOMPLETE' and '网络首发' in reason
    assert [(i['title'], i['issue']) for i in items] == [('[2026年05期] 正刊', '2026年05期')]


def _article(title, issue=None, pubdate=None):
    prefix = issue or '网络首发'
    guid = cnki.generate_hash('SYPF', title, issue)
    return dict(title=f'[{prefix}] {title}', issue=issue, hash=guid, guid=guid, pubDate=pubdate)


def test_existing_print_item_cannot_be_replaced_by_net_first(tmp_path, monkeypatch):
    monkeypatch.setattr(cnki, 'CURRENT_DIR', str(tmp_path))
    print_item = _article('论文', '2026年05期')
    cnki.generate_rss_xml([print_item], 'SYPF', 'Test')
    old = cnki.load_existing_feed_items('SYPF')
    date = cnki.parse_cnki_pubdate('2026-12-01')
    false_first = _article('论文', pubdate=date)
    genuine_first = _article('新首发', pubdate=date)
    new, upgrades = cnki.classify_scraped_items([false_first, genuine_first], {}, old)
    assert new == [genuine_first] and not upgrades
    cnki.generate_rss_xml(new, 'SYPF', 'Test')
    after = cnki.load_existing_feed_items('SYPF')
    assert [(i['title'], i['guid']) for i in after] == [(genuine_first['title'], genuine_first['guid']), (print_item['title'], print_item['guid'])]


def test_same_batch_prefers_print_regardless_of_order():
    print_item = _article('论文', '2026年05期')
    first = _article('论文', pubdate=cnki.parse_cnki_pubdate('2026-12-01'))
    assert cnki.classify_scraped_items([first, print_item], {}, []) == ([print_item], [])
    assert cnki.classify_scraped_items([print_item, first], {}, []) == ([print_item], [])


def test_true_first_to_print_upgrade_keeps_guid_and_pubdate():
    first = _article('论文', pubdate=cnki.parse_cnki_pubdate('2026-12-01'))
    print_item = _article('论文', '2026年05期')
    new, upgrades = cnki.classify_scraped_items([print_item], {}, [first])
    assert not new and len(upgrades) == 1
    assert upgrades[0]['guid'] == first['guid'] and upgrades[0]['pubDate'] == first['pubDate']


def test_previously_mislabeled_first_cannot_supply_guid_to_print():
    bad_first = _article('论文')
    print_item = _article('论文', '2026年05期')
    assert cnki.classify_scraped_items([print_item], {}, [bad_first]) == ([print_item], [])
    assert cnki.classify_scraped_items([print_item], {print_item['hash']: print_item}, [bad_first]) == ([], [])


def test_different_print_issues_still_classify_as_different_items():
    old = _article('征稿通知', '2026年04期')
    next_issue = _article('征稿通知', '2026年05期')
    assert old['guid'] != next_issue['guid']
    assert cnki.classify_scraped_items([next_issue], {old['guid']: old}, [old]) == ([next_issue], [])


def _snapshot(rev, feed):
    xml = subprocess.check_output(['git', '-C', str(REPO), 'show', f'{rev}:{feed}'])
    return ET.fromstring(xml).findall('.//item')


def _first_rows(items):
    return [i for i in items if i.findtext('title', '').startswith('[网络首发]')]


def _first_metadata(item):
    return item.findtext('description', '').split('出版日期/发布时间：</b>', 1)[1].split('<br>', 1)[0]


def test_replay_all_24_published_mislabels(short_wait):
    feed = 'cnki_SYPF_cleaned.xml'
    old = [{k: i.findtext(k) for k in ('title', 'guid', 'pubDate')} | {'issue': i.findtext('category')} for i in _snapshot('3187264ad^', feed)]
    old_titles = {cnki.get_clean_title(i['title']) for i in old if i['issue'] == '2026年05期'}
    copies = _first_rows(_snapshot('3187264ad', feed))
    assert len(copies) == 24
    bad_rows = []
    articles = []
    for item in copies:
        title = item.findtext('title')
        assert cnki.get_clean_title(title) in old_titles
        metadata = _first_metadata(item)
        bad_rows.append(_row(cnki.get_clean_title(title), metadata))
        articles.append(dict(title=title, hash=item.findtext('guid'), pubDate=item.findtext('pubDate')))
    assert cnki._activate_net_first_view(_Page(_catalog(*bad_rows)), **short_wait) is None
    assert cnki.classify_scraped_items(articles, {}, old) == ([], [])
    assert cnki.classify_scraped_items(articles, {}, []) == ([], [])


def test_replay_actual_dated_first_rows(short_wait):
    first = _first_rows(_snapshot('3187264ad', 'cnki_XHYX_cleaned.xml'))
    assert first and all(i.findtext('pubDate') for i in first)
    rows = [_row(cnki.get_clean_title(i.findtext('title')), _first_metadata(i)) for i in first]
    soup = cnki._activate_net_first_view(_Page(_catalog(*rows)), **short_wait)
    assert soup is not None and len(soup.select('#CataLogContent dd')) == len(first)
