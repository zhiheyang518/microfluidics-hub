"""工具箱离线回归。通过本机浏览器运行网页实际代码。"""
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright, Error
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parent


@unittest.skipUnless(sync_playwright, "需要 Playwright 与 Chromium 浏览器")
class ToolboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        for channel in ("chrome", "msedge", None):
            try:
                browser = runner.chromium.launch(channel=channel, headless=True)
                break
            except Error:
                pass
        else:
            raise unittest.SkipTest("找不到可用的 Chromium 浏览器")
        cls.addClassCleanup(browser.close)
        cls.page = page = browser.new_page(viewport={"width": 375, "height": 760})
        page.set_default_timeout(4000)
        page.route("http*://**/*", lambda route: route.abort())
        cls.errors = []
        page.on("pageerror", lambda error: cls.errors.append(str(error)))
        page.goto((ROOT / "index.html").as_uri())
        page.wait_for_function("typeof openToolboxModal === 'function' && S.items.length > 0")
        page.evaluate("""() => {
            Object.defineProperty(navigator, 'clipboard', {value:{
                writeText:async text=>{window.copied=text;}
            }});
        }""")

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertTrue(self.page.eval_on_selector(".m-body", "el=>el.scrollWidth<=el.clientWidth+1"))

    def open_tab(self, name):
        self.page.evaluate("tab=>openToolboxModal(tab)", name)
        self.page.evaluate("window.copied=''")
        return self.page

    def test_sty(self):
        p = self.open_tab("mof")
        self.assertIn("28,800", p.text_content("#sty-val"))
        for field, value in [("v", "0"), ("c", ""), ("q", "-1"), ("y", "101")]:
            p.fill("#sty-" + field, value)
            self.assertTrue(p.is_disabled("#sty-copy"))
            self.assertEqual(p.text_content("#sty-val"), "—")
            p.fill("#sty-" + field, "1")
        p.fill("#sty-y", "0")
        self.assertTrue(p.is_enabled("#sty-copy"))
        self.assertTrue(p.text_content("#sty-val").startswith("0 "))

    def test_ps(self):
        p = self.open_tab("ps")
        self.assertAlmostEqual(float(p.input_value("#k10-f")), 1.05409, places=4)
        p.fill("#k10-f", "2")
        k = float(p.input_value("#k10-k"))
        p.fill("#k10-d", "10")
        self.assertEqual(p.input_value("#k10-f"), "2")
        self.assertAlmostEqual(float(p.input_value("#k10-k")), k / 4, places=3)
        p.fill("#k10-e", "")
        self.assertEqual(p.text_content("#k10-out"), "—")
        self.assertEqual(p.input_value("#k10-k"), "")
        p.fill("#sw-d1", "2")
        self.assertEqual(p.text_content("#sw-mm"), "—")
        p.fill("#sw-d1", "6")
        p.fill("#sw-y", "100")
        self.assertEqual(p.text_content("#sw-mm"), "70.00 g")
        p.fill("#sw-y", "0")
        self.assertEqual(p.text_content("#sw-mm"), "—")

    def test_capsule(self):
        p = self.open_tab("cap")
        self.assertEqual(p.input_value("#cap-trig"), "")
        self.assertEqual(p.input_value("#cap-tga"), "")
        p.fill("#cap-trig", "待复测")
        p.click("[data-cap-p=pcm]")
        self.assertEqual(p.input_value("#cap-trig"), "")
        self.assertIn("相变温度", p.text_content("label[for=cap-trig]"))
        p.click("[data-cap-p=fire]")
        self.assertEqual(p.input_value("#cap-trig"), "待复测")
        p.click("#cap-copy")
        message = p.evaluate("window.copied")
        self.assertIn("待复测", message)
        self.assertIn("待核", message)

    def test_patents(self):
        p = self.open_tab("patents")
        links = p.locator(".tb-tbl a").evaluate_all("nodes=>nodes.map(n=>n.href)")
        self.assertGreaterEqual(len(set(links)), 9)
        p.click("#pat-copy-md")
        message = p.evaluate("window.copied")
        self.assertIn("资料摘要", message)
        for link in links:
            self.assertIn(link, message)

    def test_sem(self):
        p = self.open_tab("sem")
        p.fill("#sem-raw", "1\n2\n3")
        self.assertEqual(p.text_content("#sem-cv"), "50.00%")
        self.assertIn("2.000 ± 1.000", p.text_content("#sem-mean"))
        p.fill("#sem-raw", "1\t2\n2\t3")
        self.assertIn("多列", p.text_content("#sem-qline"))
        for value in ["1\t2\n2\t3", "3", "1,2,-3", "1,2,0", "1,2,3mm"]:
            p.fill("#sem-raw", value)
            self.assertTrue(p.is_disabled("#sem-copy"))
            self.assertEqual(p.text_content("#sem-cv"), "—")
            self.assertEqual(p.locator("#sem-hist rect").count(), 0)
        p.fill("#sem-raw", "0.1,0.1,0.1")
        self.assertEqual(p.text_content("#sem-cv"), "0%")
        self.assertEqual(p.locator("#sem-hist rect").count(), 1)
        self.assertTrue(p.is_enabled("#sem-copy"))
        p.click("[data-sem-p=si450]")
        p.click("#sem-copy")
        self.assertIn("示例数据", p.evaluate("window.copied"))


if __name__ == "__main__":
    unittest.main()
