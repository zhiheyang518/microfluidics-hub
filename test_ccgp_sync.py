"""本机定向补抓离线回归，远端仅用临时本地 Git 仓库。"""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ccgp_sync as sync


NOW = dt.datetime(2026, 12, 21, 10, 20, tzinfo=sync.projects.CN)
LOG = dict(status='ok', scanned=1, failed=0)
URL = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261218_101.htm'


def notice(link=URL, title='微流控设备采购公告'):
    fields = dict(primary=link, checked='2026-12-21', number='DEVICE-123', buyer='示例大学',
                  deadline='2027-01-08 09:00', fileEnd='2026-12-26', topics=['equip'],
                  _body='微流控设备采购公告 采购人：示例大学 项目联系人：采购专员 电话：010-12345678')
    return ('2026-12-18', title, '中国政府采购网', link, 'bid', '中国政府采购网'), fields


def incoming(*notices):
    with patch.object(sync.alerts, 'ccgp', return_value=(notices, LOG)):
        return sync.collect([], NOW)[0]


def snapshot(size=1):
    items = [dict(id='paper'+str(i), title='论文', date='2026-12-01', col='paper') for i in range(size)]
    return dict(items=items, meta=dict(total_items=size, last_fetch='2026-12-21T06:40:00', sources=[]),
                companies=[dict(name='公开公司')], events=[dict(name='公开展会')])


def unpack(files):
    return json.loads(files['data/items.js'].decode().split('=', 1)[1].strip().rstrip(';'))


