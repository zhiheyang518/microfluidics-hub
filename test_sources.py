"""公开来源的离线集成测试。"""
import datetime as dt
import email.utils
import io
import os
from concurrent.futures import ThreadPoolExecutor
import unittest
import urllib.error
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import fetcher
import project_sources
from source_limits import SourcePaused, SourceLimits


def throttled(delay=3600):
    return urllib.error.HTTPError('', 429, 'Busy', {'Retry-After': str(delay)}, None)


def work(suffix):
    return {'doi': 'https://doi.org/10.0000/' + suffix, 'display_name': 'Silica sample ' + suffix,
            'abstract_inverted_index': {'Silica': list(range(15))}}


class SourceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('离线测试')))
        self.elapsed = 0
        self.limits = SourceLimits(sleep_fn=self.advance, clock=lambda: self.elapsed)
        self.query = dict(name='测试检索', query='silica', tags=[], must_any=['silica'])
        self.cfg = {'sources': {'openalex_queries': [self.query]}}

    def advance(self, seconds):
        self.elapsed += seconds

    def test_widening_429_keeps_first_page(self):
        with patch.object(fetcher, 'http_get_json', side_effect=[{'results': [work('a')]}, throttled()]):
            items, logs = fetcher.fetch_openalex_queries(self.cfg, limits=self.limits)
        self.assertEqual([x['paper']['doi'] for x in items], ['10.0000/a'])
        self.assertEqual(logs[0]['status'], 'warn')
        self.assertIn('429', logs[0]['error'])

    def test_widening_merges_distinct_dois(self):
        pages = [{'results': [work('a'), work('b')]}, {'results': [work('B'), work('c')]}]
        with patch.object(fetcher, 'http_get_json', side_effect=pages):
            items, logs = fetcher.fetch_openalex_queries(self.cfg, limits=self.limits)
        self.assertCountEqual([x['paper']['doi'].lower() for x in items], ['10.0000/a', '10.0000/b', '10.0000/c'])
        self.assertEqual(logs[0]['count'], 3)

    def test_openalex_pause_still_allows_filtered_crossref(self):
        self.query.update(crossref_fallback=True, must_all_groups=[['silica'], ['flow', 'reactor']],
                          exclude_any=['review'])
        self.cfg['sources']['openalex_journals'] = [dict(issn='0000-0000')]
        titles = ['Silica particles', 'Silica flow review', 'Silica reactor']
        day = list(dt.date.today().timetuple()[:3])
        rows = [{'title': [title], 'DOI': f'10.0000/{i}', 'published': {'date-parts': [day]}}
                for i, title in enumerate(titles)]
        with patch.object(fetcher, 'http_get_json', side_effect=[throttled(), {'message': {'items': rows}}]) as get:
            fetcher.fetch_openalex_journals(self.cfg, limits=self.limits)
            items, logs = fetcher.fetch_openalex_queries(self.cfg, limits=self.limits)
        self.assertEqual([urlsplit(c.args[0]).hostname for c in get.call_args_list],
                         ['api.openalex.org', 'api.crossref.org'])
        self.assertEqual([x['title'] for x in items], ['Silica reactor'])
        self.assertTrue(any(l['source'].startswith('Crossref') and l['count'] == 1 for l in logs))

    def test_reviewed_doi_does_not_consume_query_quota(self):
        self.cfg['sources']['excluded_paper_dois'] = ['10.0000/a']
        self.query.update(per_page=1, crossref_fallback=True)
        day = list(dt.date.today().timetuple()[:3])
        rows = [{'title': ['Silica'], 'DOI': '10.0000/' + suffix, 'published': {'date-parts': [day]}}
                for suffix in ['A', 'b']]
        for replies in [[{'results': [work('A'), work('b'), work('c')]}],
                        [throttled(), {'message': {'items': rows}}]]:
            with patch.object(fetcher, 'http_get_json', side_effect=replies):
                items, logs = fetcher.fetch_openalex_queries(self.cfg, limits=self.limits)
            self.assertEqual([x['paper']['doi'] for x in items], ['10.0000/b'])
            self.assertEqual(logs[-1]['count'], 1)

    def test_openalex_429_falls_back_to_europe_pmc(self):
        abstract = 'Synthetic abstract. ' * 6
        response = {'resultList': {'result': [{'abstractText': abstract, 'doi': '10.0000/a'}]}}
        with patch.object(fetcher, 'http_get_json', side_effect=[throttled(), response]) as get:
            info = fetcher._extract_paper_by_doi('10.0000/a', limits=self.limits)
        self.assertEqual([urlsplit(c.args[0]).hostname for c in get.call_args_list],
                         ['api.openalex.org', 'www.ebi.ac.uk'])
        self.assertEqual(info['abstract'], abstract.strip())

    def test_no_unverified_or_filtered_enrichment(self):
        other = {'doi': '10.0000/b', 'abstractText': 'Synthetic abstract. ' * 6}
        for result in [[], [other], [{'abstractText': other['abstractText']}]]:
            with patch.object(fetcher, 'http_get_json', side_effect=[work('b'), {'resultList': {'result': result}}]):
                self.assertIsNone(fetcher._extract_paper_by_doi('10.0000/a', limits=SourceLimits()))
        item = {'project': {'kind': 'paper', 'doi': '10.0000/a'}}
        with patch.object(fetcher, '_extract_paper_by_doi', return_value={'authors': 'sample'}), \
                patch.object(fetcher.EXCLUDED_ITEM_RE, 'search', return_value=True):
            self.assertFalse(fetcher._enrich_single_project_item(item))
            self.assertNotIn('paper', item)

    def collect_news(self, get, queries):
        for name in ('energy', 'ccgp', 'zcy_intentions'):
            self.enterContext(patch.object(project_sources.alerts, name, return_value=([], {})))
        with patch.multiple(project_sources, LISTS=[], NEWS=queries, EXTRA_NEWS=[]):
            items, logs = project_sources.collect(get, fetcher.stable_id, fetcher.EXCLUDED_ITEM_RE, limits=self.limits)
        return items, [l for l in logs if l.get('url', '').startswith(project_sources.NEWS_BASE)]

    def test_rss_and_enrichment_share_pause_without_logging_the_request(self):
        feeds = [dict(name=str(i), url=f'https://www.bing.com/news/search?q=sample-marker-{i}')
                 for i in range(12)]
        error = urllib.error.HTTPError(feeds[0]['url'], 429, 'sample-marker', {'Retry-After': '60'}, None)
        with patch.object(fetcher, 'http_get', side_effect=error) as get:
            items, logs = fetcher.fetch_all_rss({'sources': {'rss_feeds': feeds}}, self.limits)
            self.assertEqual(fetcher._resolve_gnews_via_bing('测试新闻检索', self.limits), ('', ''))
        get.assert_called_once()
        self.assertFalse(items)
        self.assertEqual(len(logs), len(feeds))
        self.assertTrue(all(row['status'] == 'warn' and '429' in row['error'] for row in logs))
        self.assertNotIn('sample-marker', str(logs))
        self.assertEqual(self.limits.report()['www.bing.com']['skipped'], len(feeds))

    def test_reviewed_papers_are_filtered_only_on_exact_incoming_doi(self):
        cfg = {'sources': {'excluded_paper_dois': ['10.0000/A.b']}}
        incoming = [
            {'id': 'first', 'paper': {'doi': '10.0000/a.B'}},
            {'id': 'second', 'paper': {'doi': 'doi:10.0000/A.B'}},
            {'id': 'third', 'url': 'https://doi.org/10.0000%2Fa.b?view=full'},
            {'id': 'similar', 'paper': {'doi': '10.0000/ab'}, 'title': 'Shared publication title'},
            {'id': 'other', 'url': 'https://example.org/10.0000/a.b'},
        ]
        existing = {'id': 'manual', 'paper': {'doi': '10.0000/a.b'},
                    'title': 'Shared publication title', 'notes': '保留'}
        rows, count = fetcher.merge_items([existing], incoming, excluded_dois=fetcher.excluded_paper_dois(cfg))
        self.assertEqual(count, 2)
        self.assertEqual({r['id'] for r in rows}, {'manual', 'similar', 'other'})
        self.assertIn(existing, rows)

    def test_news_enrichment_deduplicates_and_obeys_host_pause(self):
        with patch.object(fetcher, 'http_get', side_effect=[b'<rss/>', throttled()]) as get:
            for title in ['微流控设备国产化', '微球材料创新，应用示例', '吸附材料进展']:
                self.assertEqual(fetcher._resolve_gnews_via_bing(title, self.limits), ('', ''))
        self.assertEqual(get.call_count, 2)
        self.assertEqual(self.limits.report()['www.bing.com']['skipped'], 1)

    def test_news_short_retry_restores_items(self):
        day = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))
        xml = (f'<rss><channel><item><title>微流控设备国产化</title><pubDate>{day}</pubDate>'
               '<link>https://news.google.com/articles/sample</link></item></channel></rss>')
        get = Mock(side_effect=[throttled(1), xml.encode()])
        items, logs = self.collect_news(get, ['微流控'])
        self.assertEqual(get.call_count, 2)
        self.assertEqual([x['title'] for x in items], ['微流控设备国产化'])
        self.assertEqual(logs[0]['status'], 'ok')
        self.assertGreaterEqual(self.elapsed, 1)

    def test_news_long_pause_does_not_block_journals(self):
        get = Mock(side_effect=throttled())
        items, logs = self.collect_news(get, ['微流控', '微胶囊'])
        get.assert_called_once()
        self.assertEqual(items, [])
        self.assertEqual(len(logs), 2)
        self.assertTrue(all(l['status'] == 'warn' and l.get('error') for l in logs))
        self.assertLess(self.elapsed, 3600)
        self.cfg['sources']['openalex_journals'] = [dict(issn='0000-0000')]
        with patch.object(fetcher, 'http_get_json', return_value={'results': [work('x')]}):
            papers, _ = fetcher.fetch_openalex_journals(self.cfg, limits=self.limits)
        self.assertEqual(len(papers), 1)


