"""中文阅读内容、公式和译文完整性的离线回归。"""
import copy
import unittest
from unittest.mock import patch

import fetcher as f


class ReaderTests(unittest.TestCase):
    def test_reader_keeps_math_and_paragraphs(self):
        source = (
            r"<p>CO<sub>2</sub> 的浓度为 0&#xfffd;C150 ppm。</p>"
            r"<style>p { margin:0; }</style><script>msg='$1';</script>"
            r"<p>保留 $v<x_i<y$ 和 10<sup>-3</sup>。</p>"
        )
        expected = "CO₂ 的浓度为 0–150 ppm。\n\n保留 $v<x_i<y$ 和 10⁻³。"
        self.assertEqual(f.clean_reader_text(source), expected)
        self.assertEqual(f.clean_reader_text("姓名：甲\ufffd乙"), "姓名：甲〔缺字〕乙")
        self.assertEqual(f.clean_reader_text("正文\n\n.jie-con .jie-one {\npadding: 0;}"), "正文")

    def test_notice_and_login_are_not_content(self):
        text = (
            "the best experience, we recommend you use a more up to date browser "
            "(or turn off compatibility mode in\n\nInternet Explorer). "
            "In the meantime, to ensure continued support, we are displaying the site without styles\n\n"
            "Article summary.\n\nEnjoying our latest content?\n\nLog in or create an account to continue"
        )
        self.assertEqual(f.clean_reader_text(text), "Article summary.")
        self.assertEqual(f.clean_reader_text(
            "为了获得最佳体验，我们建议您使用更新版本的浏览器（或关闭 Internet Explorer 中的兼容模式）。"
            "与此同时，为了确保持续的支持，我们将不带样式地显示该网站。"
            "这是实际摘要。喜欢我们的最新内容吗？ Log in or create an account"
        ), "这是实际摘要。")

    def test_citation_and_register_are_not_findings(self):
        item = {
            "title": "中文题目", "full_text": "Access Nature and 54 other Nature Portfolio journals",
            "ai": {"abstract_zh": "访问 Nature 和其他 54 种自然组合期刊 获取 Nature+，我们最有价值的在线访问订阅",
                   "card_summary": "访问 Nature 和其他 54 种自然组合期刊"},
        }
        ai = f.normalize_reader_ai(item)
        self.assertIn("仅收录题录", ai["abstract_zh"])
        self.assertEqual(ai["card_summary"], ai["abstract_zh"])
        meta = "Publication date: 2026-01-01\nSource: Journal\nAuthor(s): A."
        self.assertEqual(f._reader_body(meta), "")
        self.assertEqual(f._reader_body(meta + "\nAbstract\nA full abstract."), "A full abstract.")
        self.assertEqual(f._reader_body(
            "Micromachines doi: 10.0000/example\n\nAuthors: A. B.\n\nThe results."
        ), "The results.")

    @patch.object(f, "_google_translate_chunk", side_effect=AssertionError("不应联网"))
    def test_offline_cleanup_is_idempotent_and_preserves_manual_notes(self, translate):
        item = {"title": "微球测试", "col": "paper", "ai": {
            "title_zh": "**微球测试**", "card_summary": "粒径 0.…", "tldr": "粒径 0.…",
            "abstract_zh": "团队测得样品的平均粒径为 0.56 μm。\n\n代码详见原文。",
            "result": "代码详见原文。", "insight": "涉及方向：测试。建议结合原文方法细节与实验指标评估借鉴价值。",
        }}
        original = copy.deepcopy(item)
        ai = f.normalize_reader_ai(item)
        self.assertEqual(item, original)
        self.assertNotIn("insight", ai)
        self.assertIn("0.56 μm。", ai["card_summary"])
        self.assertNotIn("代码", ai["result"])
        self.assertEqual(ai, f.normalize_reader_ai({**item, "ai": ai}))
        ai["insight"] = "需核对粒径分布的测量条件。"
        self.assertEqual(ai, f.normalize_reader_ai({**item, "ai": ai}))
        translate.assert_not_called()

    def test_no_silent_character_limit_or_long_sentence_loss(self):
        source = "A long sentence " + "word " * 610 + "end. Final $x<y$."
        seen = []
        def translate(chunk, timeout):
            seen.append(chunk)
            return "最终测量值 XMATH0X。" if "XMATH0X" in chunk else "数据分析。"
        with patch.object(f, "_google_translate_chunk", side_effect=translate):
            ai = f._build_local_zh_summary({"title": "数据", "full_text": source})
        self.assertEqual(sum(c.count("word") for c in seen), 610)
        self.assertTrue(all(0 < len(c) <= 1500 for c in seen))
        self.assertTrue(ai["abstract_zh"].endswith("最终测量值 $x<y$。"))

    def test_incomplete_translation_stays_pending_then_retries(self):
        item = {"title": "Short note", "full_text": "A full sentence in English. " * 60}
        with patch.object(f, "_google_translate_chunk", side_effect=["研究札记", "第一段。", TimeoutError()]):
            item["ai"] = f._build_local_zh_summary(item)
        self.assertTrue(f.needs_zh(item))
        self.assertNotIn("English", str(item["ai"]))
        self.assertNotIn("第一段", str(item["ai"]))
        self.assertIn("English", item["full_text"])
        with patch.object(f, "_google_translate_chunk", return_value="已经取得完整的中文摘要。"):
            item["ai"] = f._build_local_zh_summary(item)
        self.assertFalse(f.needs_zh(item))
        self.assertIn("完整的中文摘要", item["ai"]["card_summary"])

    def test_untranslated_or_lost_math_cannot_pass_as_a_translation(self):
        with patch.object(f, "_google_translate_chunk", return_value="Short note"):
            self.assertEqual(f.translate_en_to_zh("Short note"), "")
        with patch.object(f, "_google_translate_chunk", return_value="省略公式"):
            self.assertEqual(f.translate_en_to_zh("Measurement of $x$."), "")
        self.assertFalse(f._foreign_prose("MOF-808 的合成与表征"))

    @patch.object(f, "http_get_json")
    def test_new_clinical_record_keeps_source_and_translates_labels(self, get):
        text = "一项登记研究。" * 250 + "完整的研究简介保留最后一句。"
        get.return_value = {"studies": [{"protocolSection": {
            "identificationModule": {"nctId": "NCT00000000", "briefTitle": "登记研究"},
            "statusModule": {"overallStatus": "WITHDRAWN"},
            "designModule": {"phases": ["PHASE1", "PHASE2"]},
            "descriptionModule": {"briefSummary": text},
        }}]}
        items, _ = f.fetch_clinical_trials({"sources": {"clinical_trials": {"enabled": True}}})
        self.assertEqual(items[0]["trial"]["status"], "已撤回")
        self.assertIn("Ⅰ期、Ⅱ期", items[0]["ai"]["abstract_zh"])
        self.assertTrue(items[0]["ai"]["abstract_zh"].endswith("保留最后一句。"))
        self.assertEqual(items[0]["full_text"], text)

    @patch.object(f, "http_get_json")
    def test_repository_description_is_not_cut_in_the_middle(self, get):
        desc = "图像配准工具。" * 7 + "分辨率 0.25 μm。"
        get.return_value = {"items": [{"full_name": "sample/tool", "html_url": "https://example.org/tool",
                                      "description": desc}]}
        items, _ = f.fetch_github_repos({"sources": {"github_queries": [{}]}})
        self.assertEqual(items[0]["ai"]["title_zh"], "开源项目 · sample/tool")
        self.assertIn(desc, items[0]["ai"]["abstract_zh"])
        self.assertNotIn(" Stars", items[0]["ai"]["abstract_zh"])

    def test_foreign_sentence_inside_chinese_is_retried(self):
        context = "模型在长文本生成期间把注意力计算和后续层的处理并行安排。" * 5
        mixed = context + " Prefill and sequence-parallel training are not sped up. " + context
        self.assertTrue(f._foreign_prose(mixed))
        self.assertTrue(f._foreign_prose("실험 결과를 소개합니다"))
        self.assertFalse(f._foreign_prose(context + "相关论文《This is an English paper title》发表于 ACS Omega。"))
        item = dict(title="实验结果", full_text="The original report describes model accuracy.",
                    ai=dict(title_zh="实验结果", card_summary=context, abstract_zh=mixed))
        self.assertTrue(f.needs_zh(item))
        with patch.object(f, "_google_translate_chunk", return_value="原文报告了模型的准确率。"):
            item["ai"] = f._build_local_zh_summary(item)
        self.assertFalse(f.needs_zh(item))
        self.assertIn("准确率", item["ai"]["abstract_zh"])
        self.assertIn("original report", item["full_text"])

    def test_scientific_language_depends_on_the_source(self):
        item = dict(title="LLM coding agents in microfluidic design", col="paper", ai={
            "title_zh": "编码代理如何设计微流体芯片？",
            "abstract_zh": "人工智能代理使用代理模型。代理机构负责招标代理业务。微流体的温度显着升高。",
        })
        ai = f.normalize_reader_ai(item)
        self.assertEqual(ai["title_zh"], "编程智能体如何设计微流控芯片？")
        self.assertEqual(ai["abstract_zh"], "智能体使用代理模型。代理机构负责招标代理业务。微流体的温度显著升高。")
        self.assertEqual(ai, f.normalize_reader_ai(dict(item, ai=ai)))
        business = dict(title="采购代理人委托书", col="company", ai={"title_zh": "采购代理人委托书"})
        self.assertEqual(f.normalize_reader_ai(business)["title_zh"], business["title"])

    def test_previews_skip_prompts_and_repeated_lines(self):
        fact = "研究者比较了两种传感器在不同温度下的测量误差。"
        raw = {"title": "传感器测试", "ai": {
            "card_summary": "没有样式。", "tldr": "本集内容：千万不要错过任何一集。",
            "abstract_zh": "没有样式。你知道测量时会发生什么吗？" + fact + "千万不要错过任何一集。",
        }}
        ai = f.normalize_reader_ai(raw)
        self.assertEqual(ai["card_summary"], fact)
        self.assertNotIn("错过", ai["abstract_zh"])
        self.assertIn("错过", raw["ai"]["abstract_zh"])
        ai["card_summary"] = fact + " " + fact
        self.assertEqual(f.normalize_reader_ai(dict(raw, ai=ai))["card_summary"], fact)


