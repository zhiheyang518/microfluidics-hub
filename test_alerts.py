"""离线回归。测试日期为合成数据。"""
import datetime as dt
import gzip
import json
import re
import shutil
import socket
import ssl
import subprocess
import threading
import unittest
import urllib.error
from contextlib import ExitStack
from unittest.mock import patch

import alerts
import fetcher


class AlertsTest(unittest.TestCase):
    def test_deadlines(self):
        cases = [
            ('获取招标文件时间：2026年12月10日至2026年12月17日', {'fileStart':'2026-12-10','fileEnd':'2026-12-17'}),
            ('投标截止时间：2026年12月25日9时30分', {'deadline':'2026-12-25 09:30'}),
            ('提交投标文件截止时间：2026年12月25日 09:30', {'deadline':'2026-12-25 09:30'}),
            ('投标文件递交的截止时间（投标截止时间，下同）及开标时间为2026-12-28 10:00:00', {'deadline':'2026-12-28 10:00'}),
            ('招标文件购买截止时间2026-12-14 16:00:00', {'fileEnd':'2026-12-14 16:00'}),
            ('四、响应文件提交 截止时间： 2026年12月22日 14时30分00秒 （北京时间）', {'deadline':'2026-12-22 14:30'}),
            ('获取招标文件，并于 2026 年 12 月 28 日 9 点 00 分（北京时间）前递交投标文件。', {'deadline':'2026-12-28 09:00'}),
            ('开标时间为2026-12-25 09:00', {}),
            ('获取文件时间：2026-12-01', {}),
            ('报价截止时间：2026-02-30', {}),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(alerts.bid_dates(text),expected)

    def test_energy(self):
        path='/bidweb/001/001002/001002001/20261215/aa.html'
        listing='<a href="{0}">编号</a><a href="{0}">储能电站公开招标</a>'.format(path)
        def run(scope):
            def get(url,timeout):
                if url.endswith(path):
                    return ('变更公告 暂无 招标范围 '+scope+' 投标人资格 储能消防 招标文件开始购买时间2026-12-15 10:00:00 '
                            '招标文件购买截止时间2026-12-19 16:00:00 投标截止时间2026-12-28 10:00:00')
                return listing
            return alerts.energy(get,str,dt.date(2026,12,15),re.compile('排除样例'))[0]
        self.assertFalse(run('道路修整'))
        hits=run('储能消防设备')
        self.assertEqual(len(hits),1)
        self.assertEqual(hits[0][1]['fileStart'],'2026-12-15 10:00')
        self.assertNotIn('reviewChange',hits[0][1])

    def test_monthly_intention_and_long_notice_keep_contact_tail(self):
        contact = '项目联系人：采购专员 电话：010-12345678转123'
        long_body = '微流控设备采购公告 招标文件要求 ' * 470 + contact + ' 监督电话：010-45678901'
        for limit in (4500, 4800, 6500):
            text = alerts.bid_excerpt(long_body, limit)
            self.assertIn(contact, text)
            self.assertLessEqual(len(text), limit)
            self.assertNotIn('监督电话', text)
            self.assertEqual(alerts.bid_excerpt(text, limit), text)
        for invalid in ('投诉联系人：示例 电话：010-12345678', '采购人信息 开户行：示例 电话：010-12345678',
                        '项目编号：12345678 附件1', '项目联系人 联系电话 预计采购时间 2027年1月'):
            self.assertFalse(alerts.bid_contact_block(invalid))

    def test_energy_contacts_stay_in_daily_body_not_in_index(self):
        path = '/bidweb/001/001002/001002001/20261215/b.html'
        def get(url, timeout):
            if url.endswith(path):
                return ('招标范围 储能消防设备 投标人资格 投标截止时间2026-12-28 10:00 '
                        '招 标 人：示例电站 地 址：示例路 联 系 人：采购专员 电 话：010-12345678 '
                        '招标代理机构：示例公司 联系人：代理专员 电话：010-23456789转123 '
                        '开户行：示例 账号：1234567890123456')
            return f'<a href="{path}">储能电站公开招标</a>'
        now = dt.datetime(2026, 12, 16, tzinfo=fetcher.project_sources.CN)
        hits, _ = alerts.energy(get, str, now.date(), re.compile('排除样例'))
        record, meta = hits[0]
        item = fetcher.project_sources.make_item(record, fetcher.stable_id, now, meta)
        self.assertIn('招标人：示例电站', item['full_text'])
        self.assertIn('代理专员', item['full_text'])
        self.assertNotIn('账号', item['full_text'])
        item['ai'] = fetcher.normalize_reader_ai(item)
        files = {}
        with patch.object(fetcher, '_write_data', side_effect=files.__setitem__), \
                patch.object(fetcher, 'load_companies', return_value=[]), \
                patch.object(fetcher, 'load_events', return_value=[]), patch.object(fetcher.Path, 'mkdir'):
            fetcher.save_all_data([item], {}, {}, update_opml=False)
        self.assertNotIn('采购专员', files[fetcher.ITEMS_INDEX_JSON])
        self.assertNotIn('010-23456789', files[fetcher.ITEMS_INDEX_JSON])
        self.assertIn('010-23456789转123', json.loads(files[fetcher.ITEMS_BODIES_JSON])[item['id']]['f'])
        self.assertIn('010-12345678', files[fetcher.ITEMS_JS])

    def test_short_university_contact_reuses_download(self):
        html = ('<p>微流控设备采购公告</p><p>采购人：示例大学</p><p>项目联系人：采购专员</p><p>电话：010-12345678</p>'
                '<footer>电话：010-34567890</footer>')
        item = dict(id='demo', title='微流控设备采购公告', url='https://example.org/notice',
                    project={'kind':'bid'}, ai={})
        with patch.object(fetcher, 'http_get', return_value=html.encode()) as get, \
                patch.object(fetcher, 'html_to_paragraphs', return_value='微流控设备采购公告'):
            self.assertTrue(fetcher._enrich_single_project_item(item))
            get.assert_called_once()
        self.assertIn('采购专员', item['full_text'])
        self.assertIn('010-12345678', item['full_text'])
        self.assertNotIn('010-34567890', item['full_text'])
        self.assertEqual(item['project']['buyer'], '示例大学')
        self.assertNotIn('采购专员', item['sum'])
        self.assertNotIn('010-12345678', item['ai']['card_summary'])
        self.assertEqual(alerts.bid_buyer('采购人信息 名 称：示例大学地址：示例路 联系电话：010-12345678'), '示例大学')

    def test_energy_partial_failure_is_visible(self):
        path = '/bidweb/001/001002/001002001/20261215/notice.html'
        def get(url, timeout):
            if url.endswith('/001001/moreinfo.html'):
                raise TimeoutError()
            if url.endswith(path):
                return '招标范围 储能消防设备 投标人资格 投标截止时间2026-12-28 10:00'
            return f'<a href="{path}">储能电站消防设备公开招标</a>' if url == alerts.ENERGY else ''
        hits, log = alerts.energy(get, str, dt.date(2026, 12, 16), re.compile('排除样例'))
        self.assertEqual((len(hits), log['failed'], log['status']), (1, 1, 'warn'))
        self.assertTrue(log['error'])

    def test_rollover(self):
        source=dict(id='ev_esie_2026',start_date='2026-03-16',end_date='2026-03-19',
                    url='https://example.org',kind='展会',topics=['cap'],priority='高')
        events=[source]
        def run(day):
            alerts.discover(events,lambda *a,**kw:'储能国际峰会暨展览会 首都国际会展中心 2027年3月16-19日',str,day)
        run(dt.date(2026,3,19))
        self.assertFalse(source['archived'])
        run(dt.date(2026,3,20))
        self.assertTrue(source['archived'])
        self.assertEqual(len(events),2)
        self.assertEqual(events[-1]['start_date'],'2027-03-16')
        alerts.discover(events,lambda *a,**kw:'',str,dt.date(2026,3,21))
        self.assertEqual(len(events),2)
        cies=[dict(id='ev_cies_2027',start_date='2027-03-31',end_date='2027-04-01',
                   url='https://example.org',kind='展会',topics=['cap'],priority='高')]
        logs=alerts.discover(cies,lambda *a,**kw:'储能大会 2027年3月31日~4月1日 杭州洲际酒店',str,dt.date(2026,12,16))
        self.assertEqual(logs[0]['status'],'ok')
        self.assertFalse(cies[0]['dateConflict'])

    def test_bid_noise_and_mof_regex(self):
        self.assertTrue(alerts.is_bid_noise('哈尔滨医科大学附属第六医院重症医学科医疗设备竞争性谈判公告'))
        self.assertTrue(alerts.is_bid_noise('西安市红会医院检验科、手术室购置设备一批项目竞争性磋商公告'))
        self.assertTrue(alerts.is_bid_noise('宁波市海曙区储能学校2026年政府采购意向'))
        self.assertTrue(alerts.is_bid_noise('四川省凉山州消防救援支队灭火救援装备采购项目'))
        self.assertFalse(alerts.is_bid_noise('北京大学光电微流控系统采购项目公开招标公告'))
        self.assertFalse(alerts.is_bid_noise('西安建筑科技大学多孔矿物材料智能制备与性能评价系统招标公告'))
        self.assertTrue(alerts.is_bid_noise('浙江大学医学院附属儿童医院2026年12月气体灭火装置检测更新政府采购意向'))
        self.assertIsNone(re.search(alerts.MOF_RE, '请登录财政部官网 www.mof.gov.cn 查看政策', re.I))
        self.assertIsNotNone(re.search(alerts.MOF_RE, '金属有机框架 MOFs 材料连续合成装置', re.I))

    def test_discover_invalid_then_cross_year_gb18030(self):
        events = [dict(id='ev_cies_2025', start_date='2025-03-01', end_date='2025-03-03',
                       url='https://example.org', kind='展会', topics=['cap'], priority='高')]
        page = '储能大会 杭州洲际酒店 2026年2月30日至3月1日 2026年12月30日至1月2日'
        raw = gzip.compress(page.encode('gb18030'))
        logs = alerts.discover(events, lambda *a, **kw: raw, bytes.decode, dt.date(2026, 1, 1))
        self.assertEqual(logs[0]['status'], 'ok')
        self.assertEqual((events[-1]['start_date'], events[-1]['end_date']), ('2026-12-30', '2027-01-02'))

    def test_ipb_failure_diagnostics_are_public_and_isolated(self):
        marker = 'sample-marker'
        url = f'https://{marker}@example.org/schedule?opt={marker}'
        cases = [
            (urllib.error.HTTPError(url, 429, marker, {}, None), 'HTTP 429'),
            (urllib.error.HTTPError(url, 503, marker, {}, None), 'HTTP 503'),
            (TimeoutError(marker), '超时'),
            (urllib.error.URLError(TimeoutError(marker)), '超时'),
            (urllib.error.URLError(socket.gaierror(marker)), '域名'),
            (urllib.error.URLError(ssl.SSLError(marker)), 'TLS'),
            (urllib.error.URLError(marker), '网络'),
            (RuntimeError(marker), '请求失败'),
            (b'\x1f\x8b', '解码'),
            (b'', '正文为空'),
            ('<script>sample-marker</script>', '正文为空'),
            ('sample-marker 上海世博展览馆', '会展名称'),
            ('sample-marker 粉体', '场馆'),
        ]
        for response, expected in cases:
            with self.subTest(expected=expected):
                def get(link, timeout):
                    if link != url:
                        return '电池技术交流会 深圳国际会展中心 2027年5月6-8日'
                    if isinstance(response, Exception):
                        raise response
                    return response

                ipb = dict(id='ev_ipb_2027', url=url, start_date='2027-08-02', end_date='2027-08-04',
                           checked='2026-12-01', archived=False)
                other = dict(id='ev_cibf_2027', url='https://example.org', start_date='2027-05-06', end_date='2027-05-08')
                events = [ipb.copy(), other]
                log, following = alerts.discover(events, get, bytes.decode, dt.date(2026, 12, 16))
                self.assertEqual((log['status'], log['count'], log['url']), ('error', 0, 'https://example.org/'))
                self.assertIn(expected, log['error'])
                self.assertNotIn(marker, json.dumps(log))
                self.assertEqual(events, [ipb, other])
                self.assertEqual((following['status'], other['checked']), ('ok', '2026-12-16'))

    def test_ipb_date_diagnostics(self):
        for dates, count, expected in [('2027年2月30-31日', 0, '未识别'),
                                       ('2027年8月6-8日', 1, '冲突'),
                                       ('2027年8月2-4日 2027年8月6-8日', 2, '多个')]:
            with self.subTest(dates=dates):
                events = [dict(id='ev_ipb_2027', url='https://example.org', start_date='2027-08-02', end_date='2027-08-04')]
                page = '粉体 上海世博展览馆 ' + dates
                log, = alerts.discover(events, lambda *a, **kw: page, str, dt.date(2026, 12, 16))
                self.assertEqual((log['status'], log['scanned'], log['count']), ('warn', count, 0))
                self.assertIn(expected, log['error'])
                self.assertNotIn('checked', events[0])

    def test_bead_search_requires_evidence_for_material(self):
        for keywords in (alerts.CCGP_KEYWORDS, alerts.ZCY_KEYWORDS):
            self.assertEqual(next(row[-2] for row in keywords if row[0] == '微球'), ['beads'])
        for text, expected in [('普通微球', []), ('PS 微球', ['ps']), ('导电粒子', ['ps']),
                               ('二氧化硅微球', ['silica']), ('球形硅微粉', ['silica'])]:
            with self.subTest(text=text):
                self.assertEqual(alerts.bid_topics(['beads'], text, ''), ['beads', *expected])

    def test_gas_fire_context(self):
        for title in ('银行气体灭火改造工程成交公告', '办公区气体灭火管网施工工程采购',
                      '图书馆气体灭火系统气瓶检测充装', '气体灭火设备采购公告'):
            with self.subTest(title=title):
                self.assertTrue(alerts.is_bid_noise(title))
                self.assertIsNone(re.search(alerts.TOPICS['cap'], title, re.I))
        for title in ('银行气体灭火改造工程', '配电柜消防气瓶充装项目', '医院七氟丙烷检测',
                      '储能柜气体灭火管网施工工程', '气体灭火系统钢瓶检验'):
            self.assertTrue(alerts.is_bid_noise(title, '现场配电柜'))
            self.assertNotIn('cap', alerts.bid_topics(['cap'], title, '现场配电柜'))
        for scene in ('全氟己酮', 'FK-5-1-12', '灭火微囊', '灭火贴片', '储能', '锂电', '电池包', '配电柜'):
            title = scene + '气体灭火设备采购公告'
            with self.subTest(title=title):
                self.assertFalse(alerts.is_bid_noise(title))
                self.assertRegex(title, alerts.TOPICS['cap'])

    def test_storage_search_and_watch_require_fire_evidence(self):
        title = '大功率储能模块充放电测试设备公开招标公告'
        self.assertEqual(alerts.bid_topics(['cap'], title, '谐波测试系统'), [])
        self.assertEqual(alerts.bid_topics(['equip', 'cap'], title, '充放电测试系统'), ['equip'])
        self.assertEqual(alerts.bid_topics([], title, '电池包气体灭火装置'), ['cap'])
        self.assertEqual(alerts.bid_topics(['cap'], '储能电站消防系统维护', ''), ['cap'])

    def test_amounts(self):
        cases = [
            ('预算金额（万元）：人民币 52.5', '预算52.5万元'),
            ('预算金额：人民币 3,920,000.00 元', '预算3920000.00元'),
            ('最高限价：人民币22万元', '最高限价22万元'),
            ('预算总金额（元）：5680000 预算金额（元）：1860000', '预算5680000元'),
            ('总中标金额 ￥363.000000 万元（人民币） 代理费按中标金额100万元以下计取', '中标363.000000万元'),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                amount = alerts.bid_amount(text, is_result='中标' in text)
                self.assertEqual(amount.replace(' ', '').replace(',', ''), expected)

    def test_corrected_budget_never_uses_obsolete_amount(self):
        for text in ('更正前：预算金额：34万元；更正后：预算金额：20万元',
                     '原预算金额（万元）：34，更正后预算金额（万元）：20',
                     '预算金额：34万元。现更正为：预算金额：20万元'):
            self.assertEqual(alerts.bid_amount(text), '预算 20 万元')
        self.assertEqual(alerts.bid_amount('更正前：预算金额：34万元；更正后：详见附件'), '')

    def test_plan_table_pairs_one_project_with_its_month_and_amount(self):
        table = ('<table><tr><th>采购项目名称</th><th>预算金额（万元）</th><th>预计采购时间</th></tr>'
                 '<tr><td>家具</td><td>90</td><td>2026年12月</td></tr>'
                 '<tr><td>微流控芯片</td><td>15.2</td><td>2027年1月</td></tr></table>')
        self.assertEqual(alerts.intention_fields(table, '微流控芯片采购意向'), ('2027-01', '预算 15.2 万元'))
        self.assertEqual(alerts.intention_fields(table, '采购意向'), ('', ''))
        self.assertEqual(alerts.intention_fields('采购项目名称：家具；预算金额（万元）：82；预计采购时间：2026-12；'
                                                 '采购项目名称：微球；预算金额（元）：50000；预计采购时间：2027-03',
                                                 '微球采购意向'), ('2027-03', '预算 50000 元'))
        self.assertEqual(alerts.intention_fields('预计采购时间 2027-13'), ('', ''))
        self.assertEqual(alerts.bid_amount('最高投标限价（人民币）：2.5亿元'), '最高限价 2.5 亿元')
        self.assertEqual(alerts.bid_amount('总成交金额 ￥178.21 万元（人民币）', True), '成交 178.21 万元')
        for text in ('预算金额（元）：25万元', '预算金额（元）：12 345', '预算金额（万元）：2027年1月',
                     '预算金额（元）：15万', '预算金额：约2套', '预算金额（万元）：10%'):
            with self.subTest(text=text):
                self.assertEqual(alerts.bid_amount(text), '')

    def test_campus_procurement_list_paths_and_topics(self):
        ps = fetcher.project_sources
        today = dt.date(2026, 12, 21)
        samples = [
            ('/hwcggg/index.htm', '/hwcggg/ab12.htm', '微通道玻璃反应器采购公告', ['equip']),
            ('/xjtycg/cggg.htm', '/info/1075/101.htm', '微反实验装置采购公告', ['equip']),
            ('/zfcg/cggg.htm', '/info/1114/102.htm', '多孔矿物材料制备设备招标公告', ['mof']),
            ('/sbl/list.htm', '/2026/1210/c4612a201/page.htm', '纳米粒度仪快速采购公告', ['silica', 'beads']),
            ('/sbl_4617/list.htm', '/2026/1210/c4617a202/page.htm', '气体吸附分析仪成交公告', ['mof']),
        ]
        for suffix, link, title, expected in samples:
            with self.subTest(suffix=suffix):
                src = next(s for s in ps.LISTS if s[1].endswith(suffix))
                def row(href, name, day='2026-12-10'):
                    return f'<li><a href="{href}">{name}</a><span>{day}</span></li>'
                page = (row(link, title) + row('https://example.org'+link, title) + row('/other', title)
                        + row(link, title, '2026-02-30') + row(link, '微通道换热器采购公告')
                        + row(link, '气体灭火钢瓶检测采购公告') + row(link, '通用储能电站采购公告'))
                _, hits = ps.listing(page.encode(), src, today)
                item, = [ps.make_item(h, fetcher.stable_id, dt.datetime.now(ps.CN)) for h in hits]
                self.assertEqual((item['title'], item['project']['topics']), (title, expected))
                self.assertTrue(item['url'].endswith(link))
        self.assertFalse(ps.TOPIC.search('微通道玻璃反应器采购公告'))

    def test_official_equipment_search_and_fire_relevance(self):
        for keywords in (alerts.CCGP_KEYWORDS, alerts.ZCY_KEYWORDS):
            patterns = {row[0]: row[-1] for row in keywords}
            for kw, phrase in [('微通道', '微通道玻璃反应器'), ('微反应器', '连续流微反应器'),
                               ('器官芯片', '器官芯片培养系统'), ('微液滴', '微液滴高通量筛选系统'),
                               ('微全流控', '微全流控制备模块'), ('微反实验装置', '高压微反实验装置')]:
                self.assertTrue(alerts._search_candidate(phrase+'采购公告', '', patterns[kw]))
            self.assertFalse(alerts._search_candidate('微通道换热器采购公告', '', patterns['微通道']))
            self.assertFalse(alerts._search_candidate('储能模块充放电测试设备采购公告', '', patterns['储能']))
            self.assertTrue(alerts._search_candidate('储能电站消防设备招标公告', '', patterns['储能']))

    def test_campus_mirrors_keep_rebids_and_award_separate(self):
        def item(host, path):
            link = f'https://{host}.sdju.edu.cn/2026/0915/{path}/page.htm'
            return dict(url=link, id=fetcher.stable_id(link), title='微通道反应系统快速采购公告',
                        date='2026-09-15', project=dict(kind='bid'))
        first = item('www', 'c7235a100')
        fresh = [item('zbb', 'c4612a100'), item('zbb', 'c4612a101'), item('zbb', 'c4617a102')]
        fresh[-1]['title'] = '微通道反应系统快速采购成交公告'
        merged, added = fetcher.merge_items([first], fresh)
        self.assertEqual((len(merged), added), (3, 2))
        first['project']['primary'] = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202609/t20260915_12345.htm'
        self.assertEqual(fetcher._bid_key(first), alerts.ccgp_key(first['project']['primary']))
        text = '快速采购项目，编号为：DEMO-123。经评审，确定示例仪器有限公司为成交单位，成交价格为174380元。'
        self.assertEqual(alerts.bid_number(text), 'DEMO-123')
        self.assertEqual(alerts.bid_supplier(text), '示例仪器有限公司')
        self.assertEqual(alerts.bid_amount(text, True), '成交 174380 元')
        self.assertEqual(alerts.bid_amount(text), '')
        self.assertEqual(alerts.bid_supplier('拟推荐示例仪器有限公司为成交候选人'), '')

    def test_supplier_after_price_column(self):
        title = '序号 中标（成交）金额(元) 中标供应商名称 中标供应商地址 评审总得分 '
        row = '1 总价：180000（元） 示例仪器有限责任公司 示例路 82.74'
        self.assertEqual(alerts.bid_supplier(title + row), '示例仪器有限责任公司')
        self.assertEqual(alerts.bid_supplier(title + '无有效报价，代理机构：示例公司'), '')
        self.assertEqual(alerts.bid_supplier(row), '')

    def test_ccgp_error_reason_does_not_echo_block_page_or_exception(self):
        for value, expected in [('您的访问过于频繁 私有标记', '访问频繁'),
                                (TimeoutError('私有标记'), '超时'),
                                (urllib.error.HTTPError('https://example.org', 403, '私有标记', {}, None), 'HTTP 403')]:
            def get(*args, **kwargs):
                if isinstance(value, Exception):
                    raise value
                return value
            _, log = alerts.ccgp(get, str, dt.date(2026, 12, 21), re.compile('排除样例'), sleep_fn=lambda _: None)
            self.assertEqual(log['failed'], 2)
            self.assertIn(expected, log['error'])
            self.assertNotIn('私有标记', str(log))

    def test_ccgp_wrapped_title_and_verification_page(self):
        path = '//www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261217_123.htm'
        page = ('<li><a href="https://example.org/">说明</a>'
                f'<h3><a href = "{path}?ref=home#top"><b>微流控</b>设备采购</a></h3>采购单位</li>'
                '<li><a href="https://www.ccgp.gov.cn.example.org/cggg/test.htm">不可信来源</a></li>')
        rows = alerts._ccgp_blocks(page)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 'http:' + path)
        self.assertIn('微流控', rows[0][1])
        self.assertIn('采购单位', rows[0][2])
        with self.assertRaises(alerts._IncompleteSearchPage):
            alerts._ccgp_blocks('<script>验证码</script>共找到1条')
        with self.assertRaises(alerts._VerificationPage):
            alerts._ccgp_blocks('请输入验证码')
        self.assertEqual(alerts._ccgp_blocks('<script>验证码</script>共找到0条'), [])

    def test_ccgp_recovers_only_failed_search_pages_after_the_other_terms(self):
        link = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261217_123.htm'
        delays, seen = [], []
        def get(url, **kwargs):
            if url == link:
                return '项目编号：TEST-123 采购人：示例学校 投标截止时间：2027年1月10日 10:00'
            seen.append(url)
            if len(seen) == 1:
                raise ConnectionResetError()
            if len(seen) == 3:
                return '<html></html>'
            if url == seen[0]:
                return f'<li><a href="{link}">器官芯片采购公告</a></li>'
            return '共找到0条记录'
        terms = [('器官芯片', 1, 1, ['equip'], '器官芯片'), *alerts.CCGP_KEYWORDS[:3]]
        with patch.object(alerts, 'CCGP_KEYWORDS', terms):
            rows, log = alerts.ccgp(get, str, dt.date(2026, 12, 21), re.compile('排除样例'), sleep_fn=delays.append)
        self.assertEqual((len(seen), seen[-2:]), (6, [seen[0], seen[2]]))
        self.assertEqual(delays[-3:], [12, 12, 1.5])
        self.assertEqual((log['status'], log['failed'], log['retried'], log['recovered']), ('ok', 0, 2, 2))
        self.assertEqual([record[3] for record, _ in rows], [link])

    def test_ccgp_does_not_retry_access_restrictions_or_permanent_errors(self):
        for error in (403, 429, '您的访问过于频繁', '请求验证', '验证码'):
            calls = []
            def get(url, **kwargs):
                calls.append(url)
                if len(calls) != 1:
                    return '共计0条'
                if isinstance(error, int):
                    raise urllib.error.HTTPError(url, error, '', {}, None)
                return error
            with patch.object(alerts, 'CCGP_KEYWORDS', alerts.CCGP_KEYWORDS[:2]):
                _, log = alerts.ccgp(get, str, dt.date(2026, 12, 21), re.compile('排除样例'), sleep_fn=lambda _: None)
            self.assertEqual((len(calls), log['status'], log['failed']), (2, 'warn', 1))
            self.assertNotIn('retried', log)

    def test_ccgp_rate_limit_cancels_queued_retries(self):
        calls = []
        def get(url, **kwargs):
            calls.append(url)
            if len(calls) == 1:
                raise TimeoutError()
            if len(calls) == 3:
                raise urllib.error.HTTPError(url, 429, '', {}, None)
            return '共找到0条'
        with patch.object(alerts, 'CCGP_KEYWORDS', alerts.CCGP_KEYWORDS[:4]):
            _, log = alerts.ccgp(get, str, dt.date(2026, 12, 21), re.compile('排除样例'), sleep_fn=lambda _: None)
        self.assertEqual((len(calls), log['failed']), (4, 2))
        self.assertNotIn('retried', log)

    def test_ccgp_transient_failure_stays_bounded(self):
        calls = []
        def get(url, **kwargs):
            calls.append(url)
            return '共计0条' if len(calls) % 2 == 0 and len(calls) <= 6 else ''
        with patch.object(alerts, 'CCGP_KEYWORDS', alerts.CCGP_KEYWORDS[:6]):
            _, log = alerts.ccgp(get, str, dt.date(2026, 12, 21), re.compile('排除样例'), sleep_fn=lambda _: None)
        self.assertEqual((len(calls), log['failed'], log['retried'], log['recovered']), (8, 3, 2, 0))
        self.assertIn('熔断', log['error'])

    def test_overseas_circuit_breakers(self):
        today, excluded = dt.date(2026, 12, 16), re.compile('排除样例')
        for site in ('ccgp', 'zcy'):
            with self.subTest(site=site):
                calls, waits = [], []
                def blocked(url, *args, **kwargs):
                    calls.append(url)
                    if len(calls) == 1:
                        return '<html>blocked</html>' if site == 'ccgp' else {}
                    raise TimeoutError()
                if site == 'ccgp':
                    hits, log = alerts.ccgp(blocked, str, today, excluded, sleep_fn=waits.append)
                else:
                    hits, log = alerts.zcy_intentions(today, excluded, http_fn=blocked, sleep_fn=waits.append)
                self.assertEqual(hits, [])
                self.assertEqual(len(calls), 2)
                self.assertEqual(len(waits), 1)
                self.assertEqual(log['status'], 'warn')
                self.assertIn('海外IP', log['error'])
                self.assertIn('熔断', log['error'])

    def test_ccgp_watch_open_only(self):
        def prior(i, title='微流控设备采购公告', deadline='2026-12-17'):
            url = f'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202611/t20261115_{12345678+i}.htm'
            return dict(url=url, title=title, date='2026-11-15',
                        project=dict(kind='bid', primary=url, topics=['equip'], checked='2026-12-10', deadline=deadline))
        skipped = [prior(20, deadline='2026-12-15'), prior(21, '微流控设备中标公告'), prior(22, '微流控设备更正公告')]
        active = [prior(i) for i in range(8)]
        visited = []
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                return '<div class="vT-srch-result-list">共找到0条记录</div>'
            visited.append(url)
            return ('微流控设备采购公告 采购单位：示例大学 预算金额（万元）：人民币52 '
                    '投标截止时间：2026年12月24日 10:00 ' + '微流控设备参数 ' * 800 + '项目联系人：采购组 电话：010-12345678')
        hits, log = alerts.ccgp(get, str, dt.date(2026, 12, 16), re.compile('排除样例'),
                                previous=skipped + active, sleep_fn=lambda _: None)
        self.assertEqual(log['status'], 'ok')
        self.assertTrue(0 < len(visited) <= 6)
        self.assertTrue(set(visited) <= {row['url'] for row in active})
        self.assertTrue(all('010-12345678' in meta['_body'] for _, meta in hits))
        self.assertEqual(len(hits), len(visited))
        self.assertEqual(hits[0][1]['deadline'], '2026-12-24 10:00')
        self.assertEqual(hits[0][1]['amount'].replace(' ', ''), '预算52万元')

    def test_ccgp_seen_links_use_only_rotating_watch_quota(self):
        base = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261214_'
        links = [base + str(i) + '.htm' for i in range(12)]
        title = '微流控设备采购公告'
        prior = [dict(title=title, url=url, date='2026-12-14',
                      project=dict(kind='bid', topics=['equip'], deadline='2026-12-24')) for url in links[:8]]
        # 检索结果中夹杂已入库的旧链接、协议不同的转载及重复项。
        page = ''.join(f'<li><a href="{url}">{title}</a></li>' for url in
                       [links[0].replace('https:', 'http:'), *links, links[-1]])
        visited = []
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                return page
            visited.append(url)
            return '采购单位：示例大学 投标截止时间：2026年12月24日 10:00'
        watches = []
        for day in (16, 17):
            visited.clear()
            hits, log = alerts.ccgp(get, str, dt.date(2026, 12, day), re.compile('排除样例'),
                                    previous=prior, sleep_fn=lambda _: None)
            self.assertEqual((log['status'], len(visited), len(hits)), ('ok', 10, 10))
            self.assertEqual(visited[:4], links[8:])
            self.assertEqual(len(set(visited)), 10)
            watches.append(set(visited[4:]))
        self.assertNotEqual(*watches)
        self.assertTrue(set.union(*watches) <= set(links[:8]))

    def test_ccgp_round_robin_prioritizes_new_notices_over_results(self):
        base = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261214_'
        keywords = [(f'kw{i}', 1, 1, ['equip'], '微流控') for i in range(6)]
        visited = []
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                group = re.search(r'kw=(kw\d)', url)[1]
                labels = ['中标公告', '成交公告', '更正公告', '采购公告', '招标公告', '磋商公告']
                return ''.join(f'<li><a href="{base}{group}_{i}.htm">微流控{label}</a></li>'
                               for i, label in enumerate(labels))
            visited.append(re.search(r'_(kw\d)_', url)[1])
            return '采购单位：示例大学 投标截止时间：2026年12月24日'
        with patch.object(alerts, 'CCGP_KEYWORDS', keywords):
            hits, log = alerts.ccgp(get, str, dt.date(2026, 12, 16), re.compile('排除样例'), sleep_fn=lambda _: None)
        self.assertEqual((log['status'], len(hits)), ('ok', 18))
        self.assertEqual(visited, [kw[0] for kw in keywords] * 3)
        self.assertEqual(sum('更正' in row[1] for row, _ in hits), 6)
        self.assertFalse(any(alerts.is_bid_result(row[1]) for row, _ in hits))

    def test_ccgp_extra_focused_bids_take_spare_slots_before_awards(self):
        base = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261214_'
        keywords = [(f'kw{i}', 1, 1, ['equip'], '微流控|微反实验装置|吸附') for i in range(5)]
        visited = []
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                group = int(re.search(r'kw=kw(\d)', url)[1])
                labels = ['微流控中标公告'] * 4 if group else [
                    *['微流控采购公告'] * 4, '微流控采购更正公告', '微反实验装置招标公告', '吸附采购公告']
                rows = ''.join(f'<li><a href="{base}{group}{i}.htm">{label}</a></li>' for i, label in enumerate(labels))
                if group == 1:
                    mirror = base.replace('https:', 'http:') + '04.htm'
                    rows += f'<li><a href="{mirror}">微流控采购更正公告</a></li>'
                return rows
            visited.append(alerts.ccgp_key(url))
            return '采购单位：示例大学 投标截止时间：2026年12月24日'
        with patch.object(alerts, 'CCGP_KEYWORDS', keywords):
            hits, _ = alerts.ccgp(get, str, dt.date(2026, 12, 16), re.compile('排除样例'), sleep_fn=lambda _: None)
        self.assertEqual((len(visited), len(set(visited)), len(hits)), (18, 18, 18))
        self.assertEqual({row[1] for row, _ in hits[:6]}, {'微流控采购公告', '微流控采购更正公告', '微反实验装置招标公告'})
        self.assertTrue(all(alerts.is_bid_result(row[1]) for row, _ in hits[6:]))

    def test_ccgp_watch_fills_recent_cutoffs_without_downgrading_dates(self):
        def prior(i, **fields):
            link = f'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261214_{i}.htm'
            return dict(url=link, title='微流控设备采购公告', date='2026-12-14', project=dict(kind='bid', **fields))
        recent = prior(1)
        expired = dict(prior(2), date='2026-10-01')
        for old in (prior(3, deadline='2026-12-24 10:00'),
                    prior(4, deadline='2026-12-24', fileEnd='2026-12-19')):
            visited = []
            def get(url, **kwargs):
                if url.startswith(alerts.CCGP_SEARCH):
                    return '共找到0条记录'
                visited.append(url)
                return '采购单位：示例大学 投标截止时间：2026年12月24日'
            hits, log = alerts.ccgp(get, str, dt.date(2026, 12, 16), re.compile('排除样例'),
                                    previous=[recent, expired, old], sleep_fn=lambda _: None)
            self.assertEqual(set(visited), {recent['url'], old['url']})
            self.assertEqual((log['status'], log['failed']), ('warn', 1))
            self.assertEqual([(r[3], p['deadline']) for r, p in hits], [(recent['url'], '2026-12-24')])

    def test_ccgp_requires_context_in_detail(self):
        titles = ['气体灭火系统采购公告', '气体灭火设备采购公告', '办公区气体灭火管网施工工程采购公告']
        base = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261214_'
        details = ['采购单位：示例银行 采购内容：办公楼常规设备', '采购内容：电池包消防 预算金额：人民币 3 万元']
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                return ''.join(f'<li><a href="{base}{i}.htm">{title}</a></li>' for i, title in enumerate(titles))
            return '项目编号：SAMPLE-01 ' + details[int(url[-5])]
        hits, log = alerts.ccgp(get, str, dt.date(2026, 12, 16), re.compile('排除样例'), sleep_fn=lambda _: None)
        self.assertEqual(log['status'], 'ok')
        self.assertEqual([hit[0][1] for hit in hits], [titles[1]])
        self.assertEqual(hits[0][1]['topics'], ['cap'])
        self.assertEqual(hits[0][1]['amount'], '预算 3 万元')

    def test_circuit_resets_on_valid_empty_page(self):
        responses = iter([{}, {'result': {'data': {'data': []}}}, {}, {}])
        calls = []
        def call(*args):
            calls.append(1)
            return next(responses)
        _, log = alerts.zcy_intentions(dt.date(2026, 12, 16), re.compile('排除样例'),
                                       http_fn=call, sleep_fn=lambda _: None)
        self.assertEqual(len(calls), 4)
        self.assertEqual(log['failed'], 3)
        self.assertEqual(log['status'], 'warn')

    def test_invalid_lists_and_incomplete_watch_do_not_refresh(self):
        today, excluded = dt.date(2026, 12, 16), re.compile('排除样例')
        for source in ('ccgp', 'zcy'):
            calls, waits = [], []
            def blocked(*args, **kwargs):
                calls.append(1)
                if source == 'ccgp':
                    return '<li><a href="/login">请求验证</a></li>'
                return {'result': {'data': {'data': [{'title': '请求验证'}]}}}
            if source == 'ccgp':
                hits, log = alerts.ccgp(blocked, str, today, excluded, sleep_fn=waits.append)
            else:
                hits, log = alerts.zcy_intentions(today, excluded, http_fn=blocked, sleep_fn=waits.append)
            self.assertEqual((len(calls), len(waits), hits, log['status']), (2, 1, [], 'warn'))
            self.assertIn('熔断', log['error'])

        link = 'http://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261213_123.htm'
        prior = dict(title='微流控设备采购公告', url='https://example.org/1',
                     project=dict(kind='bid', primary=link, deadline='2026-12-24'))
        visited = []
        def get(url, **kwargs):
            if url.startswith(alerts.CCGP_SEARCH):
                return '共找到0条记录'
            visited.append(url)
            return '项目编号：ABC-123 采购单位：示例大学'
        hits, log = alerts.ccgp(get, str, today, excluded, previous=[prior, dict(prior, project={
            'kind': 'bid', 'primary': link.replace('http:', 'https:'), 'deadline': '2026-12-24'})],
            sleep_fn=lambda _: None)
        self.assertEqual(len(visited), 1)
        self.assertEqual(alerts.ccgp_key(visited[0]), alerts.ccgp_key(link))
        self.assertEqual((hits, log['status'], log['failed']), ([], 'warn', 1))

    def test_zcy_intentions(self):
        ts_recent = int(dt.datetime(2026, 12, 5, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp() * 1000)
        def fake_http(url, payload=None, timeout=12):
            if '/portal/category' in url:
                if payload.get('keyword') == '微流控':
                    return {'result': {'data': {'data': [
                        {'articleId': 'a1', 'title': '某大学微流控芯片合成系统采购意向', 'publishDate': ts_recent},
                        {'articleId': 'a2', 'title': '某大学过期微流控设备采购意向', 'publishDate': ts_recent},
                    ]}}}
                return {'result': {'data': {'data': []}}}
            if 'articleId=a1' in url:
                return {'result': {'data': {
                    'author': '示例大学',
                    'content': '<p>采购单位 示例大学 预算金额（元） 850000.00 预计采购时间 2027年01月 采购需求概况 微流控合成仪 1套</p><p>预算金额（万元） 20</p>' + '<p>技术要求说明</p>' * 800 + '<p>联系人：采购组 联系电话：010-12345678</p>',
                }}}
            return {'result': {'data': {
                'author': '示例大学',
                'content': '<p>采购单位 示例大学 预算金额（元） 300000.00 预计采购时间 2026年10月 采购需求概况 旧意向</p>',
            }}}
        hits, log = alerts.zcy_intentions(dt.date(2027, 1, 1), re.compile('排除样例'),
                                          http_fn=fake_http, sleep_fn=lambda _: None)
        self.assertEqual(log['status'], 'ok')
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][1]['buyer'], '示例大学')
        self.assertIn('010-12345678', hits[0][1]['_body'])
        self.assertIn('2027-01', hits[0][1]['credit'])
        self.assertEqual(hits[0][1]['planMonth'], '2027-01')
        self.assertEqual(hits[0][1]['amount'].replace(' ', ''), '预算850000.00元')

    def test_review_only_later_notices_for_active_original(self):
        now = dt.datetime(2026, 12, 16, 12)
        def bid(title, day='2026-12-10', **fields):
            return dict(title=title, date=day, project=dict(kind='bid', number='A-001', **fields))

        for suffix in ('中标公告', '成交公告', '结果公告', '结果公示', '废标', '流标公告',
                       '结果更正公告', '终止公告', '合同公告', '更正公告', '澄清公告', '延期公告'):
            with self.subTest(suffix=suffix):
                original = bid('设备公开招标公告', deadline='2026-12-22')
                notice = bid('设备' + suffix, '2026-12-12', reviewChange=True)
                others = [bid('设备第二次招标公告', '2026-12-14', reviewChange=True),
                          bid('设备采购意向', reviewChange=True),
                          bid('设备询价公告', deadline='2026-12-16 11:30', reviewChange=True)]
                unrelated = bid('其他采购公告')
                unrelated['project']['number'] = 'B-002'
                fetcher.update_bid_reviews([original, notice, unrelated, *others], now)
                self.assertTrue(original['project']['reviewChange'])
                for row in [notice, unrelated, *others]:
                    self.assertNotIn('reviewChange', row['project'])
                self.assertEqual(bool(original['project'].get('closedByNotice')),
                                 suffix not in ('更正公告', '澄清公告', '延期公告'))

    def test_legacy_plan_and_primary_result_review(self):
        def bid(title, **fields):
            return dict(title=title, date='2026-12-01', project=dict(kind='bid', number='a-123', **fields))
        plan = bid('设备采购意向', credit='预计采购时间 2027-01（提前备标意向）', reviewChange=True)
        original = bid('设备公开招标', deadline='2027-01-02 9:00')
        original['full_text'] = '预算金额（万元）：人民币12'
        notice = bid('设备采购', primary='https://example.org/cjgg/1', reviewChange=True)
        notice['full_text'] = '总成交金额 ￥11 万元'
        notice['date'] = '2026-12-28'
        notice['project']['number'] = ' A-123 '
        change = bid('采购更正公告', reviewChange=True)
        change['full_text'] = '结果类型：废标'
        expired = bid('领标已结束', fileEnd='2027-01-01 9:00', reviewChange=True)
        standalone = bid('设备招标公告', inlineChange=True, reviewChange=True)
        standalone['project'].pop('number')
        now = dt.datetime(2027, 1, 1, 10)
        rows = [plan, original, notice, change, expired, standalone]
        fetcher.update_bid_reviews(rows, now)
        self.assertEqual(plan['project']['planMonth'], '2027-01')
        self.assertEqual(original['project']['amount'], '预算 12 万元')
        self.assertEqual(notice['project']['amount'], '成交 11 万元')
        self.assertEqual([x for x in rows if x['project'].get('reviewChange')], [original])
        self.assertTrue(original['project']['closedByNotice'])
        self.assertTrue(change['project']['closedByNotice'])
        fetcher.update_bid_reviews([original], now)
        self.assertNotIn('reviewChange', original['project'])
        self.assertNotIn('closedByNotice', original['project'])

    @unittest.skipUnless(shutil.which('node'), '需要 Node 校验前端状态')
    def test_bid_status_china_month_boundary(self):
        html = (fetcher.ROOT / 'index.html').read_text(encoding='utf-8')
        js = html[html.index('const cnDay='):html.index('function inBidWindow(')]
        js += """
const assert = require('node:assert/strict');
const zhTitle = it => it.title;
const row = {title:'采购意向',date:'2026-12-01',project:{planMonth:'2027-01'}};
const status = ts => bidStatus(row,Date.parse(ts))[0];
assert.equal(status('2026-12-31T15:59Z'),'plan');
assert.equal(status('2026-12-31T16:00Z'),'plan');
assert.equal(status('2027-01-31T15:59Z'),'plan');
assert.equal(status('2027-01-31T16:00Z'),'closed');
row.project.reviewChange=true;
assert.equal(status('2027-01-01T00:00Z'),'plan');
row.date='2027-01-29';
assert.equal(status('2027-01-31T16:00Z'),'closed');
row.project={};
assert.equal(status('2027-01-31T16:00Z'),'plan');
assert.equal(status('2027-03-01T16:00Z'),'closed');
row.title='设备采购结果公示';
assert.equal(status('2027-01-31T16:00Z'),'result');
row.title='采购澄清公告';
row.project.deadline='2027-01-31 14:00';
assert.equal(status('2027-01-31T16:00Z'),'closed');
row.title='设备采购';
row.project={deadline:'2027-02-01 9:30',fileEnd:'2027-02-01 9:00'};
assert.equal(status('2027-02-01T00:30Z'),'open');
assert.equal(status('2027-02-01T01:30Z'),'closed');
for(const [path,expected] of [['cjgg','result'],['fbgg','closed'],['gzgg','change']]){
  row.project.primary='https://example.org/'+path+'/1';
  assert.equal(status('2027-02-01T00:30Z'),expected);
}
"""
        subprocess.run(['node', '-'], input=js.encode(), check=True)

    def test_rss_signal_filter(self):
        for text in ('thermoforming', 'thermof-123', 'xxmofs', 'mof.gov.cn', 'www.mof.gov.cn'):
            self.assertFalse(fetcher._rss_signal(text, ['mof', 'mofs', 'mof-']))
        feeds = json.loads(fetcher.CONFIG_PATH.read_text(encoding='utf-8'))['sources']['rss_feeds']
        for keyword, titles, wanted in [
            ('zif-8', ['thermoforming 采购', '访问 mof.gov.cn 采购', 'MOF-801 采购',
                       'MOFs 采购', 'MOF材料采购', 'MOF材料研究'], [2, 3, 4]),
            ('全氟己酮', ['气体灭火系统采购', '配电柜气体灭火采购', '灭火贴片采购'], [1, 2]),
        ]:
            feed = next(f for f in feeds if keyword in f.get('signal_any', []) and '采购招标' in f['tags'])
            xml = '<rss><channel>' + ''.join(f'<item><title>{t}</title></item>' for t in titles) + '</channel></rss>'
            with patch.object(fetcher, 'http_get', return_value=xml.encode()):
                rows, log = fetcher.fetch_single_rss(dict(feed, fetch_fulltext=False))
            self.assertEqual(log['status'], 'ok')
            self.assertEqual([x['title'] for x in rows], [titles[i] for i in wanted])

    def test_same_title_different_links_and_reposted_watch(self):
        sources = fetcher.project_sources
        title = '示例大学微流控实验设备公开招标公告'
        base = 'https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261210_'
        links = [base + '1.htm', base + '2.htm', base.replace('https:', 'http:') + '1.htm']
        hits = [(('2026-12-10', title, '政采网', url, 'bid', '中国政府采购网'),
                 dict(checked='2026-12-16', primary=url, deadline='2026-12-23')) for url in links]
        with patch.multiple(sources, LISTS=[], NEWS=[], EXTRA_NEWS=[]), \
                patch.object(alerts, 'energy', return_value=([], {})), \
                patch.object(alerts, 'ccgp', return_value=(hits, {})), \
                patch.object(alerts, 'zcy_intentions', return_value=([], {})):
            incoming, _ = sources.collect(None, fetcher.stable_id, re.compile('排除样例'))
        self.assertEqual(len(incoming), 2)
        old = dict(id='prior', title=title, url='https://example.org/reprint', notes='保留',
                   project=dict(kind='bid', primary=links[-1], deadline='2026-12-20'))
        merged, added = fetcher.merge_items([old], incoming)
        self.assertEqual((len(merged), added), (2, 1))
        updated = next(x for x in merged if x['id'] == 'prior')
        self.assertEqual(updated['project']['deadline'], '2026-12-23')
        self.assertEqual(updated['notes'], '保留')

    def test_watch_updates_public_summary_without_losing_user_fields(self):
        def row(text, **fields):
            return dict(id='1', title='设备采购公告', url='https://example.org', full_text=text,
                        sum=text, ai=dict(model='公开来源摘要', abstract_zh=text, card_summary=text),
                        project=dict(kind='bid', origin='中国政府采购网', checked='2026-12-16', **fields))
        old = dict(row('原文', amount='预算 5 万元', deadline='2026-12-20'), notes='批注', star=True)
        new = row('新正文', deadline='2026-12-28')
        rows, added = fetcher.merge_items([old], [new])
        self.assertEqual(added, 0)
        updated = rows[0]
        self.assertEqual(updated['full_text'], '新正文')
        self.assertTrue(updated['star'])
        self.assertEqual(updated['notes'], '批注')
        self.assertIn('预算 5 万元', updated['sum'])
        self.assertIn('2026-12-28', updated['sum'])
        self.assertEqual(updated['sum'], updated['ai']['card_summary'])

    def test_public_writes_check_before_persisting(self):
        with patch.object(fetcher.EXCLUDED_ITEM_RE, 'search', return_value=True), \
                patch.object(fetcher.Path, 'write_text') as write, \
                patch.object(fetcher.Path, 'exists', return_value=False), \
                patch.object(fetcher.Path, 'mkdir'):
            for fn, args in ((fetcher.save_local_config, ({},)), (fetcher.save_companies, ([],)),
                             (fetcher.save_opml, ({},)), (fetcher.save_all_data, ([], {}, {}))):
                with self.subTest(function=fn.__name__), self.assertRaises(ValueError):
                    fn(*args)
            write.assert_not_called()

    def test_read_failure_does_not_simulate_empty_data(self):
        for payload in ('{', '{}', '[null]'):
            with patch.object(fetcher.Path, 'read_text', return_value=payload), self.assertRaises(ValueError):
                fetcher.load_items()
        with patch.object(fetcher.Path, 'read_text', side_effect=PermissionError), self.assertRaises(PermissionError):
            fetcher.load_items()
        with patch.object(fetcher.Path, 'read_text', return_value='[]'):
            self.assertEqual(fetcher.load_items(), [])

    def test_refresh_rejects_stale_url_and_filtered_bid(self):
        one = dict(id='a', url='https://example.org/1', title='展示')
        two = dict(id='b', title='办公楼气体灭火气瓶检测充装', project=dict(kind='bid'))
        new = dict(one, url='https://example.org/2', notes='保留')
        rows = fetcher._merge_during_refresh([one, two], [dict(one, full_text='旧地址正文')],
                                             [new, dict(two, star=True)])
        self.assertEqual(rows, [new])

    def test_refresh_reconciles_concurrent_edits(self):
        lock = threading.Lock()
        old = [dict(id='one', title='原条目', notes='', star=False), dict(id='two', title='待删除')]
        latest = [dict(old[0], star=True, notes='新批注'), dict(id='three', title='手工新增')]
        def source(*args):
            self.assertFalse(lock.locked())
            return [], []
        def enrich(items, max_items, **kwargs):
            self.assertFalse(lock.locked())
            items[0]['full_text'] = '新正文'
        def save(items, meta, cfg, **kw):
            self.assertTrue(lock.locked())
            by_id = {x['id']: x for x in items}
            self.assertEqual(set(by_id), {'one', 'three'})
            self.assertEqual(by_id['one']['notes'], '新批注')
            self.assertTrue(by_id['one']['star'])
            self.assertEqual(by_id['one']['full_text'], '新正文')
            self.assertEqual(meta['last_sync'], 'sync')
            self.assertEqual(meta['total_items'], 2)

        with ExitStack() as stack:
            def stub(name, **kwargs):
                return stack.enter_context(patch.object(fetcher, name, **kwargs))
            for name in ('fetch_openalex_queries', 'fetch_openalex_scholars', 'fetch_openalex_journals',
                         'fetch_pubmed', 'fetch_clinical_trials', 'fetch_huggingface_papers',
                         'fetch_github_repos', 'fetch_all_rss'):
                stub(name, side_effect=source)
            stack.enter_context(patch.object(fetcher.project_sources, 'collect', side_effect=source))
            stub('load_items', side_effect=[old, latest])
            stub('load_events', return_value=[])
            stub('load_meta', return_value={'last_sync': 'sync'})
            stub('load_config', return_value={'app': {}})
            stub('enrich_project_items', side_effect=enrich)
            stub('_build_local_zh_summary', return_value={})
            write = stub('save_all_data', side_effect=save)
            fetcher.run_fetch_pipeline(do_ai=False, data_lock=lock)
            write.assert_called_once()
        self.assertFalse(lock.locked())


if __name__ == '__main__':
    unittest.main()