class SourceLimitTests(unittest.TestCase):
    url = 'https://api.openalex.org/works?search=sample'

    def setUp(self):
        self.elapsed = 0
        self.limits = SourceLimits(sleep_fn=self.advance, clock=lambda: self.elapsed)

    def advance(self, seconds):
        self.elapsed += seconds

    def test_retry_after_and_recovery(self):
        get = Mock(side_effect=[throttled(4), throttled('invalid'), 'ok'])
        self.assertEqual(self.limits.call(get, self.url), 'ok')
        self.assertGreaterEqual(self.elapsed, 6)
        self.assertLess(self.elapsed, 7)
        self.assertEqual(self.limits.report()['api.openalex.org'],
                         dict(requests=3, http_429=2, retries=2, recovered=1, skipped=0, stopped=''))

    def test_daily_budget_and_long_delays_stop_immediately(self):
        tomorrow = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1))
        body = io.BytesIO(b'{"reason":"daily_budget","message":"sample-marker"}')
        daily = urllib.error.HTTPError(self.url, 429, 'sample-marker', {}, body)
        for error, reason in [(daily, '日额度'), (throttled(tomorrow), '等待'), (throttled('9' * 500), '等待')]:
            with self.subTest(reason=reason):
                limits = SourceLimits(sleep_fn=self.advance, clock=lambda: self.elapsed)
                get = Mock(side_effect=error)
                with self.assertRaisesRegex(SourcePaused, reason):
                    limits.call(get, self.url)
                with self.assertRaisesRegex(SourcePaused, '跳过'):
                    limits.call(get, 'https://api.openalex.org/authors?search=sample')
                get.assert_called_once()
                self.assertNotIn('sample-marker', str(limits.report()))
                self.assertEqual(self.elapsed, 0)
        self.assertTrue(body.closed)

    def test_concurrent_openalex_sources_share_one_stop(self):
        cfg = {'sources': {'openalex_queries': [{'query': 'flow'}],
                           'openalex_scholars': [{'author_query': 'sample'}],
                           'openalex_journals': [{'issn': '0000-0000'}]}}
        groups = [fetcher.fetch_openalex_queries, fetcher.fetch_openalex_scholars, fetcher.fetch_openalex_journals]
        with patch.object(fetcher, 'http_get_json', side_effect=[throttled(1) for _ in range(3)]) as get:
            with ThreadPoolExecutor(max_workers=3) as pool:
                runs = [pool.submit(fn, cfg, self.limits) for fn in groups]
                logs = [run.result()[1][0] for run in runs]
        self.assertEqual(get.call_count, 3)
        self.assertTrue(all(l['status'] == 'warn' and '429' in l['error'] for l in logs))
        self.assertEqual(self.limits.report()['api.openalex.org']['skipped'], 2)
        self.assertEqual(SourceLimits().call(lambda _: 'ok', self.url), 'ok')

    def test_time_budget_bounds_intermittent_limits(self):
        get = Mock(side_effect=[throttled(8), 'ok', throttled(8), 'ok', throttled(8)])
        for _ in range(2):
            self.assertEqual(self.limits.call(get, self.url), 'ok')
        with self.assertRaisesRegex(SourcePaused, '累计'):
            self.limits.call(get, self.url)
        self.assertLess(self.elapsed, 20)

    def test_no_retry_on_other_errors_or_unmanaged_hosts(self):
        for url, exc in [(self.url, urllib.error.HTTPError(self.url, 404, 'sample-marker', {}, None)),
                         (self.url, TimeoutError('sample-marker')), ('https://example.org/', throttled(1))]:
            get = Mock(side_effect=exc)
            with self.assertRaises(type(exc)):
                self.limits.call(get, url)
            get.assert_called_once()
            self.assertNotIn('sample-marker', str(fetcher._source_error(exc)))
        self.assertEqual(self.limits.report(), {})

    def test_openalex_access_denied_and_repeated_timeouts_stop_queue(self):
        for status in (401, 403):
            get = Mock(side_effect=urllib.error.HTTPError(self.url, status, 'sample-marker', {}, None))
            limits = SourceLimits()
            with self.assertRaises(urllib.error.HTTPError):
                limits.call(get, self.url)
            with self.assertRaisesRegex(SourcePaused, str(status)):
                limits.call(get, self.url)
            get.assert_called_once()
            stats = limits.report()['api.openalex.org']
            self.assertEqual((stats['requests'], stats['http_429'], stats['skipped']), (1, 0, 1))
        get = Mock(side_effect=[TimeoutError(), 'ok', TimeoutError(), urllib.error.URLError(TimeoutError())])
        for _ in range(2):
            with self.assertRaises(TimeoutError):
                self.limits.call(get, self.url)
            if get.call_count == 1:
                self.assertEqual(self.limits.call(get, self.url), 'ok')
        with self.assertRaisesRegex(SourcePaused, '超时'):
            self.limits.call(get, self.url)
        with self.assertRaisesRegex(SourcePaused, '跳过'):
            self.limits.call(get, self.url)
        self.assertEqual(get.call_count, 4)

    def test_optional_key_is_not_in_url_or_forwarded(self):
        marker = 'sample-marker'
        def capture(url):
            with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{}')) as send:
                fetcher.http_get_json(url)
                return send.call_args.args[0]
        with patch.dict(os.environ, {'OPENALEX_API_KEY': marker}):
            req = capture(self.url)
            self.assertEqual(req.get_header('Authorization'), 'Bearer ' + marker)
            self.assertNotIn(marker, req.full_url)
            redirect = urllib.request.HTTPRedirectHandler().redirect_request(
                req, None, 302, 'redirect', {}, 'https://example.org/')
            self.assertFalse(redirect.has_header('Authorization'))
            for url in ['http://api.openalex.org/works?', 'https://api.openalex.org.example.org/works?',
                        'https://api.crossref.org/works?', 'https://api.openalex.org/rate-limit']:
                self.assertFalse(capture(url).has_header('Authorization'))
        with patch.dict(os.environ, {'OPENALEX_API_KEY': ''}):
            self.assertFalse(capture(self.url).has_header('Authorization'))


if __name__ == '__main__':
    unittest.main()