class BriefingTests(unittest.TestCase):
    def test_news_requires_a_matching_headline_and_body(self):
        title = "南方材料示范线启动，生产多种金属有机框架粉体"
        unrelated = "另一家企业举办材料产业论坛，讨论市场发展"
        self.assertLess(f._news_overlap(title, unrelated), 0.50)
        self.assertGreater(f._news_overlap(title, title.replace("，", " ")), 0.95)
        feed = "<rss><channel><item><title>{}</title><link>https://example.org/article</link></item></channel></rss>"
        with patch.object(f, "http_get", return_value=feed.format(title).encode()), \
                patch.object(f, "fetch_article_fulltext", return_value=unrelated * 15) as fetch:
            self.assertEqual(f._resolve_gnews_via_bing(title), ("", ""))
            fetch.return_value = (title + "。") * 7
            text, url = f._resolve_gnews_via_bing(title)
            self.assertTrue(text.startswith(title))
            self.assertEqual(url, "https://example.org/article")

    def test_briefing_uses_real_dates_and_avoids_unverified_items(self):
        source = dict(id="a", col="paper", date="2025-01-10",
                      title="全氟己酮灭火微胶囊", ai={"card_summary": "在给定试验中，样品的自熄时间为 4.81 秒。"})
        other = dict(source, id="b", date="2025-03-05", project={"bodyUnverified": True})
        brief = f.build_executive_briefing([source, other], {})
        self.assertEqual(brief["date"], other["date"])
        self.assertEqual(len(brief["sections"]), 4)
        first = brief["sections"][0]["points"][0]
        self.assertIn(source["date"], first["lead"])
        self.assertIn("4.81 秒", first["text"])
        self.assertEqual(first["refs"][0]["id"], "a")
        self.assertFalse(any(p["refs"] for s in brief["sections"][1:] for p in s["points"]))

    def test_clean_technical_terms_without_changing_degrees_or_transformers(self):
        raw = {"title": "LLM evaluation", "ai": {
            "title_zh": "法学硕士能力评估", "card_summary": "分类 标题：示例 查看 PDF HTML（实验） 摘要：这是简短的研究概述。",
            "abstract_zh": "论文评估法学硕士的回答。"}}
        result = f.normalize_reader_ai(raw)
        self.assertEqual(result["title_zh"], "大语言模型能力评估")
        self.assertEqual(result["card_summary"], "这是简短的研究概述。")
        control = dict(raw, title="Academic degrees", ai={"title_zh": "法学硕士学位", "abstract_zh": "介绍法学硕士学位的培养方案。"})
        self.assertEqual(f.normalize_reader_ai(control)["title_zh"], "法学硕士学位")
        circuit = dict(raw, title="Transformer-based amplifier", ai={"title_zh": "变压器与放大器", "abstract_zh": "本文研究变压器的输入阻抗。"})
        self.assertIn("变压器", f.normalize_reader_ai(circuit)["abstract_zh"])

    def test_bid_amount_and_deadlines_are_separate_from_page_footer(self):
        page = ("财政部唯一指定政府采购信息网络发布媒体 首页 【 打印 】 公告概要：采购项目 "
                "预算金额： 540.000000 万元 最高限价： 500 万元 采购需求：设备 "
                "相关公告 主办单位：中华人民共和国财政部国库司 网站标识码：示例")
        item = {"title": "设备公开招标公告", "ai": {"abstract_zh": page},
                "project": {"kind": "bid", "amount": "预算 540.000000 万元",
                            "deadline": "2027-01-05 09:00", "fileEnd": "2026-12-21"}}
        result = f.normalize_reader_ai(item)
        self.assertEqual(result["card_summary"], "预算 540 万元。领标截止：2026-12-21。投标截止：2027-01-05 09:00。")
        self.assertIn("最高限价： 500 万元", result["abstract_zh"])
        self.assertNotIn("网站标识码", result["abstract_zh"])
        self.assertEqual(result, f.normalize_reader_ai(dict(item, ai=result)))
        self.assertIn("网站标识码", item["ai"]["abstract_zh"])

    def test_result_does_not_show_old_deadline_on_card(self):
        item = {"title": "设备中标公告", "project": {"kind": "bid", "amount": "中标 28.010000 万元",
                "deadline": "2026-07-05 09:00", "supplier": "示例供应商"}}
        self.assertEqual(f.normalize_reader_ai(item)["card_summary"], "中标 28.01 万元。供应商：示例供应商。")
        item.update(title="设备采购延期公告", ai={"card_summary": "开标时间另行通知。"})
        self.assertEqual(f.normalize_reader_ai(item)["card_summary"], "开标时间另行通知。")

    def test_preserve_verified_summary_and_original(self):
        item = dict(project={"summaryVerified": True}, title="新材料示范线", full_text="")
        with patch.object(f, "_resolve_gnews_via_bing") as resolve:
            self.assertFalse(f._enrich_single_project_item(item))
            resolve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
