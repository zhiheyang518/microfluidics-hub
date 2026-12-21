"""静态模式下的个人改动、常用筛选和原文保护。所有测试仅操作临时浏览器上下文。"""
import unittest
from pathlib import Path

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "需要 Playwright 与 Chromium 浏览器")
class LocalDeskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        for channel in ("chrome", "msedge", None):
            try:
                cls.browser = runner.chromium.launch(channel=channel)
                break
            except Error:
                continue
        else:
            raise unittest.SkipTest("没有可用的浏览器")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = page = self.browser.new_page(viewport={"width": 375, "height": 812})
        self.addCleanup(page.close)
        self.errors = []
        page.on("pageerror", lambda err: self.errors.append(str(err)))
        page.set_default_timeout(6000)
        page.route("http*://**/*", lambda r: r.abort())
        self.url = (Path(__file__).resolve().parent / "index.html").as_uri() + "?mode=projects"

    def open(self):
        self.page.goto(self.url)
        self.page.wait_for_selector(".watch-bar", state="attached")

    def reload(self):
        self.page.reload()
        self.page.wait_for_selector(".watch-bar", state="attached")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_global_bid_count_resets_topic_and_refreshes_at_cutoff(self):
        self.open()
        page = self.page
        page.evaluate("""()=>{
          S.items=[normItem({id:'sample',title:'吸附分析仪采购公告',date:cnDay(),
            project:{kind:'bid',topics:['mof'],fileEnd:agDay(1),deadline:agDay(10)}})];
          track.id='ps';S.mode='morning';render();
        }""")
        counter = '.todo-strip [data-act="proj-focus"][data-v="open"]'
        self.assertEqual(page.locator(counter + ' b').inner_text(), '1')
        page.locator(counter).click()
        self.assertEqual(page.evaluate("[track.id,track.bid,projectList().length]"), ['all', 'open', 1])
        page.evaluate("""()=>{
          track.id='ps';S.mode='morning';render();
          S.items[0].project.fileEnd=cnDay();refreshAgendaTime();
        }""")
        self.assertEqual(page.locator(counter + ' b').inner_text(), '0')
        self.assertEqual(page.locator('.kpi-num[data-v="open"] strong').inner_text(), '0')
        page.locator('.todo-strip [data-v="verify"]').click()
        self.assertEqual(page.evaluate("[track.id,track.bid,projectList().length]"), ['all', 'verify', 1])

    def test_follow_filter_and_directory_dialog_stay_independent(self):
        self.open()
        page = self.page
        page.evaluate("()=>{S.mode='companies';render()}")
        page.locator('#workspace [data-act=ag-follow]').first.click()
        page.locator('.ag-edit [type=submit]').click()
        page.locator('[data-act=co-only-followed]').click()
        self.assertEqual(page.evaluate('filteredCompanies().length'), 1)
        page.locator('#workspace [data-act=ag-follow]').click()
        page.locator('.ag-edit [value=remove]').click()
        self.assertEqual(page.locator('#workspace [data-act=ag-follow]').count(), 0)
        self.assertEqual(page.locator('#co-follow-cnt').inner_text(), '0')
        page.locator('[data-act=co-only-down]').click()
        page.evaluate("openTargetCompaniesModal('all')")
        self.assertTrue(page.evaluate('reachCompanies().length===S.companies.length'))
        page.locator('#modal [data-act=proj-cos-down]').click()
        page.locator('#modal [data-act=proj-cos-down]').click()
        self.assertTrue(page.evaluate('S.coOnlyDown && !reachView.onlyDown'))

    def test_private_company_stays_in_browser_and_survives_reload(self):
        self.open()
        page = self.page
        before = page.evaluate("S.companies.length")
        page.evaluate("()=>{S.mode='companies';render()}")
        page.locator('[data-act=new-company]').click()
        page.fill('#nc-name', '本地示例')
        page.check('input[name=nc-topic][value=mof]')
        page.click('[data-act=save-company]')
        self.assertEqual(page.evaluate("S.companies.length"), before + 1)
        self.reload()
        self.assertTrue(page.evaluate("""()=>S.companies[0].localOnly &&
            targetCompanies('mof').some(c=>c.name==='本地示例') &&
            !window.__DESK_DATA__.companies.some(c=>c.localOnly)"""))

    def test_personal_edits_survive_reload_and_do_not_copy_the_database(self):
        self.open()
        p = self.page
        key = p.evaluate("""() => {
          const x=S.items[0];x.star=x.read=true;x.notes='仅本机测试';
          persist([],x.id,['read','star','notes']);return x.id;
        }""")
        self.assertEqual(p.evaluate("Object.keys(JSON.parse(localStorage.getItem(readerStore))[0]).sort()"),
                         ["id", "notes", "read", "star"])
        self.reload()
        self.assertTrue(p.evaluate("""id=>S.items.some(x=>x.id===id&&x.star&&x.read&&x.notes==='仅本机测试')""", key))
        self.assertTrue(p.evaluate("""()=>{S.live=true;S.items[0].notes='来自本地服务';restoreEdits();
            return S.items[0].notes==='来自本地服务'}"""))

    def test_saved_filter_detects_new_matches_and_keeps_private_terms_out_of_shares(self):
        self.open()
        p = self.page
        p.evaluate("""()=>{track.days=30;S.q='本机临时筛选';render()}""")
        p.once("dialog", lambda dlg: dlg.accept("待查项目"))
        p.click("[data-act=watch-save]")
        self.reload()
        p.evaluate("""()=>{S.items.unshift(normItem({title:'本机临时筛选',id:'demo',date:cnDay(),project:{kind:'bid'}}))}""")
        p.click("[data-act=watch-open]")
        self.assertEqual(p.locator(".pj-fresh").count(), 1)
        self.assertEqual(p.evaluate("S.q"), "本机临时筛选")
        self.assertEqual(p.evaluate("track.days"), 30)
        share = p.evaluate("decodeURIComponent(projectViewShareUrl())")
        self.assertIn("days=30", share)
        self.assertNotIn("本机临时筛选", share)
        self.assertNotIn("待查项目", share)
        p.click("[data-act=watch-seen]")
        self.assertEqual(p.locator(".pj-fresh").count(), 0)

    def test_search_and_edit_keep_translation(self):
        self.open()
        p = self.page
        p.evaluate("""()=>{
          const x=normItem({id:'sample',title:'Source title',full_text:'Original text',
            ai:{title_zh:'示例标题',abstract_zh:'仅见于正文的中文术语',card_summary:'中文短句'},
            project:{number:'AB-1234'},paper:{doi:'10.0000/test'}});
          if(!matchQ(x,'正文的中文术语 AB-1234 10.0000/test'))throw Error('漏检');
          S.items.unshift(x);openItemModal(x.id);
        }""")
        p.fill("#ei-src", "公开期刊")
        p.click("[data-act=save-item]")
        self.assertEqual(p.evaluate("[S.items[0].title,S.items[0].ai.abstract_zh,S.items[0].src]"),
                         ["Source title", "仅见于正文的中文术语", "公开期刊"])

    def test_bid_contacts_from_agenda_and_mobile_reader(self):
        self.open()
        p = self.page
        p.evaluate("""()=>{
          const body='项目联系人 项目专员 项目联系电话 010-12345678转123 采购单位 示例大学 '+
            '采购单位地址 示例路 采购单位联系方式 采购办 010-23456789 代理机构名称 示例代理公司 '+
            '代理机构地址 示例路 代理机构联系方式 010-3456-7890/1234 contact@'+'example.org 附件1';
          S.items=[normItem({id:'demo',date:cnDay(),col:'company',title:'分析仪采购公告',
            full_text:body,url:'https://example.org/mirror',
            project:{kind:'bid',primary:'https://example.org/notice',buyer:'示例大学',
              supplier:'示例供应商',topics:['mof'],fileEnd:agDay(2),deadline:agDay(7)}})];
          S.mode='morning'; render();
        }""")
        p.locator('.ag-row [data-act="proj-read"]').first.click()
        contacts = p.locator(".bid-contacts")
        contacts.wait_for()
        self.assertEqual(contacts.locator(".bid-contact-head a").get_attribute("href"),
                         "https://example.org/notice")
        self.assertEqual(contacts.locator('a[href^="tel:"]').evaluate_all(
            'nodes=>nodes.map(n=>n.getAttribute("href"))'),
            ['tel:01012345678', 'tel:01023456789', 'tel:01034567890'])
        self.assertEqual(contacts.locator('a[href^="mailto:"]').count(), 1)
        text = contacts.inner_text()
        for field in ('项目专员', '转123', '采购办', '示例大学', '示例代理公司', '/1234'):
            self.assertIn(field, text)
        self.assertNotIn('示例供应商', text)
        self.assertIn('示例供应商', p.locator('.pj-d-grid').inner_text())
        for width in (320, 390, 821, 1366):
            p.set_viewport_size({"width": width, "height": 820})
            self.assertTrue(contacts.evaluate("""n=>[n,...n.querySelectorAll('div'),n.closest('.read-scroll')]
              .every(x=>x.clientWidth>0 && x.scrollWidth<=x.clientWidth+1)"""), width)

    def test_daily_bid_role_labels_and_inquiry(self):
        self.open()
        result = self.page.evaluate("""()=>{
          const project={kind:'bid'};
          const company=bidContactRows({project,full_text:'招标人：示例电站 地址：示例路 联系人：采购专员 电话：010-12345678 '+
            '招标代理机构：示例公司 联系人：代理专员 电话：010-23456789转123 监督电话：010-34567890'});
          const intention=bidContactRows({project,full_text:'采购意向 预计采购月份 2027年01月 联系人：项目组 联系电话：010-12345678'});
          return {company,intention};
        }""")
        self.assertEqual(result['company'], [
            {'role':'采购单位', 'org':'示例电站', 'value':'采购专员 010-12345678'},
            {'role':'代理机构', 'org':'示例公司', 'value':'代理专员 010-23456789转123'},
        ])
        self.assertEqual(result['intention'][0]['value'], '项目组 010-12345678')

    def test_bid_contacts_keep_buyer_and_agency_separate(self):
        self.open()
        result = self.page.evaluate(r"""()=>{
          const sample={project:{kind:'bid',buyer:'示例学校'},full_text:
            '采购单位联系方式 010-12345678 代理机构名称 示例代理公司 代理机构地址 示例路 '+
            '代理机构联系方式 010-23456789 一、项目编号 示例 '+
            '1.采购人信息 名 称：示例学校 地 址：示例路 项目联系人（询问）：采购专员 '+
            '项目联系方式（询问）：010-12345678 质疑联系方式：010-55555555 '+
            '2.采购代理机构信息 名称：示例代理公司 地址：示例路 项目联系人（询问）：其他专员 '+
            '项目联系方式（询问）：010-33333333 监督投诉电话：010-44444444'};
          return bidContactRows(sample);
        }""")
        self.assertEqual(result, [
            {'role': '采购单位', 'org': '示例学校', 'value': '采购专员 010-12345678'},
            {'role': '代理机构', 'org': '示例代理公司', 'value': '010-23456789'},
        ])

    def test_buyer_detail_keeps_a_distinct_summary_phone_unattributed(self):
        self.open()
        result = self.page.evaluate("""()=>{
          const sample={project:{kind:'bid',buyer:'示例大学'},full_text:
            '采购单位联系方式 010-12345678 代理机构名称 示例代理公司 代理机构地址 示例路 '+
            '1.采购人信息 单位名称：示例大学 单位地址：示例路 联系人：采购专员 联系电话：010-23456789 '+
            '2.采购代理机构信息 单位名称：示例代理公司 地址：示例路 联系电话：010-34567890'};
          const current=bidContactRows(sample)[0];
          sample.project.buyer='其他单位';
          return [current,bidContactRows(sample)[0]];
        }""")
        self.assertEqual(result[0]['value'], '正文 · 采购专员 010-23456789 ｜ 概要 · 010-12345678')
        self.assertEqual(result[1]['value'], '010-12345678')

    def test_bid_contacts_use_only_the_current_notice(self):
        self.open()
        result = self.page.evaluate(r"""()=>{
          const it=normItem({id:'bid',url:'https://example.org/bid',_has_body:true,
            project:{kind:'bid',buyer:'示例大学'},notes:'电话：010-11111111',ai:{abstract_zh:'电话：010-22222222'}});
          S._bodiesLoaded=false;
          const loading=renderBidContacts(it);
          S._bodyFailure=true;
          const failed=renderBidContacts(it);
          S._bodiesLoaded=true;
          it.full_text='监督投诉电话：010-33333333\n银行账号：1234567890123456\n传真：010-44444444';
          const missing=renderBidContacts(it);
          it.full_text='联系方式：项目组 010-55555555*123\n电话：010-55555555*123\n传真：010-66666666';
          const before=JSON.stringify(it);
          const detail=renderBidContacts(it);
          return {loading,failed,missing,detail,same:before===JSON.stringify(it),
            other:renderProjectDossier({...it,project:{kind:'paper'}})};
        }""")
        self.assertIn('正在加载', result['loading'])
        self.assertIn('加载失败', result['failed'])
        self.assertIn('示例大学', result['missing'])
        self.assertIn('暂无电话或邮箱', result['missing'])
        self.assertIn('https://example.org/bid', result['missing'])
        self.assertNotIn('tel:', result['missing'])
        self.assertEqual(result['detail'].count('tel:'), 1)
        self.assertIn('tel:01055555555"', result['detail'])
        self.assertIn('公告咨询', result['detail'])
        self.assertNotIn('bid-contacts', result['other'])
        self.assertTrue(result['same'])

    def test_reading_layout_and_original_on_small_screens(self):
        self.open()
        p = self.page
        p.evaluate("""()=>{
          const it=normItem({id:'demo-paper',col:'paper',title:'Source paper title',src:'Discover Nano',
            date:'2026-05-01',full_text:'Original report.',paper:{doi:'10.0000/demo'},
            ai:{title_zh:'微流控芯片研究',card_summary:'对照实验结果。',abstract_zh:'研究报告了不同工况下的测试结果。'.repeat(18)}});
          S.items.unshift(it); S.mode='reader'; S.ch='paper'; S.activeId=it.id; S.phoneReading=true; render();
        }""")
        self.assertEqual(p.locator(".art-title").inner_text(), "微流控芯片研究")
        self.assertFalse(p.locator(".art-en-title").is_visible())
        self.assertGreater(p.locator("#art-body-live p").count(), 1)
        p.locator(".art-resources summary").click()
        self.assertEqual(p.locator(".art-en-title").inner_text(), "Source paper title")
        self.assertIn("10.0000/demo", p.locator(".doi-chip").first.inner_text())
        for width in (320, 390, 821, 1366):
            p.set_viewport_size({"width": width, "height": 820})
            p.wait_for_function("()=>document.querySelector('.lg-dock')?.clientWidth>0")
            self.assertTrue(p.evaluate("""()=>{
              const d=document.querySelector('.lg-dock'),s=document.querySelector('.read-scroll');
              return d.scrollWidth<=d.clientWidth+1 && s.scrollWidth<=s.clientWidth+1 &&
                     s.getBoundingClientRect().bottom<=d.getBoundingClientRect().top+1;
            }"""), width)

    def test_translated_search_and_static_comparison(self):
        self.open()
        p = self.page
        p.evaluate("""async()=>{
          const sample=normItem({id:'example-a',col:'paper',title:'Trial title',src:'Discover Nano',
            tags:['sparse attention'],ai:{title_zh:'示例甲',card_summary:'摘要甲。',result:'主要结果。'}});
          const second=normItem({id:'example-b',col:'paper',title:'示例乙',sum:'摘要乙。'});
          S.items=[sample,second]; S.selected=new Set(S.items.map(x=>x.id));
          if(!matchQ(sample,'稀疏注意力 探索纳米科学'))throw Error('译名搜索失败');
          if(!retrieveRagContext('稀疏注意力',null,'all').hits.includes(sample))throw Error('助手没有匹配中文标签');
          await runCompare();
        }""")
        table = p.evaluate("COMP_DATA.markdown")
        for label in ("示例甲", "示例乙", "主要结果。", "摘要乙。"):
            self.assertIn(label, table)
        self.assertTrue(p.evaluate("""()=>articleBody({
            col:'company',project:{kind:'bid',amount:'预算 30 万元'},
            ai:{card_summary:'开标时间有变更。',abstract_zh:'公告说明。'}}).includes('开标时间有变更。')"""))

    def test_digest_counts_and_assistant_cover_all_sections(self):
        self.open()
        result = self.page.evaluate("""()=>{
          S.digestDate='2026-05-01'; S.mode='digest'; S.digestTab='daily';
          S.items=['ai','industry','paper','topic','company','funding','patent','clinical','tool']
            .map((col,n)=>normItem({id:'item'+n,col,date:S.digestDate,title:'示例'+n}));
          S.meta.briefing={sections:['甲','乙','丙','丁'].map((badge,n)=>({badge,points:[
            {lead:'待核对',text:'详情',refs:[]},{lead:'文献',text:'结论',refs:[{id:'item'+n}]}]}))};
          render();
          const brief=smartLocalCopilot('本期简报','',null,'all');
          return [Array.from(document.querySelectorAll('.dg-kpi strong'),s=>Number(s.textContent)),
                  brief.answer,brief.citations.length];
        }""")
        self.assertEqual(sum(result[0]), 9)
        self.assertEqual(result[0][2], 2)
        self.assertTrue(all(x in result[1] for x in "甲乙丙丁"))
        self.assertEqual(result[2], 4)

    def test_blocked_storage_does_not_stop_startup(self):
        self.page.add_init_script("""Object.defineProperty(window,'localStorage',{
          get(){throw new Error('storage unavailable')}})""")
        self.open()
        self.assertGreater(self.page.evaluate("S.items.length"), 0)
        self.page.evaluate("""()=>{S.items[0].star=true;persist([],S.items[0].id,['star'])}""")


if __name__ == "__main__":
    unittest.main()