class SupplementTests(unittest.TestCase):
    def test_isolated_snapshot_no_trim_or_duplicate(self):
        base = snapshot(970)
        rows = incoming(notice(), notice(URL.replace('https:', 'http:')))
        with patch.object(sync.fetcher, 'load_companies', side_effect=AssertionError), \
                patch.object(sync.fetcher, 'load_events', side_effect=AssertionError):
            files, added, _ = sync.prepare(base, rows, LOG, NOW)
        self.assertEqual(set(files), sync.OUTPUTS)
        result = unpack(files)
        self.assertEqual((added, len(result['items'])), (1, 971))
        self.assertEqual(result['items'][1:], base['items'])
        self.assertEqual(result['companies'], base['companies'])
        self.assertEqual(result['events'], base['events'])
        self.assertEqual(result['meta']['last_fetch'], base['meta']['last_fetch'])
        self.assertNotIn(b'010-12345678', files['data/items-index.json'])
        self.assertIn(b'010-12345678', files['data/items-bodies.json'])
        self.assertEqual(sync.prepare(result, rows, LOG, NOW), ({}, 0, 0))

    def test_min_interval_includes_first_detail_and_respects_longer_backoff(self):
        query = '<li><a href="' + URL + '">微流控采购公告</a></li>'
        with patch.object(sync.alerts, 'CCGP_KEYWORDS', [('微流控', 1, 1, ['equip'], '微流控')]), \
                patch.object(sync, 'official_get', side_effect=[query, '采购单位：示例学校 采购内容：微流控设备']), \
                patch.object(sync.time, 'sleep') as pause:
            records, _ = sync.collect([], NOW)
            self.assertEqual(len(records), 1)
            pause.assert_called_once_with(10)
            sync._pause(12)
            pause.assert_called_with(12)

    def test_redirect_must_keep_the_same_notice(self):
        redirect = sync.OfficialRedirect()
        old = sync.urllib.request.Request(URL.replace('https:', 'http:'))
        self.assertEqual(redirect.redirect_request(old, None, 301, '', {}, URL).full_url, URL)
        for link in ('https://example.org', URL.replace('101.htm', '102.htm'), sync.alerts.CCGP_SEARCH+'?kw=x'):
            with self.assertRaises(ValueError):
                redirect.redirect_request(old, None, 302, '', {}, link)

    def test_filter_and_protect_public_data(self):
        untrusted = notice('https://example.org/any')
        unrelated = notice(title='多孔地质材料有效比表面积测试系统中标公告')
        unrelated[1].update(_body='多孔地质材料检测', amount='中标 10 万元')
        self.assertEqual(incoming(untrusted, unrelated), [])
        for sample in ['file:' + '//example', 'ghp' + '_' + 'X'*30, '1'*18]:
            with self.assertRaises(ValueError):
                sync.check_public(sample)
        with patch.object(sync.fetcher, 'EXCLUDED_ITEM_RE') as excluded:
            excluded.search.side_effect = lambda text: '测试标记' in text
            with self.assertRaises(ValueError):
                sync.check_public('测试\u200b标记')
        for field, value in [('sum', '电话 010-12345678'), ('notes', '笔记')]:
            row, = incoming(notice())
            row[field] = value
            with self.assertRaises(ValueError):
                sync.prepare(snapshot(), [row], LOG, NOW)

    def test_one_rejected_notice_does_not_block_another(self):
        bad = notice(URL.replace('101.htm', '103.htm'))
        bad[1]['_body'] += ' ' + '1'*18
        dated, fields = notice()
        malformed = (('2026-02-30', *dated[1:]), fields)
        leak = notice()
        leak[1].update(number='010-12345678', buyer='采购单位010-12345678')
        log = dict(LOG)
        with patch.object(sync.alerts, 'ccgp', return_value=([bad, malformed, leak, notice()], log)):
            records, result = sync.collect([], NOW)
        self.assertEqual([x['url'] for x in records], [URL])
        self.assertEqual((result['status'], result['rejected']), ('warn', 3))

    def test_no_update_on_failure_or_truncated_notice(self):
        base = unpack(sync.prepare(snapshot(), incoming(notice()), LOG, NOW)[0])
        before = copy.deepcopy(base)
        candidate = notice()
        candidate[1].update(_body='微流控设备采购公告 采购人：示例大学', checked='2026-12-22')
        self.assertEqual(sync.prepare(base, incoming(candidate), LOG, NOW)[0], {})
        self.assertEqual(base, before)
        remote = unittest.mock.Mock()
        remote.snapshot.return_value = base
        with patch.object(sync, 'collect', return_value=([], dict(LOG, failed=2, status='warn'))):
            report = sync.sync(remote, True, NOW)
        self.assertEqual(report['status'], 'warn')
        remote.commit.assert_not_called()
        remote.push.assert_not_called()

    def test_recovery_updates_only_stale_warning_once(self):
        rows = incoming(notice())
        base = unpack(sync.prepare(snapshot(), rows, dict(LOG, failed=1, status='warn'), NOW)[0])
        files, added, updated = sync.prepare(base, rows, LOG, NOW)
        clean = unpack(files)
        self.assertEqual((added, updated), (0, 0))
        self.assertEqual(clean['items'], base['items'])
        self.assertEqual(clean['meta']['sources'][-1]['status'], 'ok')
        self.assertEqual(sync.prepare(clean, rows, LOG, NOW), ({}, 0, 0))

    def test_retry_merges_against_latest_without_refetching(self):
        remote = unittest.mock.Mock()
        remote.head.side_effect = ['first', 'second']
        remote.snapshot.side_effect = [snapshot(), snapshot(2)]
        remote.push.side_effect = [subprocess.CalledProcessError(1, 'git'), None]
        remote.commit.side_effect = ['one', 'two']
        with patch.object(sync, 'collect', return_value=(incoming(notice()), LOG)) as collect:
            report = sync.sync(remote, True, NOW)
        self.assertEqual(collect.call_count, 1)
        self.assertEqual(report['commit'], 'two')
        self.assertEqual(remote.commit.call_args.args[0], 'second')
        self.assertEqual(len(unpack(remote.commit.call_args.args[1])['items']), 3)

    def test_result_closes_original_without_replacing_it(self):
        base = unpack(sync.prepare(snapshot(), incoming(notice()), LOG, NOW)[0])
        row = notice(URL.replace('101.htm', '102.htm'), '微流控设备采购废标公告')
        row[1].pop('deadline')
        with patch.object(sync.alerts, 'ccgp', return_value=([row], LOG)):
            records, _ = sync.collect(base['items'], NOW)
        result = unpack(sync.prepare(base, records, LOG, NOW)[0])
        self.assertEqual(len(result['items']), 3)
        original = next(i for i in result['items'] if i.get('url') == URL)
        self.assertTrue(original['project']['closedByNotice'])

    @unittest.skipUnless(shutil.which('git'), '需要 Git')
    def test_git_publish_never_uses_working_tree_or_real_index(self):
        def git(*args):
            return subprocess.check_output(['git', *args], stderr=subprocess.PIPE)

        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            repo, origin = Path(tmp)/'local', Path(tmp)/'remote.git'
            git('init', '-q', '--bare', str(origin))
            git('init', '-q', '-b', 'main', str(repo))
            try:
                os.chdir(repo)
                git('remote', 'add', 'origin', str(origin))
                Path('data').mkdir()
                for name, value in snapshot().items():
                    Path(f'data/{name}.json').write_text(json.dumps(value), encoding='utf8')
                git('add', 'data')
                git('-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                    'commit', '-qm', 'fixture')
                git('push', '-q', 'origin', 'main')
                with self.assertRaises(ValueError):
                    sync.Remote()
                Path('data/companies.json').write_text('[]', encoding='utf8')
                git('add', 'data/companies.json')
                Path('data/items.json').write_text('[]', encoding='utf8')
                Path('private.bat').write_text('test', encoding='utf8')
                state, head = git('status', '--porcelain'), git('rev-parse', 'HEAD')
                with patch.object(sync, 'ORIGIN', str(origin)), \
                        patch.object(sync, 'collect', return_value=(incoming(notice()), LOG)):
                    remote = sync.Remote()
                    self.assertFalse(sync.sync(remote, False, NOW)['published'])
                    self.assertEqual(remote.head(), head.decode().strip())
                    report = sync.sync(remote, True, NOW)
                    self.assertEqual(remote.head(), report['commit'])
                    self.assertFalse(sync.sync(remote, True, NOW)['published'])
                    self.assertEqual(remote.head(), report['commit'])
                self.assertEqual(state, git('status', '--porcelain'))
                self.assertEqual(head, git('rev-parse', 'HEAD'))
                changed = git('diff', '--name-only', 'HEAD', 'origin/main').decode().splitlines()
                self.assertEqual(set(changed), sync.OUTPUTS)
                self.assertEqual(remote.snapshot(report['commit'])['companies'], snapshot()['companies'])
            finally:
                os.chdir(cwd)


if __name__ == '__main__':
    unittest.main()
