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

    def test_blocked_storage_does_not_stop_startup(self):
        self.page.add_init_script("""Object.defineProperty(window,'localStorage',{
          get(){throw new Error('storage unavailable')}})""")
        self.open()
        self.assertGreater(self.page.evaluate("S.items.length"), 0)
        self.page.evaluate("""()=>{S.items[0].star=true;persist([],S.items[0].id,['star'])}""")


if __name__ == "__main__":
    unittest.main()
