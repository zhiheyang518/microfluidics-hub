#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI + 微流控 信息咨询台 · 多源抓取、正文提取、五维 AI 精读与多渠道推送引擎
纯 Python 3.11+ 标准库实现，零第三方依赖，可在 Windows 本机与 GitHub Actions 直接运行。
"""
from __future__ import annotations

import argparse
import project_sources
import alerts
from source_limits import SourceLimits, SourcePaused
import functools
import concurrent.futures
from contextlib import nullcontext
import copy
import datetime as dt
import email.utils
import gzip
import hashlib
import html
import json
import os
import re
import secrets
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

try:
    import trafilatura  # 可选高精度正文抽取库（GitHub: adbar/trafilatura）
except Exception:
    trafilatura = None

try:
    import zhconv as _zhconv  # 可选繁简转换库（统一转为大陆简体中文）
except Exception:
    _zhconv = None

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = ROOT / "config.json"
LOCAL_CONFIG_PATH = ROOT / "config.local.json"
ITEMS_JSON = DATA_DIR / "items.json"
ITEMS_INDEX_JSON = DATA_DIR / "items-index.json"
ITEMS_BODIES_JSON = DATA_DIR / "items-bodies.json"
ITEMS_JS = DATA_DIR / "items.js"
META_JSON = DATA_DIR / "meta.json"
COMPANIES_JSON = DATA_DIR / "companies.json"
EVENTS_JSON = DATA_DIR / "events.json"
OPML_PATH = DATA_DIR / "feeds.opml"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) ResearchInfoDesk/2.0 Safari/537.36"

COL_NAMES = {
    "company": "企业与产品动态",
    "paper": "最新论文",
    "topic": "学者与专题",
    "ai": "AI 热点",
    "industry": "科研与行业动态",
    "learn": "学习笔记",
    "todo": "待办与核验",
}


# ==================== 配置管理 ====================

def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config() -> dict:
    cfg: dict[str, Any] = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if LOCAL_CONFIG_PATH.exists():
        try:
            local = json.loads(LOCAL_CONFIG_PATH.read_text(encoding="utf-8"))
            cfg = deep_merge(cfg, local)
        except Exception as e:
            print(f"[warn] 读取 config.local.json 失败: {e}", file=sys.stderr)

    # 环境变量覆盖（适配 GitHub Actions Secrets）
    llm = cfg.setdefault("llm", {})
    if os.getenv("LLM_API_KEY"):
        llm["api_key"] = os.getenv("LLM_API_KEY", "").strip()
        llm["enabled"] = True
    if os.getenv("LLM_BASE_URL"):
        llm["base_url"] = os.getenv("LLM_BASE_URL", "").strip()
    if os.getenv("LLM_MODEL"):
        llm["model"] = os.getenv("LLM_MODEL", "").strip()

    push = cfg.setdefault("push", {})
    if os.getenv("FEISHU_WEBHOOK"):
        push["feishu_webhook"] = os.getenv("FEISHU_WEBHOOK", "").strip()
        push["enabled"] = True
    if os.getenv("WECOM_WEBHOOK"):
        push["wecom_webhook"] = os.getenv("WECOM_WEBHOOK", "").strip()
        push["enabled"] = True
    em = push.setdefault("email", {})
    if os.getenv("SMTP_HOST"):
        em["smtp_host"] = os.getenv("SMTP_HOST", "").strip()
        em["enabled"] = True
        push["enabled"] = True
    if os.getenv("SMTP_PORT"):
        em["smtp_port"] = int(os.getenv("SMTP_PORT", "465"))
    if os.getenv("SMTP_USER"):
        em["username"] = os.getenv("SMTP_USER", "").strip()
        if not em.get("from_addr"):
            em["from_addr"] = em["username"]
    if os.getenv("SMTP_PASS"):
        em["password"] = os.getenv("SMTP_PASS", "").strip()
    if os.getenv("SMTP_TO"):
        em["to_addrs"] = [x.strip() for x in os.getenv("SMTP_TO", "").split(",") if x.strip()]

    return cfg


def save_local_config(patch: dict) -> dict:
    existing = {}
    if LOCAL_CONFIG_PATH.exists():
        try:
            existing = json.loads(LOCAL_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    merged = deep_merge(existing, patch)
    payload = json.dumps(merged, ensure_ascii=False, indent=2)
    if EXCLUDED_ITEM_RE.search(payload):
        raise ValueError("配置未通过内容检查")
    LOCAL_CONFIG_PATH.write_text(payload, encoding="utf-8")
    return load_config()


# ==================== HTTP 与文本提取工具 ====================

def http_get(url: str, timeout: int = 15, headers: dict | None = None) -> bytes:
    req_headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)
    auth = req_headers.pop("Authorization", None)
    req = urllib.request.Request(url, headers=req_headers)
    if auth:
        req.add_unredirected_header("Authorization", auth)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def http_get_json(url: str, timeout: int = 15, headers: dict | None = None) -> Any:
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    if url.startswith(("https://api.openalex.org/works?", "https://api.openalex.org/works/https://doi.org/",
                       "https://api.openalex.org/authors?")):
        key = os.getenv("OPENALEX_API_KEY", "").strip()
        if key:
            h["Authorization"] = "Bearer " + key
    raw = http_get(url, timeout=timeout, headers=h)
    return json.loads(raw.decode("utf-8", errors="replace"))


def http_post_json(url: str, payload: dict, timeout: int = 45, headers: dict | None = None) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"User-Agent": UA, "Content-Type": "application/json; charset=utf-8"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {e.code}: {body}") from e


def to_simplified_zh(s: str) -> str:
    """将繁体中文及港澳台异体标点统一转为大陆简体中文。"""
    if not s:
        return ""
    if _zhconv is not None:
        try:
            s = _zhconv.convert(s, "zh-cn")
        except Exception:
            pass
    s = s.replace("「", "“").replace("」", "”").replace("『", "‘").replace("』", "’")
    return s


_SUP_MAP = str.maketrans("0123456789+-=()nijk", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱʲᵏ")
_SUB_MAP = str.maketrans("0123456789+-=()aeoxhklmnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ")
_LATEX_SYMBOLS = [
    (r"\\varepsilon\b", "ε"), (r"\\epsilon\b", "ε"), (r"\\varphi\b", "φ"), (r"\\phi\b", "φ"),
    (r"\\alpha\b", "α"), (r"\\beta\b", "β"), (r"\\gamma\b", "γ"), (r"\\delta\b", "δ"),
    (r"\\zeta\b", "ζ"), (r"\\eta\b", "η"), (r"\\theta\b", "θ"), (r"\\vartheta\b", "θ"),
    (r"\\kappa\b", "κ"), (r"\\lambda\b", "λ"), (r"\\mu\b", "μ"), (r"\\nu\b", "ν"),
    (r"\\xi\b", "ξ"), (r"\\pi\b", "π"), (r"\\rho\b", "ρ"), (r"\\sigma\b", "σ"),
    (r"\\tau\b", "τ"), (r"\\upsilon\b", "υ"), (r"\\chi\b", "χ"), (r"\\psi\b", "ψ"), (r"\\omega\b", "ω"),
    (r"\\Gamma\b", "Γ"), (r"\\Delta\b", "Δ"), (r"\\Theta\b", "Θ"), (r"\\Lambda\b", "Λ"),
    (r"\\Xi\b", "Ξ"), (r"\\Pi\b", "Π"), (r"\\Sigma\b", "Σ"), (r"\\Phi\b", "Φ"),
    (r"\\Psi\b", "Ψ"), (r"\\Omega\b", "Ω"),
    (r"\\gtrsim\b", "≳"), (r"\\lesssim\b", "≲"), (r"\\approx\b", "≈"), (r"\\simeq\b", "≃"),
    (r"\\equiv\b", "≡"), (r"\\sim\b", "~"), (r"\\leq\b|\\le\b", "≤"), (r"\\geq\b|\\ge\b", "≥"),
    (r"\\neq\b|\\ne\b", "≠"), (r"\\ll\b", "≪"), (r"\\gg\b", "≫"), (r"\\propto\b", "∝"),
    (r"\\times\b", "×"), (r"\\cdot\b", "·"), (r"\\pm\b", "±"), (r"\\mp\b", "∓"),
    (r"\\infty\b", "∞"), (r"\\partial\b", "∂"), (r"\\nabla\b", "∇"), (r"\\in\b", "∈"),
    (r"\\to\b|\\rightarrow\b", "→"), (r"\\leftarrow\b", "←"), (r"\\Rightarrow\b", "⇒"),
    (r"\\sum\b", "∑"), (r"\\int\b", "∫"), (r"\\prod\b", "∏"), (r"\\ell\b", "ℓ"),
    (r"\\%", "%"), (r"\\,", " "), (r"\\;", " "), (r"\\:", " "), (r"\\!", ""), (r"\\quad\b|\\qquad\b", " "),
    (r"\\left\b|\\right\b|\\big\b|\\Big\b|\\bigg\b|\\Bigg\b", ""),
]


def _convert_single_math(expr: str) -> str:
    s = expr.strip()
    s = re.sub(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"(\1)/(\2)", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"√(\1)", s)
    s = re.sub(r"\\(?:mathbf|boldsymbol|bm|mathrm|text|textrm|textit|mathit|mathsf|mathtt|mathcal|mathbb|operatorname|hat|bar|tilde|vec|overline|underline)\s*\{([^{}]+)\}", r"\1", s)
    s = re.sub(r"\\(?:hat|bar|tilde|vec)\s*([A-Za-z\\][A-Za-z]*)", r"\1", s)
    for pat, rep in _LATEX_SYMBOLS:
        s = re.sub(pat, rep, s)
    def _sup(m: re.Match) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        return inner.translate(_SUP_MAP) if all(c in "0123456789+-=()nijk" for c in inner) else f"^{inner}"
    def _sub(m: re.Match) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        return inner.translate(_SUB_MAP) if all(c in "0123456789+-=()aeoxhklmnpst" for c in inner) else f"_{inner}"
    s = re.sub(r"\^(?:\{([^{}]+)\}|([A-Za-z0-9]))", _sup, s)
    s = re.sub(r"_(?:\{([^{}]+)\}|([A-Za-z0-9]))", _sub, s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def latex_to_unicode(text: str) -> str:
    """将正文/摘要中的 LaTeX 数学公式转为易读 Unicode，消除纯文本区域的乱码感。"""
    if not text:
        return ""
    s = text
    s = re.sub(r"\$\$([^$]+)\$\$", lambda m: _convert_single_math(m.group(1)), s)
    s = re.sub(r"\$([^$\n]{1,260})\$", lambda m: _convert_single_math(m.group(1)), s)
    s = re.sub(r"\\\(([^)\n]{1,260})\\\)", lambda m: _convert_single_math(m.group(1)), s)
    s = re.sub(r"\\\[([^\]]{1,260})\\\]", lambda m: _convert_single_math(m.group(1)), s)
    s = re.sub(r"\bCO\s+2\b", "CO₂", s)
    s = re.sub(r"\bH\s+2\s*O\b", "H₂O", s)
    s = re.sub(r"\bO\s+2\b", "O₂", s)
    s = re.sub(r"\bN\s+2\b", "N₂", s)
    return s


def normalize_chem_and_latex(text: str) -> str:
    """清洗化学式断词与翻译可能损坏的 LaTeX 空格，保留合法公式供前端 KaTeX 渲染。"""
    if not text:
        return ""
    s = text
    s = re.sub(r"\bCO\s+2\b", "CO₂", s)
    s = re.sub(r"\bH\s+2\s*O\b", "H₂O", s)
    s = re.sub(r"\$\s+([^$\n]{1,220}?)\s+\$", r"$\1$", s)
    return s


_NATURE_NOTICE_RE = re.compile(
    r"(?:Thank you for visiting nature\.com\.?|You are using a browser version with limited support for CSS\.?)"
    r"|(?:For\s+)?the best experience,?\s*we recommend you use a more up to date browser"
    r"(?:\s*\(or turn off compatibility mode in\s*Internet Explorer\))?\.?"
    r"|(?:Internet Explorer\)\.\s*)?In the meantime,?\s*to ensure continued support,?\s*"
    r"we are displaying the site without styles(?:\s+and JavaScript)?\.?"
    r"|(?:\*{2})?(?:为(?:了)?获得最佳体验(?:\*{2})?[，,]\s*)?(?:我们)?建议您使用更新(?:版本)?的浏览器"
    r"(?:[（(]或关闭\s*Internet Explorer\s*中的兼容模式[）)])?[。. ]?"
    r"|(?:与此)?同时[，,]\s*为了确保持续的支持[，,]\s*我们[^。！？\n]{0,60}?网站"
    r"(?:没有[^。！？\n]{0,50}?的风格)?[。，, ]?", re.I,
)
_MARKUP_RE = re.compile(
    r"<!--.*?-->|<(script|style|noscript|iframe)\b[^>]*>.*?</\1\s*>"
    r"|</?(?P<block>p|br|li|div|h[1-6]|section|article|tr|blockquote)(?:\s[^<>]*)?/?>"
    r"|</?(?:[a-z][a-z0-9:.-]+|[abisu])(?:\s[^<>]*)?/?>", re.I | re.S,
)
_MATH_RE = re.compile(r"\$\$[^$]+\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]", re.S)


_READER_TAIL_RE = re.compile(
    r"(?:Access Nature and \d+ other Nature Portfolio journals|Get Nature\+, our best-value"
    r"|访问\s*Nature\s*和其他\s*\d+\s*种自然组合期刊|获取\s*Nature\+[，,]\s*我们最有价值"
    r"|(?:Enjoying our latest content\?|喜欢我们的最新内容吗？)\s*(?:Log in or create an account|登录或创建帐户)"
    r"|特别声明[：:]本文转载仅仅是出于传播信息的需要"
    r"|(?:^|\n)\s*\.jie-con\s+\.jie-one\b[^{}]{0,120}\{)", re.I,
)


def clean_reader_text(text: str) -> str:
    """清理网页噪声，保留段落、公式及不确定信息的核对标记。"""
    s = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not s:
        return ""
    for _ in range(3):
        decoded = html.unescape(s)
        if decoded == s:
            break
        s = decoded
    s = re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\u200b\ufeff]", "", s)
    s = _READER_TAIL_RE.split(s, maxsplit=1)[0]

    def strip_html(v: str) -> str:
        v = re.sub(r"<(su[bp])>([0-9+\-=]+)</\1>", lambda m: m[2].translate(
            _SUP_MAP if m[1].lower() == "sup" else _SUB_MAP), v, flags=re.I)
        return _MARKUP_RE.sub(lambda m: "\n\n" if m["block"] else "", v)
    if "<" in s:
        # 脚本可以包含美元符号，先剔除，避免误识别成公式。
        s = re.sub(r"<(script|style|noscript|iframe)\b[^>]*>.*?</\1\s*>", "", s, flags=re.I | re.S)
        s = "".join(part if idx % 2 else strip_html(part)
                    for idx, part in enumerate(re.split(f"({_MATH_RE.pattern})", s, flags=re.S)))
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    s = _NATURE_NOTICE_RE.sub("", s)
    # 抽取网页时留下的推荐列表和公共导航不是文章正文。
    s = re.sub(r"(?:\n\n- [^\n]{4,230}20\d\d-\d\d-\d\d){2,}\s*$", "", s)
    if "财政部唯一指定政府采购信息网络发布媒体" in s:
        s = re.sub(r"^.{0,900}?财政部唯一指定政府采购信息网络发布媒体.{0,750}?【\s*打印\s*】\s*", "", s, count=1, flags=re.S)
        s = re.sub(r"(?:相关公告\s*)?主办单位[：:]\s*中华人民共和国财政部国库司.*$", "", s, flags=re.S)
    s = re.sub(r"(?<=\d)\ufffdC(?=\d)|(?<=fL)\ufffdC(?=nL)", "–", s)
    s = s.replace("\ufffd", "〔缺字〕").replace("・", "·")
    s = re.sub(r" *\n *", "\n", s.strip())
    return to_simplified_zh(re.sub(r"\n{3,}", "\n\n", s))


def _reader_body(text: str) -> str:
    """去除题录头，避免把作者、出版日期或卷期号编入摘要。"""
    body = clean_reader_text(text)
    if re.match(r"^Publication date:.*?Source:", body, re.I | re.S):
        parts = re.split(r"(?:^|\n)\s*Abstract\s*[:：]?\s*", body, maxsplit=1, flags=re.I)
        return parts[-1] if len(parts) == 2 else ""
    body = re.sub(r"^Micromachines\s+doi[:：]\s*\S+\s+Authors?[:：]\s*[^\n]+\n+",
                  "", body, flags=re.I)
    body = re.sub(r"^(?:Micromachines|微型机器)\s+doi[:：]\s*\S+\s+(?:作者|Authors?)[:：]\s*"
                  r"(?:[^\s，。]{1,35}\s+){1,40}?(?=[\u3400-\u9fff]{4}|Abstract\b|This\b|We\b|The\b)",
                  "", body, flags=re.I)
    body = re.sub(r"^(?:[^\n]{1,25}发自\s*凹非寺\s*)?量子位\s*\|\s*公众号\s*QbitAI\s*", "", body, flags=re.I)
    return body.strip().lstrip("。").strip()


def clean_text(s: str) -> str:
    if not s:
        return ""
    s = html.unescape(s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return to_simplified_zh(s.strip())


def norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def is_mostly_english(text: str) -> bool:
    if not text:
        return False
    zh = len(re.findall(r"[\u4e00-\u9fff]", text))
    en = len(re.findall(r"[a-zA-Z]", text))
    return en > 14 and zh < max(4, en * 0.16)


def _google_translate_chunk(text: str, timeout: int = 12) -> str:
    q = urllib.parse.quote(text)
    endpoints = [
        f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q={q}",
        f"https://translate.googleapis.com/translate_a/single?client=dict-chrome-ex&sl=auto&tl=zh-CN&dt=t&q={q}",
        f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl=zh-CN&q={q}",
    ]
    last_err: Exception | None = None
    for attempt in range(3):
        url = endpoints[attempt % len(endpoints)]
        try:
            raw = http_get(url, timeout=timeout)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            res = ""
            if isinstance(data, list) and data:
                if isinstance(data[0], list):
                    res = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)).strip()
                elif isinstance(data[0], str):
                    res = data[0].strip()
            if res and not is_mostly_english(res):
                return to_simplified_zh(res)
        except Exception as e:
            last_err = e
        time.sleep(0.45 * (attempt + 1))
    # 兜底：MyMemory 免费翻译接口（单段 <= 480 字符）
    if len(text) <= 480:
        try:
            mm_url = f"https://api.mymemory.translated.net/get?q={q}&langpair=en|zh-CN"
            mm = http_get_json(mm_url, timeout=timeout)
            tr = ((mm.get("responseData") or {}).get("translatedText") or "").strip()
            if tr and "MYMEMORY WARNING" not in tr.upper() and not is_mostly_english(tr):
                return to_simplified_zh(tr)
        except Exception as e:
            last_err = e
    if last_err:
        raise last_err
    return ""


def _foreign_prose(text: str) -> bool:
    """保留术语和型号，识别短英文题目、日文段落及未翻译的英文正文。"""
    if not text:
        return False
    if re.search(r"[\u3041-\u3096]{2,}|[\uac00-\ud7a3]{2,}", text):
        return True
    words = _MATH_RE.sub("", text)
    # 英文句子夹在长译文中时，整篇的中英文比例仍可能正常。排除引文、网址和专名。
    for sentence in re.findall(r"(?:^|[。！？\n]|\.\s)\s*([A-Z][A-Za-z0-9 ,’'%-]{14,}[.!?])", words):
        if len(sentence.split()) >= 5 and re.search(
                r"\b(?:we|this|they|it|is|are|was|were|can|has|have|will|does|our)\b", sentence, re.I):
            return True
    if is_mostly_english(words):
        return True
    return bool(not re.search(r"[\u3400-\u9fff]", words) and re.search(r"[a-zA-Z]{3,}", words))


def _translation_chunks(protected: str, size: int = 1450):
    """按段落、句号、空格依次断开。个别超长句也要继续处理剩余部分。"""
    while len(protected) > size:
        end = protected.rfind("\n", 0, size)
        if end < size // 2:
            end = max((m.end() for m in re.finditer(r"[.!?]\s", protected[:size])), default=0)
        if end < size // 2:
            end = protected.rfind(" ", 0, size)
        if end < size // 2:
            end = size
            for slot in re.finditer(r"XMATH\d+X", protected[:size + 25]):
                if slot.start() < end < slot.end():
                    end = slot.start()
                    break
        yield protected[:end].strip()
        protected = protected[end:].strip()
    if protected:
        yield protected


def translate_en_to_zh(text: str, max_chars: int | None = None) -> str:
    """正文全量分段翻译。任何分段失败均保留原文另供核对，中文栏等下次重试。"""
    s = clean_reader_text(text)
    if not s:
        return ""
    if not _foreign_prose(s):
        return to_simplified_zh(s)
    if max_chars and len(s) > max_chars:
        stops = [m.end() for m in re.finditer(r"[.!?](?=\s)", s[:max_chars])]
        if stops:
            s = s[:stops[-1]]
    math_slots: list[str] = []

    def save_math(m: re.Match) -> str:
        math_slots.append(m.group(0))
        return f"XMATH{len(math_slots) - 1}X"

    protected = _MATH_RE.sub(save_math, s)
    out = []
    for chunk in _translation_chunks(protected):
        if not _foreign_prose(re.sub(r"XMATH\d+X", "", chunk)):
            out.append(chunk)
            continue
        try:
            translated = _google_translate_chunk(chunk, timeout=12)
        except Exception:
            return ""
        if not translated or _foreign_prose(re.sub(r"XMATH\s*\d+\s*X", "", translated, flags=re.I)):
            return ""
        out.append(translated)
    joined = "\n\n".join(out).strip()
    for idx, formula in enumerate(math_slots):
        joined, n = re.subn(rf"XMATH\s*{idx}\s*X", lambda _m: formula, joined, flags=re.I)
        if n != 1:
            return ""
    return normalize_chem_and_latex(to_simplified_zh(joined))


def _split_zh_sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[。！？；])\s*|\n+", text or "") if len(x.strip()) >= 10]


_KEY_HIGHLIGHT_PATTERNS = [
    # 数值、融资额、精度、速度、尺寸等硬指标
    r"(?:近|超|约|高达|提升|降低|缩短)?\d+(?:\.\d+)?(?:\s*[-–—~至]\s*\d+(?:\.\d+)?)?\s*(?:亿元|万元|千万|百万|亿美元|万美元|%|倍|ms|毫秒|微米|μm|nm|纳米|皮升|pL|Hz|kHz|mPa·s|℃|小时|天|篇|项)",
    r"(?:数千万|数亿|千万级|亿元级|百万级|百倍|十倍)",
    # 代表微流控与 AI 企业及产品
    r"(?:澎赞生物|FluidicLab|达普生物|DPBIO|OMNIdrop|CytoSpark|顶旭微控|DxFluidics|毫厘科技|耀速科技|Xellar|晶泰科技|XtalPi|深势科技|Bohrium|Uni-Mol|智化科技|欧世盛|Fluigent|Elveflow|Sphere Bio|Cyto-Mine|Particle Works|Secoya|Mana\.bio|Chemify|艾玮得生物|艾玮得|沃格光电|AWA-HT|OpenAI|DeepSeek|Google|Anthropic|英伟达|NVIDIA)",
    # 关键技术、事件与方法突破
    r"(?:物理信息神经网络|PINN|计算流体力学|CFD|代理模型|机器学习|深度学习|神经网络|大语言模型|大模型|科研智能体|自驱动实验室|主动学习|贝叶斯优化|逆向设计|闭环控制|计算机视觉|液滴微流控|数字微流控|玻璃基器官芯片|多器官芯片|器官芯片|类器官|微流控芯片|微流控|脂质纳米颗粒|LNP|功能微球|微球|微胶囊|微颗粒|微通道|单细胞测序|单细胞|数字PCR|高通量筛选|高通量|规模化制造|智能化集成|AI for Biology|国产替代|获批上市|IND申请|战略投资|天使轮|融资|全球首款|首款|入选|产业化|临床转化|新突破|开源)",
]
_KEY_HIGHLIGHT_RE = re.compile("|".join(f"({p})" for p in _KEY_HIGHLIGHT_PATTERNS), re.I)


def highlight_key_points(text: str, max_bold: int = 5) -> str:
    """将摘要中的核心实体、方法、数值与事件用 **重点** 标粗，提升扫读效率。"""
    s = latex_to_unicode(to_simplified_zh(re.sub(r"\*\*", "", (text or "").strip())))
    if not s:
        return ""
    used: set[str] = set()
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        tok = m.group(0)
        k = tok.lower()
        if count >= max_bold or k in used:
            return tok
        used.add(k)
        count += 1
        return f"**{tok}**"

    res = _KEY_HIGHLIGHT_RE.sub(repl, s).replace("****", "")
    # 若未命中固定词表，则智能高亮首句核心短语（不在英文单词或书名号中间截断）
    if count == 0 and len(res) >= 14:
        m_book = re.search(r"《[^》]{2,36}》", res)
        if m_book:
            a, b = m_book.span()
            res = res[:a] + f"**{m_book.group(0)}**" + res[b:]
        else:
            m = re.match(r"^(?:导语[：:]\s*)?([“\"『「]?[^，。！？；\n《》]{6,22}?)(?=[，。！？；\s]|$)", res)
            if m and not re.search(r"[A-Za-z]$", m.group(1)):
                start, end = m.span(1)
                res = res[:start] + f"**{m.group(1)}**" + res[end:]
    return res


_TITLE_PENDING = "题名待译，请查阅原文"
_BODY_PENDING = "暂时未能取得中文摘要，请查阅原文。"
_CITATION_ONLY = "仅收录题录，摘要和结论请核对原文。"
_READER_NOISE_RE = re.compile(
    r"^(?:为(?:了)?获得最佳体验|访问\s*Nature\s*和其他|(?:微型机器|Micromachines)\s*doi"
    r"|(?:.{0,25}发自\s*凹非寺\s*)?量子位\s*\|\s*公众号|聚焦“.+”，来自|Publication date:)"
    r"|^没有样式。?$|^(?:本集内容|混音|配音)[：:]|不错过任何一集|千万不要错过任何一集"
    r"|(?:免费|每天).{0,12}收件箱.{0,12}简报|^在 Apple Podcasts、"
    r"|Internet Explorer|喜欢我们的最新内容吗|\.jie-con\b|登录或创建帐户|MYMEMORY WARNING"
    r"|\x60{3}|├──|└──", re.I,
)


def _reader_sentences(body: str) -> list[str]:
    parts = re.split(r"(?<=[。！？])\s*|\n+", body)
    return [s for s in map(str.strip, parts) if len(s) >= 10
            if not _READER_NOISE_RE.search(s) and not _foreign_prose(s)
            and not re.search(r"https?://|〔缺字〕", s)
            and not re.match(r"^(?:作者|来源|发布时间|点击|原题|本文来自|编辑|记者|责任编辑)[：: ]", s)]


def _short_summary(sentences: list[str], fallback: str) -> str:
    """优先选择信息完整的句子，避免截断数值、单位和公式。"""
    # 优先选取自成一句的事实，略过问候、感叹和没有上下文的引导语。
    for s in sentences:
        if (18 <= len(s) <= 150 and s.endswith("。")
                and not re.match(r"^(?:你知道吗|没想到|就在刚刚|一觉睡醒|不得不说|有一说一|众所周知)", s)
                and re.search(r"发布|提出|发现|展示|测得|报告|结果|采用|比较|开发|实现|完成|分析|表明|研究|评估", s)):
            return s
    for s in sentences:
        if len(s) <= 175 and re.search(r"[。！？][”’）】]?$", s):
            return s
    for s in sentences:
        if len(s) <= 175 and not s.endswith(("…", "...", "、", "，", "：", "；")):
            return s
    return fallback


def _extract_reading_points(ai: dict, sentences: list[str]) -> None:
    """只摘录有明确语义提示的完整句，避免直接把末句当作研究结果。"""
    patterns = {
        "problem": r"受限于|局限|问题|瓶颈|仍然|挑战|难以|困难|缺乏|低效|不足",
        "method": r"我们(?:在此)?提出|采用|构建了|开发了|设计了|引入了|制备了|利用了|本文综述|通过.{2,60}研究",
        "result": r"结果(?:显示|表明)|研究发现|实验显示|测试表明|降低了|提高了|达到|提升了|降至|增至|测得|验证了",
    }
    used = set()
    for key, pattern in patterns.items():
        for s in sentences:
            if s in used or len(s) > 225 or not s.endswith(("。", "！", "？")):
                continue
            if re.search(pattern, s):
                ai[key] = s
                used.add(s)
                break


def _reader_field(text: str) -> str:
    text = clean_reader_text(text).replace("**", "").strip()
    return "" if _foreign_prose(text) or _READER_NOISE_RE.search(text) else text


def _polish_reader_terms(value: str, *, agents: bool, microfluidics: bool) -> str:
    """只在原文支持的语境中统一译名。保留代理模型、代理机构和微流体本身的物理属性。"""
    if agents:
        value = re.sub(r"人工智能代理人?(?!机构|商|服务|模型)", "智能体", value)
        value = value.replace("编码代理", "编程智能体")
        value = re.sub(
            r"(?<!招标)(?<!采购)(?<!网络)(?<!反向)(?<!专利)代理(?!人|机构|商|服务|协议|模型|变量|指标|数据|任务|问题|目标|有限公司)",
            "智能体", value)
        value = value.replace("智能体智能体", "智能体")
    if microfluidics:
        value = re.sub(r"微流体(?=芯片|技术|装置|系统|平台|设备|器件|集成|制备|打印|印刷|通道|实验|方法|领域|应用|探针|工具|传感器|市场|行业|设计|制造|液滴)", "微流控", value)
        value = value.replace("液滴微流体", "液滴微流控").replace("数字微流体", "数字微流控")
    value = value.replace("大型语言模型", "大语言模型").replace("显着", "显著")
    return value


def normalize_reader_ai(item: dict) -> dict:
    """离线清理旧译文。只返回新字典，不改原文、手工标注或输入对象。"""
    ai = copy.deepcopy(item.get("ai") or {})
    # 限定在原文明确涉及模型的语境中，避免误改其他学科的学位和电气术语。
    original = (item.get("title") or "") + " " + (item.get("full_text") or "")
    agents = (
        item.get("col") in ("ai", "paper", "topic")
        and re.search(r"\bagent(?:s|ic)?\b", item.get("title") or "", re.I)
        and re.search(r"\b(?:LLMs?|AI|agentic|coding|multi-agent|tools?|memory|skills?|VLA|language models?)\b",
                      original, re.I)
        and not re.search(r"\b(?:therapeutic|contrast|reducing|biological|chemical) agents?\b", original, re.I)
    )
    microfluidics = bool(re.search(r"\bmicrofluidic\w*", original, re.I))
    llm = bool(re.search(r"\bLLMs?\b|large language models?", original, re.I))
    neural = bool(re.search(r"diffusion transformer|transformer[- ]based|neural network|attention mechanism", original, re.I))
    for key in ("title_zh", "abstract_zh", "tldr", "card_summary", "problem", "method", "result", "insight"):
        value = ai.get(key)
        if not isinstance(value, str):
            continue
        if llm:
            value = value.replace("法学硕士", "大语言模型").replace("多模式", "多模态")
        if neural and not re.search(r"voltage|inductor|impedance|amplifier", original, re.I):
            value = value.replace("变压器", "Transformer 模型")
        value = re.sub(r"^.{0,200}?查看 PDF\s*(?:HTML[（(]实验[）)])?\s*摘要[：:]\s*", "", value)
        value = re.sub(r"\\(?:emph|textit)\{([^{}]*)\}", r"\1", value)
        value = value.replace("该存储库", "该代码库").replace("代理线束", "智能体运行框架")
        ai[key] = _polish_reader_terms(value, agents=agents, microfluidics=microfluidics)
    title = _reader_field(ai.get("title_zh")) or _reader_field(item.get("title"))
    ai["title_zh"] = re.sub(r"\s*[｜|]#\S+[\s.…]*$", "", title).strip() or _TITLE_PENDING
    body = _reader_body(ai.get("abstract_zh"))
    if not body or _foreign_prose(body):
        raw = _reader_body(item.get("full_text") or item.get("sum"))
        body = _BODY_PENDING if _foreign_prose(raw) else (raw or _CITATION_ONLY)
    # 保留订阅提示前的有效摘要，不把播客平台介绍、录音署名当成研究结论。
    body = re.split(r"(?:千万不要|不要|不)错过任何一集[。！]|在 Apple Podcasts、Spotify", body, maxsplit=1)[0].strip()
    body = re.sub(r"^(?:没有样式。|本集内容[：:]|[^。\n]{0,35}(?:免费|每天).{0,12}收件箱.{0,12}简报[^？\n]*？)\s*", "", body)
    body = body or _CITATION_ONLY
    # 原始外文标题、专利著录、参考文献保留在来源文本中，不重复铺在中文正文前面。
    paragraphs = [p for p in body.split("\n\n") if not re.match(
        r"(?:《[A-Za-z][^》]*》[：:]\s*[A-Za-z]|【字体[：:]|申请人/专利权人[：:]|"
        r"来源[：:]\s*[A-Za-z]|\|\s*(?:论文标题|期刊)[：:]|Disclaimer:|Translated from )", p)]
    cleaned = "\n\n".join(p for p in paragraphs if not (
        len(re.findall(r"[a-zA-Z]{3,}", p)) >= 7 and not re.search(r"[\u3400-\u9fff]", p)))
    if cleaned and re.search(r"[\u3400-\u9fff]", cleaned):
        body = cleaned
    # 只合并紧邻的重复正文段，不丢失表格中数值相同的行。
    unique = []
    for para in body.split("\n\n"):
        if unique and len(para) > 50 and para == unique[-1]:
            continue
        unique.append(para)
    body = "\n\n".join(unique)
    project = item.get("project") or {}
    if project.get("kind") == "patent" and body.endswith(("；", "，", "、")):
        abstract = body.split("\n\n", 1)[0]
        if len(abstract) >= 60 and abstract.endswith("。"):
            body = abstract
    if project.get("kind") == "bid" and "公告概要" in body:
        body = re.sub(r"(?<!\n)\s+(?=(?:[一二三四五六七八九十]+、|项目概况|采购需求[：:]|预算金额[：:]|最高限价[（：:]|相关附件[：:]))", "\n\n", body)
        body = re.sub(r"(\d+)\.0{2,6}(?=\s*万?元)", r"\1", body)
        body = re.sub(r"(最高限价[：:]\s*)(\d)\s+(\d{2}万)\s*元", r"\1\2\3元", body)
    ai["abstract_zh"] = normalize_chem_and_latex(body.replace("高throughput", "高通量"))

    # 清除历史版本按位置拼接的结论。专业人员补充的独立说明照原意保留。
    stock = (ai.get("insight") or "").endswith("建议结合原文方法细节与实验指标评估借鉴价值。")
    for key in ("problem", "method", "result", "insight"):
        field = "" if stock else _reader_field(ai.get(key))
        if field:
            ai[key] = field
        else:
            ai.pop(key, None)

    def usable_preview(key: str) -> str:
        field = _reader_field(ai.get(key))
        field = re.sub(r"^(.{12,175}?)\s*(?:-\s*)?\1$", r"\1", field)
        if field in (_BODY_PENDING, _CITATION_ONLY) or field.endswith(("…", "...", "，", "；", "、")):
            return ""
        if len(field) > 75 and not field.endswith(("。", "！", "？", "”", "）")):
            if item.get("col") in ("paper", "topic", "ai", "patent") or field[-1] in "；：，":
                return ""
        return field

    preview = usable_preview("card_summary")
    tldr = usable_preview("tldr")
    if stock or not preview and not tldr:
        sentences = _reader_sentences(body)
        if stock and item.get("col") in ("paper", "topic"):
            _extract_reading_points(ai, sentences)
        if not preview and not tldr:
            fallback = _reader_field(body) if len(body) <= 180 else ""
            preview = _short_summary(sentences, fallback or _CITATION_ONLY)
    ai["tldr"] = tldr or preview
    ai["card_summary"] = preview or tldr
    if project.get("kind") == "bid" and not re.search(r"更正|变更|延期|澄清|撤销|终止|流标|废标|作废", ai["title_zh"]):
        fields = []
        if project.get("buyer"):
            fields.append("采购单位：" + project["buyer"])
        amount = str(project.get("amount") or "")
        if amount:
            amount = re.sub(r"(\d+\.\d*?)0+(?=\s*万?元)", r"\1", amount)
            fields.append(re.sub(r"\.(?=\s*万?元)", "", amount))
        result = bool(re.search(r"中标|成交|结果公告|结果公示", ai["title_zh"]))
        if result and project.get("supplier"):
            fields.append("供应商：" + project["supplier"])
        if not result:
            for k, label in (("planMonth", "预计采购"), ("fileEnd", "领标截止"), ("deadline", "投标截止")):
                if project.get(k):
                    fields.append(label + "：" + str(project[k]))
        if fields and (amount or len(fields) > 1):
            if len(fields) == 1 and result:
                fields.append("采购结果请以原公告为准")
            ai["card_summary"] = ai["tldr"] = "。".join(fields) + "。"
    return ai


def needs_zh(item: dict) -> bool:
    ai = item.get("ai") or {}
    for key in ("title_zh", "abstract_zh", "card_summary"):
        value = ai.get(key)
        if not value or value in (_TITLE_PENDING, _BODY_PENDING) or _foreign_prose(value):
            return True
    return False


def _build_local_zh_summary(item: dict) -> dict:
    """中文栏只写入可用译文。保留原文供核对，服务失败后下次抓取会自动重试。"""
    ai = copy.deepcopy(item.get("ai") or {})
    title = clean_reader_text(item.get("title"))
    title = re.sub(r"^Micromachines,\s*Vol\.\s*\d+,\s*Pages\s*\d+:\s*", "", title, flags=re.I)
    if not _reader_field(ai.get("title_zh")) or ai["title_zh"] == _TITLE_PENDING:
        ai["title_zh"] = translate_en_to_zh(title) or _TITLE_PENDING
    body = _reader_body(item.get("full_text") or item.get("sum"))
    cur_abs = _reader_body(ai.get("abstract_zh"))
    if (not cur_abs or _foreign_prose(cur_abs) or cur_abs in (_BODY_PENDING, _CITATION_ONLY)
            or not _foreign_prose(body) and len(body) > len(cur_abs) * 1.8 and len(cur_abs) < 400):
        updated = translate_en_to_zh(body) if body else _CITATION_ONLY
        ai["abstract_zh"] = updated or _BODY_PENDING
        if updated and updated != cur_abs:
            ai.pop("tldr", None)
            ai.pop("card_summary", None)
    ai = normalize_reader_ai({**item, "ai": ai})
    if item.get("col") in ("paper", "topic") and not any(ai.get(k) for k in ("problem", "method", "result")):
        _extract_reading_points(ai, _reader_sentences(ai["abstract_zh"]))
    ai["model"] = ai.get("model") or "自动中文编译"
    return ai


_DOMAIN_POS_RE = re.compile(
    r"金属有机框架|金属有机骨架|\bMOFs?\b|导电粒子|微流控|器官芯片|类器官|玻璃基|微球|液滴|微粒|微胶囊|微通道|声流控|数字微流控|LNP|脂质纳米|单细胞|数字\s*PCR|PINN|物理信息神经网络|CFD|代理模型|逆向设计|自驱动|光散射|In-situ\s*DLS|连续流|微反应|FDA|Lab on a Chip|Microsystems|OpenFOAM|3DuF|NeuralPDE|PINA|pyhamilton|艾玮得|毫厘|耀速|澎赞|达普|晶泰|剂泰|新格元|长光辰英|迈可隆|象生|微纳芯|宝利化|褚良银|潘大伟|骆广生",
    re.I,
)
_OFFTOPIC_PEN_RE = re.compile(
    r"一氧化碳报警器|燃气热水器|智能手机占比|大气和环境过程|紫外线灾难|庞加莱猜想|互联网加密|心力衰竭的干细胞|语言不平等|Internet Explorer|供暖一开始",
    re.I,
)


def _briefing_relevance(it: dict) -> tuple[int, str]:
    ai = it.get("ai") or {}
    title = to_simplified_zh(ai.get("title_zh") or it.get("title") or "")
    body = to_simplified_zh(ai.get("abstract_zh") or it.get("full_text") or it.get("sum") or "")
    blob = f"{title} {body[:600]}"
    if _OFFTOPIC_PEN_RE.search(blob):
        return (-20, it.get("date", ""))
    hits_t = len(_DOMAIN_POS_RE.findall(title))
    hits_b = len(_DOMAIN_POS_RE.findall(body[:600]))
    has_num = 2 if re.search(r"\d+(?:\.\d+)?\s*(?:亿元|万元|千万|百万|%|倍|μm|nm|★|期|PHASE)", blob, re.I) else 0
    has_ft = 2 if len(body) >= 240 else 0
    col_w = {"funding": 5, "company": 4, "patent": 4, "clinical": 4, "tool": 4, "topic": 3, "paper": 3, "industry": 1, "ai": 1}.get(it.get("col", ""), 0)
    promo_pen = -14 if re.search(r"开讲啦|大讲堂|展会咨询|展会预告|展览会|会议通知|^综述[：:]", title) else 0
    score = hits_t * 5 + min(hits_b, 6) * 2 + has_num + has_ft + col_w + promo_pen
    return (score, it.get("date", ""))


def _clean_brief_title(t: str) -> str:
    s = to_simplified_zh(t or "")
    s = re.sub(r"^\s*【[^】]{2,10}】\s*", "", s)
    s = re.sub(r"\s*[|｜\-–—]\s*(?:36氪首发|新浪财经|腾讯网|搜狐|澎湃新闻|美通社|电子工程专辑|投资界).*$", "", s)
    return s.strip()


def _short_topic(t: str, limit: int = 24) -> str:
    """按标点/词边界优雅缩短标题，绝不在半个词中间硬切。"""
    s = _clean_brief_title(t)
    s = re.sub(r"^\[[^\]]+\]\s*", "", s)
    m_repo = re.match(r"^([A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+))\s*(?:[（(][^）)]*[）)])?", s)
    if m_repo:
        full_r, short_r = m_repo.group(1), m_repo.group(2)
        return full_r if len(full_r) <= limit else short_r[:limit]
    if len(s) <= limit:
        return s
    # 优先取冒号/破折号/逗号前主句
    for sep in ("：", ":", "——", "—", "，", ","):
        idx = s.find(sep)
        if 7 <= idx <= limit:
            return s[:idx].strip()
    cut = s[:limit]
    # 避免在英文单词中间硬切
    if cut[-1].isascii() and cut[-1].isalnum() and len(s) > limit and s[limit].isascii() and s[limit].isalnum():
        sp = max(cut.rfind(" "), cut.rfind("-"), cut.rfind("/"))
        if sp >= 8:
            cut = cut[:sp]
    cut = cut.rstrip("，、；：—- ")
    return cut + "…"


def _trim_sentence(s: str, max_len: int = 112) -> str:
    s = latex_to_unicode(to_simplified_zh(s or "")).strip()
    s = re.sub(r"^[”’\"'」』》】、，,；;：:。.\s]+", "", s)
    s = re.sub(r"^(?:(?:香港|上海|北京|深圳|南京|广州|杭州)?\d{4}年\d+月\d+日\s*/[^/]{2,14}/\s*--?\s*|\d+月\d+日消息[，,：:]\s*|近日[，,]\s*|36氪获悉[，,]\s*|据报道[，,]\s*|开幕式上[，,]\s*|当天[，,]\s*|在这里[，,]\s*|随后[，,]\s*|国家知识产权局信息显示[，,]\s*)+", "", s).strip()
    s = re.sub(r"在知名期刊《[^》]+》(?:（[^）]+）)?发表一项重要研究[：:]\s*(?:研究团队|该团队)?", "", s)
    if len(s) > max_len:
        cut = s[:max_len]
        end = max(cut.rfind("。"), cut.rfind("；"), cut.rfind("，"), cut.rfind("："))
        s = cut[:end].rstrip("，、；： ") if end >= 44 else cut.rstrip("，、；： ") + "…"
    s = re.sub(r"[（(][^）)]*$", "", s).rstrip("，、；：—- ")
    if not s.endswith(("。", "！", "？", "…")):
        s += "。"
    return s


def _distill_fact_clause(it: dict, max_len: int = 112) -> str:
    """从原文提炼最干货的一句实质事实（优先含突破/指标/产品名/结论的句子，避开套话和纯背景铺垫）。"""
    ai = it.get("ai") or {}
    col = it.get("col", "")
    body = to_simplified_zh(ai.get("abstract_zh") or it.get("full_text") or it.get("sum") or "")
    body = re.sub(r"^(?:计算机科学\s*>\s*[^\n]{2,30}\s*)?(?:标题[：:][^\n]{4,120}\s*)?(?:查看\s*PDF[^\n]{0,20})?(?:摘要[：:]\s*)", "", body)
    sents = [
        s.strip()
        for s in _split_zh_sentences(body)
        if len(s) >= 20
        and not _OFFTOPIC_PEN_RE.search(s)
        and not re.search(r"动态渲染站点|点击右上角|原网页链接|专利摘要显示$", s)
    ]
    if not sents:
        return _trim_sentence(_clean_brief_title(ai.get("title_zh") or it.get("title") or ""), max_len)

    def _sent_rank(idx_s: tuple[int, str]) -> tuple[int, int]:
        idx, s = idx_s
        sc = len(_DOMAIN_POS_RE.findall(s)) * 3
        if re.search(r"\d+(?:\.\d+)?\s*(?:亿元|万元|千万|百万|%|倍|μm|nm|天|周|个组)", s):
            sc += 6
        if re.search(r"推出|发布|突破|入选|完成.*融资|开发了一种|提出了|表明|实现|降低|提升|缩小|获批|授权|核心优势|证明|预测|量产", s):
            sc += 6
        if col == "paper" and re.search(r"通常被建模|传统.*局限|在很大程度上仍未被探索|众所周知|日益增长的需求", s):
            sc -= 6
        if re.search(r"启幕|致辞|圆满落幕|为了获得最佳体验|传统离线检测通常|发表一项重要研究|许多研究报道了", s):
            sc -= 7
        return (sc, -idx)

    best = max(enumerate(sents[:10]), key=_sent_rank)[1]
    return _trim_sentence(best, max_len)


def _pack_ref(it: dict) -> dict:
    return {
        "id": it.get("id", ""),
        "col": it.get("col", ""),
        "date": it.get("date", ""),
        "src": it.get("src", ""),
        "label": _reader_headline(it),
    }


def build_executive_briefing(items: list[dict], cfg: dict, use_llm: bool = False) -> dict:
    """整理可回查的专题资料，保留可选的在线简报。"""
    today = today_str()

    def top_by_col(cols: tuple[str, ...], n: int = 5, min_score: int = 4) -> list[dict]:
        cand = [x for x in items if x.get("col") in cols]
        scored = [(_briefing_relevance(x), x) for x in cand]
        scored = [p for p in scored if p[0][0] >= min_score]
        scored.sort(key=lambda p: p[0], reverse=True)
        return [p[1] for p in scored[:n]]

    top_co = top_by_col(("company",), n=8, min_score=6)
    top_fund = top_by_col(("funding",), n=5, min_score=5)
    top_pat = top_by_col(("patent",), n=5, min_score=5)
    top_clin = top_by_col(("clinical",), n=5, min_score=3)
    top_paper = top_by_col(("paper",), n=6, min_score=6)
    top_topic = top_by_col(("topic",), n=4, min_score=3)
    top_tool = top_by_col(("tool",), n=8, min_score=4)
    top_reg = [
        x for x in items
        if x.get("col") in ("industry", "company")
        and re.search(r"FDA|监管|标准|NMPA|替代动物", (x.get("ai") or {}).get("title_zh", "") + x.get("title", ""), re.I)
        and _briefing_relevance(x)[0] >= 5
    ][:3]

    # 若启用了大模型并请求深度重撰，由大模型基于高信号素材直接撰写专业内参
    if use_llm and llm_is_ready(cfg):
        pool = (top_co[:4] + top_fund[:3] + top_pat[:3] + top_clin[:3] + top_paper[:4] + top_topic[:2] + top_tool[:3] + top_reg[:2])
        seen_ids: set[str] = set()
        uniq_pool = []
        for x in pool:
            if x["id"] not in seen_ids:
                seen_ids.add(x["id"])
                uniq_pool.append(x)
        fact_lines = []
        for x in uniq_pool[:22]:
            t = _clean_brief_title((x.get("ai") or {}).get("title_zh") or x.get("title", ""))
            fact_lines.append(f"[{x['id']}] ({x.get('col')}, {x.get('date')}, {x.get('src')}) {t} —— {_distill_fact_clause(x, 140)}")
        prompt = f"""你是顶级微流控与 AI4S 产业研究主编，请基于以下 {len(fact_lines)} 条真实最新情报，撰写一份高密度的《每日主编早报与深度研判》（严格输出合法 JSON，全部使用大陆简体中文）。

写作硬要求：
1. 禁止写“累计收录 X 条”“保持高活跃度”“最新报道聚焦《标题1》《标题2》”这类空洞流水账模板；
2. 必须把“哪家机构/公司做了什么具体突破、核心指标/金额/专利是什么、背后的产业或技术信号是什么”说透；
3. 每条要点必须包含 2-4 处 **重点加粗**（核心实体、硬指标、关键结论），且 refs 必须填写对应素材中括号里的真实 item_id（不能臆造 ID 或数据）。

真实素材列表：
{chr(10).join(fact_lines)}

返回严格 JSON 格式：
{{
  "headline": "一句有洞察力的主标题（18-32字，点出本期最核心的技术或产业拐点）",
  "lead": "2句话宏观研判导语（60-110字，串联硬件、算法与商业化主线）",
  "sections": [
    {{
      "key": "signals", "badge": "核心研判", "color": "accent", "title": "本期 3 个最值得关注的关键信号",
      "points": [{{"lead": "6-12字短标题", "text": "70-120字带**重点标粗**的深度分析", "refs": ["item_xxx"]}}]
    }},
    {{
      "key": "industry", "badge": "产业 · 融资 · 专利", "color": "amber", "title": "企业新品、投融资与核心专利拆解",
      "points": [{{"lead": "...", "text": "...", "refs": ["item_xxx"]}}]
    }},
    {{
      "key": "tech", "badge": "论文 · 学者 · 临床", "color": "blue", "title": "顶刊算法突破、重点团队与临床转化",
      "points": [{{"lead": "...", "text": "...", "refs": ["item_xxx"]}}]
    }},
    {{
      "key": "action", "badge": "工具 · 研判 · 建议", "color": "green", "title": "可复用开源工具与下一步行动建议",
      "points": [{{"lead": "...", "text": "...", "refs": ["item_xxx"]}}]
    }}
  ]
}}"""
        try:
            raw = call_llm(
                [
                    {"role": "system", "content": "你是严谨尖锐的科技产业与科研情报主编，只输出合法 JSON，绝不写空洞套话。"},
                    {"role": "user", "content": prompt},
                ],
                cfg,
                json_mode=True,
            )
            parsed = _extract_json_block(raw)
            id_map = {x["id"]: x for x in items}
            for sec in parsed.get("sections") or []:
                for pt in sec.get("points") or []:
                    pt["text"] = to_simplified_zh(pt.get("text") or "")
                    pt["lead"] = to_simplified_zh(pt.get("lead") or "")
                    pt["refs"] = [_pack_ref(id_map[rid]) for rid in (pt.get("refs") or []) if rid in id_map][:2]
            parsed["headline"] = to_simplified_zh(parsed.get("headline") or "")
            parsed["lead"] = to_simplified_zh(parsed.get("lead") or "")
            parsed["mode"] = "llm"
            parsed["model"] = cfg.get("llm", {}).get("model", "LLM")
            parsed["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
            return parsed
        except Exception:
            pass

    # 按资料日期组织线索，区分来源事实与待核问题。历史文献可以作为背景，不代替当日进展。
    groups = [
        ("cap", "灭火微胶囊", "accent", "受热后何时释放灭火剂？",
         r"灭火微胶?囊|全氟己酮.{0,16}(?:微胶?囊|贴片)|微胶?囊.{0,12}灭火",
         "分别记录灭火剂的实测释放温度和热重分析测得的分解温度。向供应方核实触发时间、用量、适用空间及复燃情况。"),
        ("mof", "金属有机框架", "blue", "连续合成的产能如何比较？",
         r"(?:微流控|微通道|连续流|连续合成|连续制备).{0,14}(?:金属有机[框骨]架|MOF|UTSA-16)|(?:金属有机[框骨]架|MOF).{0,18}(?:连续合成|连续制备|微通道.{0,5}制备|连续流合成)",
         "先确认连续合成的产物是否为框架材料本身。比较单位体积、单位时间的产量时，核对干品质量、反应器有效体积、运行时长和停留时间。"),
        ("ps", "导电微球", "amber", "基球压缩后，镀层能否保持导通？",
         r"导电微球|镀镍微球|导电粒子|各向异性导电膜|种子溶胀",
         "比较基球的粒径、压缩模量和回复率。镀镍后，在相同的压缩率和载荷下测量接触电阻，检查镀层是否开裂。"),
        ("silica", "二氧化硅微球", "green", "不同批次的粒径是否可比？",
         r"二氧化硅.{0,10}微球|硅胶微球|间隔物硅球|球形硅微粉",
         "分别记录液滴、干燥后微球和烧结后微球的粒径。比较显微图时注明标尺、样本数及粒径变异系数，并核对杂质含量和开裂率。"),
    ]
    latest = max((x["date"] for x in items if x.get("date")), default=today)
    sections = []
    for key, badge, color, title, pattern, question in groups:
        matches = []
        for item in items:
            if (item.get("project") or {}).get("bodyUnverified") or not item.get("id"):
                continue
            heading = _reader_headline(item)
            if key == "mof" and re.search(r"(?:负载|固定|传感器|催化器件|薄膜光催化)", heading):
                continue
            if re.search(pattern, heading, re.I) and (item.get("col") in ("paper", "patent", "topic")):
                matches.append(item)
        points = []
        if matches:
            # 先选直接讨论材料制备、结构或测量的文献，再按日期排序。
            focus = {"cap": r"全氟己酮|灭火微胶?囊", "mof": r"连续合成|连续制备|连续流",
                     "ps": r"基球|镀镍导电微球|压缩|溶胀|镀层|表面带凸起", "silica": r"单分散|粒径|球形度|杂质"}
            source = max(matches, key=lambda x: (bool(re.search(focus[key], _reader_headline(x))), x.get("date") or ""))
            ref = _pack_ref(source)
            ref["label"] = "查看专利" if source.get("col") == "patent" else "查看论文"
            points.append({"lead": f"{ref['date']} · {_reader_headline(source)}",
                           "text": _reader_fact(source), "refs": [ref]})
        points.append({"lead": "对接时请核实" if matches else "暂无匹配文献，建议核实",
                       "text": question, "refs": []})
        sections.append({"key": key, "badge": badge, "color": color, "title": title, "points": points})
    return {
        "date": latest,
        "headline": "四个研发方向，哪些问题值得跟进？",
        "lead": f"资料更新至 {latest}。下方日期为论文或专利的发布日期。招标截止时间和会议日程可在「项目」中查看。",
        "sections": sections,
        "mode": "structured_synthesis",
        "model": "本地资料整理",
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }


def _reader_headline(item: dict) -> str:
    return ((item.get("ai") or {}).get("title_zh") or item.get("title") or "").replace("**", "").strip()


def _reader_fact(item: dict) -> str:
    """只取完整句子，保留单位与小数，不从标题推断结果。"""
    ai = item.get("ai") or {}
    for value in (ai.get("card_summary"), ai.get("abstract_zh"), item.get("sum")):
        value = (value or "").replace("**", "").strip()
        if re.search(r"[\u4e00-\u9fff]", value) and not _READER_NOISE_RE.search(value) and not _foreign_prose(value):
            if 10 <= len(value) <= 128 and value.endswith(("。", "！", "？")) and "\n" not in value:
                return value
            match = re.match(r"[^。！？…\n]{10,150}[。！？]", value)
            if match:
                return match.group()
    return "请查阅来源资料，确认研究范围和测试条件。"


def build_weekly_archive(items: list[dict]) -> list[dict]:
    """按 ISO 自然周自动聚合归档，按微流控/AI 相关度筛选真正高信号周报看点与深度综述。"""
    buckets: dict[str, list[dict]] = {}
    for it in items:
        d_s = it.get("date") or ""
        try:
            d_obj = dt.date.fromisoformat(d_s[:10])
        except Exception:
            continue
        iso = d_obj.isocalendar()
        wk_key = f"{iso.year}-W{iso.week:02d}"
        buckets.setdefault(wk_key, []).append(it)

    archive: list[dict] = []
    for wk in sorted(buckets.keys(), reverse=True)[:8]:
        arr = sorted(buckets[wk], key=lambda x: _briefing_relevance(x), reverse=True)
        dates = sorted(x.get("date", "") for x in arr if x.get("date"))
        span = f"{dates[0][5:]} ~ {dates[-1][5:]}" if dates else wk
        cnt = {
            "total": len(arr),
            "company": sum(1 for x in arr if x.get("col") in ("company", "funding", "patent")),
            "funding": sum(1 for x in arr if x.get("col") == "funding"),
            "patent": sum(1 for x in arr if x.get("col") == "patent"),
            "clinical": sum(1 for x in arr if x.get("col") == "clinical"),
            "paper": sum(1 for x in arr if x.get("col") in ("paper", "topic")),
            "tool": sum(1 for x in arr if x.get("col") == "tool"),
            "ai": sum(1 for x in arr if x.get("col") in ("ai", "industry")),
        }
        relevant = [x for x in arr if _briefing_relevance(x)[0] >= 4] or arr
        highlights = []
        used: set[str] = set()
        for col_pref in ("funding", "patent", "company", "clinical", "paper", "tool", "topic", "ai"):
            for x in [i for i in relevant if i.get("col") == col_pref and i.get("id") not in used][:2]:
                used.add(x["id"])
                highlights.append({
                    "id": x.get("id", ""),
                    "col": x.get("col", ""),
                    "date": x.get("date", ""),
                    "src": x.get("src", ""),
                    "title": _clean_brief_title((x.get("ai") or {}).get("title_zh") or x.get("title", "")),
                    "summary": _reader_fact(x),
                })
        overview = (
            f"本周共收录 {len(arr)} 条资料。其中企业、融资与专利动态 {cnt['company']} 条，"
            f"临床试验 {cnt['clinical']} 项，论文与专题 {cnt['paper']} 篇，开源工具 {cnt['tool']} 个，人工智能与行业资讯 {cnt['ai']} 条。"
        )
        archive.append({
            "week": wk,
            "span": span,
            "counts": cnt,
            "overview": overview,
            "highlights": highlights[:10],
        })
    return archive


def build_daily_summary_paragraphs(items: list[dict], cfg: dict, briefing: dict | None = None) -> list[dict]:
    """保持与 Markdown 导出、飞书/企微/邮件推送兼容的精炼中文综述段落（同步自 executive briefing）。"""
    br = briefing or build_executive_briefing(items, cfg, use_llm=False)
    out = [{"title": br.get("headline", ""), "text": re.sub(r"\*\*", "", br.get("lead", ""))}]
    for sec in br.get("sections") or []:
        joined = " ".join(f"{pt.get('lead','')}：{re.sub(r'[*]{2}', '', pt.get('text',''))}" for pt in (sec.get("points") or [])[:3])
        if joined:
            out.append({"title": sec.get("title", sec.get("badge", "")), "text": joined})
    return out


def stable_id(seed_str: str) -> str:
    return "item_" + hashlib.sha1(seed_str.encode("utf-8")).hexdigest()[:12]


def today_str() -> str:
    return dt.date.today().isoformat()


def parse_any_date(raw: str | None) -> str:
    if not raw:
        return today_str()
    s = raw.strip()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    try:
        parsed = email.utils.parsedate_to_datetime(s)
        return parsed.date().isoformat()
    except Exception:
        pass
    m2 = re.search(r"(\d{4})[/年](\d{1,2})[/月](\d{1,2})", s)
    if m2:
        return f"{int(m2.group(1)):04d}-{int(m2.group(2)):02d}-{int(m2.group(3)):02d}"
    return today_str()


def reconstruct_openalex_abstract(inv: dict | None) -> str:
    if not inv or not isinstance(inv, dict):
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inv.items():
        if isinstance(idxs, list):
            for idx in idxs:
                positions.append((idx, word))
    if not positions:
        return ""
    positions.sort(key=lambda x: x[0])
    text = " ".join(w for _, w in positions)
    return re.sub(r"\s+([,.;:?!\)])", r"\1", text).strip()


class ReadableHTMLParser(HTMLParser):
    """纯标准库网页正文抽取器（借鉴 Readability 段落密度思路）。"""
    SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "nav", "header", "footer", "aside", "form", "button", "title", "figcaption"}
    BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "pre", "div", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.in_main = 0
        self.current_tag = ""
        self.buf: list[str] = []
        self.main_blocks: list[str] = []
        self.all_blocks: list[str] = []

    def _flush(self) -> None:
        txt = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        self.buf.clear()
        if len(txt) < 18:
            return
        if self.in_main > 0:
            self.main_blocks.append(txt)
        self.all_blocks.append(txt)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        attr_map = dict(attrs)
        cls_id = ((attr_map.get("class") or "") + " " + (attr_map.get("id") or "")).lower()
        if t in {"article", "main"} or re.search(r"(article|post|entry|content|story|abstract)[-_]?(body|content|text|main)?", cls_id):
            self.in_main += 1
        if t in self.BLOCK_TAGS:
            self._flush()
            self.current_tag = t

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth > 0:
            return
        if t in self.BLOCK_TAGS:
            self._flush()
        if t in {"article", "main"} and self.in_main > 0:
            self.in_main -= 1

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0:
            self.buf.append(data)

    NOISE_RE = re.compile(
        r"(skip to main content|thank you for visiting nature\.com|browser version with limited support|"
        r"view saved research|download nature podcast|home\s*»|microfluidic flow controllers\s+microfluidic|"
        r"advertisement|accept all cookies|manage preferences|sign up for the nature briefing|"
        r"copyright ©|all rights reserved|京ICP备|沪ICP备|粤ICP备|扫码关注|微信扫一扫|下载客户端|打开APP阅读|海量资讯、精准解读|"
        r"责任编辑：|免责声明|本文仅代表作者观点|分享到微信|点击下方卡片关注|wx_img|wp-content/uploads|"
        r"缩小字体|放大字体|新浪首页|新浪众测|语音播报|返回顶部|相关新闻|新浪财经APP|返回搜狐|搜狐首页|查看更多|用微信扫码|客户端打开|举报/反馈|评论\s*收藏|微博\s*微信\s*分享)",
        re.I,
    )
    DATELINE_RE = re.compile(r"^(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?\s*(?:\d{1,2}:\d{2})?|(?:来源|作者|发布时间|时间)\s*[:：]).{0,32}$")

    CUTOFF_RE = re.compile(
        r"(“掌”握科技鲜闻|微信搜索.{0,20}关注|扫描.{0,12}二维码|新浪简介|广告服务|About\s+Sina|"
        r"^相关阅读|^推荐阅读|^延伸阅读|^猜你喜欢|^热门评论|^更多精彩|^往期推荐|^往期回顾|"
        r"特别声明：以上内容|版权归原作者所有|未经授权禁止转载|关注.{0,14}公众号|原标题：|来源：.{0,15}声明|"
        r"^References$|^Related\s+(?:articles|stories|news)|^More\s+from\s+Nature|^Sign up for)",
        re.I,
    )

    def get_text(self, max_chars: int = 8000) -> str:
        self._flush()
        blocks = self.main_blocks if sum(len(x) for x in self.main_blocks) >= 240 else self.all_blocks
        seen = set()
        uniq = []
        for b in blocks:
            b = re.sub(r"<\s*/?\s*[a-zA-Z][^>]{0,400}>", " ", b)
            b = re.sub(r"https?://\S+\.(?:png|jpg|jpeg|gif|webp)\S*", "", b, flags=re.I)
            b = re.sub(r"\s+", " ", b).strip()
            if self.CUTOFF_RE.search(b):
                break
            if len(b) < 20 or self.NOISE_RE.search(b) or self.DATELINE_RE.match(b):
                continue
            k = b[:60]
            if k not in seen:
                seen.add(k)
                uniq.append(b)
        out = "\n\n".join(uniq)
        return out[:max_chars].strip()


_JS_LEAK_RE = re.compile(
    r"window\.[a-zA-Z_]|document\.head|performance\.now\(|Object\.freeze|function\s+[a-zA-Z_]\w*\(|__webpack|JSON\.parse\(|console\.error\(|use strict",
    re.I,
)


def clean_article_paragraphs(text: str, title: str = "") -> str:
    """对正文按段去噪，屏蔽前端 JS 代码泄漏，并在命中文章结尾声明/推荐列表标记时立刻截断后续无关内容。"""
    if not text:
        return ""
    if len(_JS_LEAK_RE.findall(text[:1600])) >= 2:
        return ""
    tk = norm_key(title)[:32]
    out = []
    for para in re.split(r"\n+", clean_reader_text(text)):
        p = para
        p = re.sub(r"^(?:计算机科学\s*>\s*[^\n]{2,30}\s*)?(?:标题[：:]\s*[^\n]{4,120}\s*)?(?:查看\s*PDF\s*HTML（实验）\s*)?(?:摘要[：:]\s*)", "", p)
        p = re.sub(r"为了获得最佳体验，我们建议您使用更新版本的浏览器[^。！？]*[。！？]?\s*(?:与此同时[^。！？]*[。！？]?\s*)?", "", p)
        p = re.sub(r"\s+", " ", p).strip()
        if not p or _JS_LEAK_RE.search(p):
            continue
        if ReadableHTMLParser.CUTOFF_RE.search(p):
            break
        if len(p) < 16:
            continue
        if ReadableHTMLParser.NOISE_RE.search(p) or ReadableHTMLParser.DATELINE_RE.match(p):
            continue
        if tk and len(tk) >= 10 and norm_key(p)[:32] == tk and len(p) <= len(title) + 28:
            continue
        out.append(p)
    return "\n\n".join(out)


def html_to_paragraphs(raw_html: str, max_chars: int = 8000) -> str:
    if not raw_html:
        return ""
    if trafilatura is not None:
        try:
            ext = trafilatura.extract(raw_html, include_comments=False, include_tables=True, favor_precision=True)
            if ext and len(ext.strip()) >= 120:
                cleaned = clean_article_paragraphs(ext)
                if cleaned:
                    return cleaned[:max_chars].strip()
        except Exception:
            pass
    p = ReadableHTMLParser()
    try:
        p.feed(raw_html)
        txt = p.get_text(max_chars=max_chars)
        return clean_article_paragraphs(txt)[:max_chars].strip() if txt else ""
    except Exception:
        return ""


def fetch_article_fulltext(url: str, timeout: int = 12, *, bid: bool = False) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        return parse_article_fulltext(http_get(url, timeout=timeout), bid=bid)
    except Exception:
        return ""


def parse_article_fulltext(raw: bytes, *, bid: bool = False) -> str:
    """解析已取回的正文，供本地服务复用，不发起网络请求。"""
    try:
        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        if raw.lstrip().startswith(b"%PDF-") or raw[:4] in (b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff"):
            return ""
        # 粗判编码
        charset = "utf-8"
        m = re.search(rb'charset=["\']?([a-zA-Z0-9_-]+)', raw[:2048], re.I)
        if m:
            charset = m.group(1).decode("ascii", errors="ignore") or "utf-8"
        text = raw.decode(charset, errors="replace")
        out = html_to_paragraphs(text, max_chars=9000)
        if len(out) < 140:
            # 高校招采常见 VSB/CMS 正文容器兜底抽取
            m_cms = re.search(
                r'<div[^>]+(?:id=["\']vsb_content[^"\']*["\']|class=["\'][^"\']*v_news_content[^"\']*["\'])[^>]*>(.*?)</div>\s*(?:<div|</form|</td|</section)',
                text,
                re.S | re.I,
            )
            if m_cms:
                cms_txt = re.sub(r"<(br|p|/p|/div|/tr|/li)\b[^>]*>", "\n", m_cms.group(1), flags=re.I)
                cms_txt = html.unescape(re.sub(r"<[^>]+>", " ", cms_txt))
                lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in cms_txt.splitlines()]
                cms_clean = "\n\n".join(ln for ln in lines if ln)[:9000]
                if len(cms_clean) > len(out):
                    out = cms_clean
        if bid:
            # 通用正文提取会丢弃短行。复用本次下载的 HTML 找回公告里的联系人及电话。
            public = re.sub(r"<(header|footer|nav)\b[^>]*>.*?</\1\s*>", " ", text, flags=re.S | re.I)
            out = alerts.bid_excerpt(out, 9000, source=alerts.plain(public))
        return out
    except Exception:
        return ""


# ==================== 多源抓取器 ====================

def _openalex_work_to_item(w: dict, col: str, tags: list[str], source_label: str) -> dict | None:
    title = clean_text(w.get("display_name") or w.get("title") or "")
    if not title:
        return None
    doi_raw = w.get("doi") or ""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi_raw, flags=re.I).strip()
    primary = w.get("primary_location") or {}
    src_obj = primary.get("source") or {}
    journal = clean_text(src_obj.get("display_name") or "")
    landing = primary.get("landing_page_url") or doi_raw or w.get("id") or ""
    oa = w.get("open_access") or {}
    best_oa = w.get("best_oa_location") or {}
    pdf_url = best_oa.get("pdf_url") or oa.get("oa_url") or primary.get("pdf_url") or ""
    if pdf_url and not pdf_url.startswith("http"):
        pdf_url = ""
    authors_list = [
        (a.get("author") or {}).get("display_name", "")
        for a in (w.get("authorships") or [])[:10]
    ]
    authors = ", ".join(x for x in authors_list if x)
    if len(w.get("authorships") or []) > 10:
        authors += " et al."
    pub_date = parse_any_date(w.get("publication_date"))
    if pub_date > today_str():
        pub_date = today_str()
    year = str(w.get("publication_year") or pub_date[:4])
    abstract = reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
    if len(abstract.strip()) < 80:
        return None
    cited = int(w.get("cited_by_count") or 0)
    sum_short = (abstract[:280] + "…") if len(abstract) > 280 else abstract
    if not sum_short:
        sum_short = f"发表于 {journal or '学术期刊'}（{year}），作者：{authors or '见原文'}。"

    now_ms = int(dt.datetime.now().timestamp() * 1000)
    return {
        "id": stable_id(doi or landing or title),
        "date": pub_date,
        "fetched_date": today_str(),
        "col": col,
        "title": title,
        "sum": sum_short,
        "full_text": abstract,
        "nature": "事实",
        "verify": "ok" if doi else "warn",
        "src": journal or source_label,
        "url": landing,
        "pdf_url": pdf_url,
        "code_url": "",
        "rel": source_label,
        "tags": list(dict.fromkeys(tags + ([journal] if journal and len(journal) <= 26 else []))),
        "star": False,
        "read": False,
        "done": False,
        "notes": "",
        "paper": {
            "authors": authors,
            "journal": journal,
            "year": year,
            "doi": doi,
            "cited_by": cited,
            "is_oa": bool(oa.get("is_oa")),
        },
        "ai": {},
        "source_type": "openalex",
        "created": now_ms,
        "updated": now_ms,
    }



def _matches_query(q: dict, title: str, abstract: str, *, title_only=False) -> bool:
    title = title.lower()
    text = title + " " + abstract.lower()
    # Crossref 的单词门槛仍只看标题，组约束与排除词沿用主检索规则。
    candidates = [k.lower() for k in q.get("must_any") or [] if k]
    if candidates and not any(k in (title if title_only else text) for k in candidates):
        return False
    for group in q.get("must_all_groups") or []:
        if group and not any(k.lower() in text for k in group if k):
            return False
    return not any(k.lower() in title for k in q.get("exclude_any") or [] if k)


def _source_error(exc):
    if isinstance(exc, SourcePaused):
        return {"status": "warn", "error": str(exc)}
    if isinstance(exc, urllib.error.HTTPError):
        error = f"HTTP {exc.code}"
    elif isinstance(exc, OSError):
        error = "网络请求失败"
    else:
        error = "检索响应解析失败"
    return {"status": "error", "error": error}


def _project_crossref(q: dict, since: str, until: str, limits: SourceLimits, excluded_dois=()) -> list[dict]:
    """项目论文主源不可用时，只用配置中的公开检索词查询题录。"""
    params = urllib.parse.urlencode({
        "query.title": q["query"], "rows": 8,
        "select": "title,DOI,abstract,published,container-title,author",
        "filter": f"from-pub-date:{since},until-pub-date:{until}",
    })
    works = limits.call(http_get_json, "https://api.crossref.org/works?" + params, timeout=16)["message"]["items"]
    accepted = []
    seen = set(excluded_dois)
    for work in works:
        title = clean_text((work.get("title") or [""])[0])
        doi = _doi_key(work.get("DOI"))
        if not doi or doi in seen or not title:
            continue
        parts = (work.get("published") or {}).get("date-parts") or [[]]
        try:
            pub_date = dt.date(*parts[0]).isoformat()
        except (TypeError, ValueError):
            continue
        if not since <= pub_date <= until:
            continue
        journal = (work.get("container-title") or [""])[0]
        authors = ", ".join((a.get("given","") + " " + a.get("family","")).strip()
                            for a in (work.get("author") or [])[:10])
        abstract = html_to_paragraphs(work.get("abstract") or "", max_chars=9000)
        if not _matches_query(q, title, abstract, title_only=True):
            continue
        seen.add(doi)
        now = int(dt.datetime.now().timestamp() * 1000)
        accepted.append({
            "id": stable_id(doi), "date": pub_date, "fetched_date": until,
            "title": title, "url": "https://doi.org/" + doi, "col": "paper",
            "src": journal or "Crossref", "rel": "Crossref · " + q["name"],
            "sum": abstract[:280] or "仅收录题录，摘要和结论请核对原文。",
            "full_text": abstract, "source_type": "crossref", "tags": q["tags"],
            "paper": {"authors": authors, "doi": doi, "journal": journal, "year": pub_date[:4]},
            "nature": "事实", "verify": "warn", "star": False, "read": False,
            "done": False, "notes": "", "ai": {}, "pdf_url": "", "code_url": "",
            "created": now, "updated": now,
        })
        if len(accepted) >= int(q.get("per_page", 3)):
            break
    return accepted


def fetch_openalex_queries(cfg: dict, limits=None) -> tuple[list[dict], list[dict]]:
    limits = limits or SourceLimits()
    items: list[dict] = []
    logs: list[dict] = []
    days = int(cfg.get("app", {}).get("lookback_days", 120))
    today = today_str()
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    blocked = excluded_paper_dois(cfg)
    for q in cfg.get("sources", {}).get("openalex_queries", []):
        name = q.get("name", "OpenAlex")
        per_page = int(q.get("per_page", 8))
        q_val = urllib.parse.quote(q.get("query", ""))

        def search(start):
            url = (
                f"https://api.openalex.org/works?"
                f"filter=title_and_abstract.search:{q_val},has_abstract:true,from_publication_date:{start},to_publication_date:{today}"
                f"&sort=publication_date:desc&per-page={per_page * 2}"
            )
            return limits.call(http_get_json, url, timeout=16)["results"]

        log = {"source": f"OpenAlex: {name}", "status": "ok", "count": 0}
        try:
            results = search(since)
            if len(results) < 3 and days < 365:
                try:
                    results = results + search((dt.date.today() - dt.timedelta(days=365)).isoformat())
                except Exception as exc:
                    # 扩窗失败也可使用首轮结果。
                    log.update(status="warn", error="扩展检索失败，" + _source_error(exc)["error"])
            seen = blocked.copy()
            for w in results:
                if log["count"] >= per_page:
                    break
                it = _openalex_work_to_item(w, q.get("col", "paper"), q.get("tags", []), f"OpenAlex · {name}")
                if not it or not _matches_query(q, it["title"], it["full_text"]):
                    continue
                key = _paper_doi(it) or it["id"]
                if key in seen:
                    continue
                seen.add(key)
                items.append(it)
                log["count"] += 1
        except Exception as exc:
            log.update(_source_error(exc))
        logs.append(log)
        if log["status"] != "ok" and not log["count"] and q.get("crossref_fallback"):
            try:
                backup = _project_crossref(q, since, today, limits, blocked)
                items.extend(backup)
                logs.append({"source": f"Crossref: {name}", "status": "ok", "count": len(backup)})
            except Exception as exc:
                logs.append({"source": f"Crossref: {name}", "count": 0, **_source_error(exc)})
    return items, logs


def fetch_openalex_scholars(cfg: dict, limits=None) -> tuple[list[dict], list[dict]]:
    limits = limits or SourceLimits()
    items: list[dict] = []
    logs: list[dict] = []
    for sc in cfg.get("sources", {}).get("openalex_scholars", []):
        name = sc.get("name", "学者追踪")
        author_q = sc.get("author_query", "")
        inst_hint = (sc.get("institution_hint") or "").lower()
        topic_f = (sc.get("topic_filter") or "").lower()
        per_page = int(sc.get("per_page", 8))
        try:
            # 1) 搜索匹配该学者的 OpenAlex ID（按所属机构精准消歧，避免重名误匹配）
            aq = urllib.parse.quote(author_q)
            adata = limits.call(http_get_json, f"https://api.openalex.org/authors?search={aq}&per-page=12", timeout=15)
            authors = adata.get("results") or []
            author_id = ""
            hints = [inst_hint] if inst_hint else ["sichuan", "tsinghua", "harvard", "eth"]
            for a in authors:
                insts = " ".join(
                    (i.get("display_name") or "") for i in (a.get("affiliations") or []) for i in [i.get("institution") or {}]
                ).lower()
                last_insts = " ".join((x.get("display_name") or "") for x in (a.get("last_known_institutions") or [])).lower()
                all_inst = f"{insts} {last_insts}"
                if any(k and k in all_inst for k in hints):
                    author_id = (a.get("id") or "").rsplit("/", 1)[-1]
                    break
            if not author_id and authors:
                author_id = (authors[0].get("id") or "").rsplit("/", 1)[-1]

            if author_id:
                wurl = f"https://api.openalex.org/works?filter=author.id:{author_id},has_abstract:true&sort=publication_date:desc&per-page={min(per_page * 3, 35)}"
            else:
                q_str = urllib.parse.quote(f"{author_q} {topic_f}".strip())
                wurl = f"https://api.openalex.org/works?search={q_str}&filter=has_abstract:true&sort=publication_date:desc&per-page={min(per_page * 3, 35)}"

            results = limits.call(http_get_json, wurl, timeout=16).get("results") or []
            cnt = 0
            for w in results:
                if cnt >= per_page:
                    break
                title_l = (w.get("display_name") or "").lower()
                abs_txt = reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
                if topic_f and topic_f not in title_l and topic_f not in abs_txt.lower():
                    # 若有足够多匹配项则优先相关主题；若无则保留最近代表作
                    if len(results) > per_page:
                        continue
                it = _openalex_work_to_item(w, sc.get("col", "topic"), sc.get("tags", []), f"学者追踪 · {name}")
                if it:
                    items.append(it)
                    cnt += 1
            logs.append({"source": f"学者追踪: {name}", "status": "ok", "count": cnt})
        except Exception as e:
            logs.append({"source": f"学者追踪: {name}", "count": 0, **_source_error(e)})
    return items, logs


def fetch_openalex_journals(cfg: dict, limits=None) -> tuple[list[dict], list[dict]]:
    """按顶刊 ISSN（如 Lab on a Chip、Microsystems & Nanoengineering）追踪微流控旗舰期刊最新论文。"""
    limits = limits or SourceLimits()
    items: list[dict] = []
    logs: list[dict] = []
    lookback = int(cfg.get("app", {}).get("lookback_days", 120))
    from_date = (dt.date.today() - dt.timedelta(days=max(lookback, 180))).isoformat()
    to_date = today_str()
    for j in cfg.get("sources", {}).get("openalex_journals", []):
        name = j.get("name", "Journal")
        issn = (j.get("issn") or "").strip()
        if not issn:
            continue
        per_page = int(j.get("per_page", 6))
        url = (
            f"https://api.openalex.org/works?"
            f"filter=primary_location.source.issn:{urllib.parse.quote(issn)},"
            f"has_abstract:true,from_publication_date:{from_date},to_publication_date:{to_date}"
            f"&sort=publication_date:desc&per-page={per_page}"
        )
        try:
            data = limits.call(http_get_json, url, timeout=16)
            cnt = 0
            for w in data.get("results", []):
                it = _openalex_work_to_item(w, j.get("col", "paper"), j.get("tags", []), f"顶刊 · {name}")
                if it:
                    items.append(it)
                    cnt += 1
            logs.append({"source": f"顶刊追踪: {name}", "status": "ok", "count": cnt})
        except Exception as e:
            logs.append({"source": f"顶刊追踪: {name}", "count": 0, **_source_error(e)})
    return items, logs


def fetch_github_repos(cfg: dict) -> tuple[list[dict], list[dict]]:
    """通过 GitHub 公共搜索 API 追踪 AI + 微流控 / PINN / 自驱动实验室活跃开源项目。"""
    items: list[dict] = []
    logs: list[dict] = []
    now_ms = int(dt.datetime.now().timestamp() * 1000)
    for gq in cfg.get("sources", {}).get("github_queries", []):
        name = gq.get("name", "GitHub 开源")
        q = urllib.parse.quote(gq.get("query", "microfluidics"))
        per_page = int(gq.get("per_page", 5))
        url = f"https://api.github.com/search/repositories?q={q}&sort=updated&order=desc&per_page={per_page}"
        try:
            data = http_get_json(url, headers={"Accept": "application/vnd.github+json"}, timeout=15)
            cnt = 0
            for repo in data.get("items", []):
                full_name = repo.get("full_name") or ""
                html_url = repo.get("html_url") or ""
                if not full_name or not html_url:
                    continue
                desc = clean_text(repo.get("description") or "")
                stars = int(repo.get("stargazers_count") or 0)
                forks = int(repo.get("forks_count") or 0)
                lang = repo.get("language") or "多语言"
                topics = [str(t) for t in (repo.get("topics") or [])[:6]]
                gh_hay = f"{full_name} {desc} {' '.join(topics)}".lower()
                gh_must_any = [k.lower() for k in (gq.get("must_any") or []) if k]
                if gh_must_any and not any(k in gh_hay for k in gh_must_any):
                    continue
                gh_groups = gq.get("must_all_groups") or []
                if gh_groups and not all(any(k.lower() in gh_hay for k in grp if k) for grp in gh_groups if grp):
                    continue
                lic = ((repo.get("license") or {}).get("spdx_id")) or ""
                pushed = (repo.get("pushed_at") or repo.get("updated_at") or today_str())[:10]
                if pushed > today_str():
                    pushed = today_str()
                desc_zh = translate_en_to_zh(desc) if desc else "仓库未提供项目简介。"
                full_zh = (
                    f"{desc_zh}\n\n仓库名称　{full_name}\n主要语言　{lang}\n"
                    f"许可协议　{lic or '未标明'}\n更新日期　{pushed}"
                ) if desc_zh else _BODY_PENDING
                title_zh = f"开源项目 · {full_name}"
                if desc_zh and desc and len(desc_zh) <= 42:
                    title_zh = f"{full_name} · {desc_zh}"
                card_s = _short_summary(_reader_sentences(desc_zh), desc_zh or _BODY_PENDING)
                items.append({
                    "id": stable_id(f"gh:{full_name}"),
                    "date": pushed,
                    "fetched_date": today_str(),
                    "col": gq.get("col", "tool"),
                    "title": f"{full_name}: {desc or 'Open-source repository'}",
                    "sum": card_s,
                    "full_text": desc or full_zh,
                    "nature": "事实",
                    "verify": "ok",
                    "src": f"GitHub · {lang}",
                    "url": html_url,
                    "pdf_url": "",
                    "code_url": html_url,
                    "rel": f"开源工具 · {name}",
                    "tags": list(dict.fromkeys([*(gq.get("tags") or []), lang, *topics[:2]])),
                    "star": False,
                    "read": False,
                    "notes": "",
                    "source_type": "github",
                    "repo": {
                        "full_name": full_name,
                        "stars": stars,
                        "forks": forks,
                        "language": lang,
                        "license": lic,
                        "topics": topics,
                        "pushed_at": pushed,
                    },
                    "ai": {
                        "title_zh": title_zh,
                        "card_summary": card_s,
                        "tldr": card_s,
                        "abstract_zh": full_zh,
                        "model": "GitHub 开源追踪",
                        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                    },
                    "created": now_ms,
                    "updated": now_ms,
                })
                cnt += 1
            logs.append({"source": f"GitHub 开源: {name}", "status": "ok", "count": cnt})
        except Exception as e:
            logs.append({"source": f"GitHub 开源: {name}", "status": "error", "error": str(e)[:120]})
    return items, logs


def fetch_clinical_trials(cfg: dict) -> tuple[list[dict], list[dict]]:
    """通过 ClinicalTrials.gov API v2 实时追踪微流控 / 器官芯片 / LNP 递送相关临床试验。"""
    ct = (cfg.get("sources") or {}).get("clinical_trials") or {}
    if not ct.get("enabled"):
        return [], []
    items: list[dict] = []
    try:
        q = urllib.parse.quote(ct.get("query", 'microfluidic OR "organ-on-a-chip" OR "lipid nanoparticle"'))
        n = int(ct.get("max_results", 8))
        url = f"https://clinicaltrials.gov/api/v2/studies?query.term={q}&sort=LastUpdatePostDate:desc&pageSize={n}"
        data = http_get_json(url, timeout=16)
        now_ms = int(dt.datetime.now().timestamp() * 1000)
        status_zh = {
            "RECRUITING": "招募中",
            "NOT_YET_RECRUITING": "尚未招募",
            "ACTIVE_NOT_RECRUITING": "进行中（停止招募）",
            "COMPLETED": "已完成",
            "ENROLLING_BY_INVITATION": "定向邀请",
            "TERMINATED": "已终止",
            "SUSPENDED": "暂停",
            "WITHDRAWN": "已撤回",
            "AVAILABLE": "可申请",
            "NO_LONGER_AVAILABLE": "已停止提供",
            "TEMPORARILY_NOT_AVAILABLE": "暂不提供",
            "APPROVED_FOR_MARKETING": "已获批上市",
            "WITHHELD": "暂不公开",
            "UNKNOWN": "状态未知",
        }
        phase_zh = {"NA": "不适用", "EARLY_PHASE1": "早期Ⅰ期", "PHASE1": "Ⅰ期",
                    "PHASE2": "Ⅱ期", "PHASE3": "Ⅲ期", "PHASE4": "Ⅳ期"}
        for st in data.get("studies", []):
            ps = st.get("protocolSection") or {}
            idm = ps.get("identificationModule") or {}
            stm = ps.get("statusModule") or {}
            dsm = ps.get("designModule") or {}
            spm = ps.get("sponsorCollaboratorsModule") or {}
            cdm = ps.get("conditionsModule") or {}
            des = ps.get("descriptionModule") or {}
            nct = (idm.get("nctId") or "").strip()
            title = clean_text(idm.get("briefTitle") or idm.get("officialTitle") or "")
            if not nct or not title:
                continue
            raw_date = ((stm.get("lastUpdatePostDateStruct") or {}).get("date") or today_str())[:10]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", raw_date) or raw_date > today_str():
                raw_date = today_str()
            st_raw = stm.get("overallStatus") or ""
            st_cn = status_zh.get(st_raw, "请核对登记状态")
            phases = ", ".join(dsm.get("phases") or []) or "未分期"
            phase_label = "、".join(phase_zh.get(p, "请核对分期") for p in dsm.get("phases") or []) or "未分期"
            sponsor = clean_text((spm.get("leadSponsor") or {}).get("name") or "研究机构")
            conds = ", ".join((cdm.get("conditions") or [])[:3])
            brief_en = clean_text(des.get("briefSummary") or "")
            title_zh = translate_en_to_zh(title) or _TITLE_PENDING
            brief_zh = translate_en_to_zh(brief_en) if brief_en else "登记页未提供研究简介。"
            full_zh = (
                f"【登记信息】{nct} · {st_cn} · {phase_label}\n\n"
                f"【研究简介】{brief_zh}"
            ) if brief_zh else _BODY_PENDING
            card_s = _short_summary(_reader_sentences(brief_zh), title_zh)
            items.append({
                "id": stable_id(f"ct:{nct}"),
                "date": raw_date,
                "fetched_date": today_str(),
                "col": ct.get("col", "clinical"),
                "title": f"[{nct}] {title}",
                "sum": card_s,
                "full_text": brief_en or full_zh,
                "nature": "事实",
                "verify": "ok",
                "src": f"ClinicalTrials · {phases}",
                "url": f"https://clinicaltrials.gov/study/{nct}",
                "pdf_url": "",
                "code_url": "",
                "rel": f"临床试验 · {st_cn}",
                "tags": list(dict.fromkeys([*(ct.get("tags") or []), st_cn, phase_label])),
                "star": False,
                "read": False,
                "notes": "",
                "source_type": "clinical",
                "trial": {
                    "nct_id": nct,
                    "status": st_cn,
                    "phase": phases,
                    "sponsor": sponsor,
                    "conditions": conds,
                },
                "ai": {
                    "title_zh": title_zh,
                    "card_summary": card_s,
                    "tldr": card_s,
                    "abstract_zh": full_zh,
                    "model": "ClinicalTrials.gov 实时追踪",
                    "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                },
                "created": now_ms,
                "updated": now_ms,
            })
        return items, [{"source": "ClinicalTrials.gov 临床试验", "status": "ok", "count": len(items)}]
    except Exception as e:
        return [], [{"source": "ClinicalTrials.gov 临床试验", "status": "error", "error": str(e)[:120]}]


def fetch_pubmed(cfg: dict) -> tuple[list[dict], list[dict]]:
    pm = cfg.get("sources", {}).get("pubmed") or {}
    if not pm.get("enabled"):
        return [], []
    items: list[dict] = []
    try:
        term = urllib.parse.quote(pm.get("query", "microfluidics machine learning"))
        max_r = int(pm.get("max_results", 8))
        s_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term={term}&sort=pub+date&retmode=json&retmax={max_r}"
        s_data = http_get_json(s_url, timeout=15)
        ids = (s_data.get("esearchresult") or {}).get("idlist") or []
        if not ids:
            return [], [{"source": "PubMed", "status": "ok", "count": 0}]
        f_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id={','.join(ids)}&retmode=xml"
        root = ET.fromstring(http_get(f_url, timeout=18))
        now_ms = int(dt.datetime.now().timestamp() * 1000)
        for art in root.findall(".//PubmedArticle"):
            pmid = art.findtext(".//MedlineCitation/PMID", default="").strip()
            title = clean_text("".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else "")
            if not title or re.match(r"^(outside|inside)\s+(front|back)\s+cover$|^editorial board$|^contents$|^table of contents$", title.strip(), re.I):
                continue
            abs_parts = []
            for ab in art.findall(".//Abstract/AbstractText"):
                lbl = ab.attrib.get("Label")
                txt = clean_text("".join(ab.itertext()))
                if txt:
                    abs_parts.append(f"{lbl}: {txt}" if lbl else txt)
            abstract = "\n\n".join(abs_parts)
            journal = clean_text(art.findtext(".//Journal/Title", default=""))
            year = art.findtext(".//Journal/JournalIssue/PubDate/Year", default="") or today_str()[:4]
            month_raw = art.findtext(".//Journal/JournalIssue/PubDate/Month", default="01")
            day_raw = art.findtext(".//Journal/JournalIssue/PubDate/Day", default="01")
            m_map = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
            m_num = int(month_raw) if month_raw.isdigit() else m_map.get(month_raw[:3].lower(), 1)
            d_num = int(day_raw) if day_raw.isdigit() else 1
            pub_date = f"{int(year):04d}-{m_num:02d}-{d_num:02d}" if year.isdigit() else today_str()
            if pub_date > today_str():
                pub_date = today_str()

            doi = ""
            for aid in art.findall(".//PubmedData/ArticleIdList/ArticleId"):
                if aid.attrib.get("IdType") == "doi" and aid.text:
                    doi = aid.text.strip()
                    break
            authors = ", ".join(
                f"{a.findtext('ForeName', '')} {a.findtext('LastName', '')}".strip()
                for a in art.findall(".//AuthorList/Author")[:8]
                if a.findtext("LastName")
            )
            url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else (f"https://doi.org/{doi}" if doi else "")
            sum_short = (abstract[:280] + "…") if len(abstract) > 280 else abstract
            items.append({
                "id": stable_id(doi or f"pmid:{pmid}" or title),
                "date": pub_date,
                "fetched_date": today_str(),
                "col": pm.get("col", "paper"),
                "title": title,
                "sum": sum_short or f"PubMed 收录论文，发表于 {journal}。",
                "full_text": abstract,
                "nature": "事实",
                "verify": "ok",
                "src": journal or "PubMed",
                "url": url,
                "pdf_url": f"https://doi.org/{doi}" if doi else "",
                "code_url": "",
                "rel": "PubMed 生医微流控检索",
                "tags": list(pm.get("tags", ["PubMed"])),
                "star": False,
                "read": False,
                "done": False,
                "notes": "",
                "paper": {"authors": authors, "journal": journal, "year": year, "doi": doi, "pmid": pmid},
                "ai": {},
                "source_type": "pubmed",
                "created": now_ms,
                "updated": now_ms,
            })
        return items, [{"source": "PubMed", "status": "ok", "count": len(items)}]
    except Exception as e:
        return [], [{"source": "PubMed", "status": "error", "error": str(e)[:120]}]


def fetch_huggingface_papers(cfg: dict) -> tuple[list[dict], list[dict]]:
    hf = cfg.get("sources", {}).get("huggingface_papers") or {}
    if not hf.get("enabled"):
        return [], []
    items: list[dict] = []
    try:
        data = http_get_json("https://huggingface.co/api/daily_papers", timeout=15)
        max_r = int(hf.get("max_results", 8))
        now_ms = int(dt.datetime.now().timestamp() * 1000)
        for row in (data or [])[:max_r]:
            p = row.get("paper") or {}
            pid = p.get("id") or ""
            title = clean_text(row.get("title") or p.get("title") or "")
            if not title or re.match(r"^(outside|inside)\s+(front|back)\s+cover$|^editorial board$|^contents$|^table of contents$", title.strip(), re.I):
                continue
            abstract = clean_text(p.get("summary") or row.get("summary") or "")
            hf_ai_sum = clean_text(p.get("ai_summary") or "")
            authors = ", ".join(a.get("name", "") for a in (p.get("authors") or [])[:8] if a.get("name"))
            pub_date = parse_any_date(row.get("publishedAt") or p.get("publishedAt"))
            upvotes = int(p.get("upvotes") or 0)
            code_url = p.get("githubRepo") or ""
            url = f"https://huggingface.co/papers/{pid}" if pid else ""
            pdf_url = f"https://arxiv.org/pdf/{pid}.pdf" if pid else ""
            ai_obj = {"tldr": hf_ai_sum, "model": "HuggingFace Daily"} if hf_ai_sum else {}
            sum_short = hf_ai_sum or ((abstract[:260] + "…") if len(abstract) > 260 else abstract)
            items.append({
                "id": stable_id(f"hf:{pid}" if pid else title),
                "date": pub_date,
                "fetched_date": today_str(),
                "col": hf.get("col", "ai"),
                "title": title,
                "sum": sum_short,
                "full_text": abstract,
                "nature": "事实",
                "verify": "ok",
                "src": f"HuggingFace Daily Papers（▲{upvotes}）" if upvotes else "HuggingFace Daily Papers",
                "url": url,
                "pdf_url": pdf_url,
                "code_url": code_url,
                "rel": "AI 圈每日精选论文",
                "tags": list(dict.fromkeys(list(hf.get("tags", [])) + (p.get("ai_keywords") or [])[:3])),
                "star": False,
                "read": False,
                "done": False,
                "notes": "",
                "paper": {"authors": authors, "journal": "arXiv / HF Daily", "year": pub_date[:4], "doi": "", "arxiv_id": pid, "upvotes": upvotes},
                "ai": ai_obj,
                "source_type": "huggingface",
                "created": now_ms,
                "updated": now_ms,
            })
        return items, [{"source": "HuggingFace Daily Papers", "status": "ok", "count": len(items)}]
    except Exception as e:
        return [], [{"source": "HuggingFace Daily Papers", "status": "error", "error": str(e)[:120]}]


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _rss_signal(lead, signals):
    # MOF 词根不能从英文单词、主机名或链接路径中间开始匹配。
    for signal in signals:
        if signal in ("mof", "mofs", "mof-", "mof材料", "mof 材料"):
            pattern = r"(?<![a-z0-9_./-])" + re.escape(signal)
            if signal in ("mof", "mofs"):
                pattern += r"(?![a-z0-9_]|\.[a-z])"
            if re.search(pattern, lead, re.I):
                return True
        elif signal in lead:
            return True
    return False


def fetch_single_rss(feed: dict, limits=None) -> tuple[list[dict], dict]:
    name = feed.get("name", "RSS")
    url = feed.get("url", "")
    col = feed.get("col", "industry")
    keywords = [k.lower() for k in (feed.get("keywords") or []) if k]
    tags = list(feed.get("tags") or [])
    signal_any = [k.lower() for k in (feed.get("signal_any") or []) if k]
    max_items = int(feed.get("max_items", 6))
    do_fulltext = bool(feed.get("fetch_fulltext", False))
    items: list[dict] = []
    try:
        raw = (limits or SourceLimits()).call(http_get, url, timeout=20).lstrip(b"\xef\xbb\xbf \t\r\n")
        root = ET.fromstring(raw)
        entries = []
        for elem in root.iter():
            t = _strip_ns(elem.tag)
            if t in ("item", "entry"):
                entries.append(elem)

        now_ms = int(dt.datetime.now().timestamp() * 1000)
        pending_ft: list[dict] = []
        for entry in entries:
            if len(items) >= max_items:
                break
            title = ""
            link = ""
            desc = ""
            content_encoded = ""
            pub = ""
            author = ""
            news_source = ""
            for ch in entry:
                ct = _strip_ns(ch.tag)
                txt = (ch.text or "").strip()
                if ct == "title" and not title:
                    title = clean_text(txt)
                elif ct == "link":
                    href = ch.attrib.get("href")
                    if href and (not link or ch.attrib.get("rel") in (None, "alternate")):
                        link = href.strip()
                    elif txt and not link:
                        link = txt
                elif ct in ("description", "summary") and not desc:
                    desc = txt
                elif ct in ("encoded", "content") and not content_encoded:
                    content_encoded = txt
                elif ct in ("pubdate", "published", "updated", "date") and not pub:
                    pub = txt
                elif ct in ("creator", "author") and not author:
                    author = clean_text("".join(ch.itertext()))
                elif ct == "source" and txt and not news_source:
                    news_source = clean_text(txt)

            if not title or re.match(r"^(outside|inside)\s+(front|back)\s+cover$|^editorial board$|^contents$|^table of contents$", title.strip(), re.I):
                continue

            # Bing News RSS 解包真实发布源 URL（&url=...）
            if "bing.com/news/apiclick" in (link or ""):
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
                real_u = (qs.get("url") or [""])[0]
                if real_u.startswith(("http://", "https://")):
                    link = real_u

            body_html = content_encoded if len(content_encoded) > len(desc) else desc
            body_text = html_to_paragraphs(body_html, max_chars=9000)
            body_text = re.sub(r"^arXiv:\S+\s+Announce Type:\s+\S+\s+Abstract:\s*", "", body_text, flags=re.I).strip()
            hay = f"{title} {body_text}".lower()
            if keywords and not any(k in hay for k in keywords):
                continue

            # 专项源要求主题和事件同时出现，避免误收其他行业的招采或融资。
            if signal_any:
                lead = f"{title} {body_text[:180]}".lower()
                if not _rss_signal(lead, signal_any) or (keywords and not any(k in lead for k in keywords)):
                    continue
                if "采购招标" in tags and alerts.is_bid_noise(title, body_text[:180]):
                    continue

            # 识别 arXiv 链接自动补 PDF
            pdf_url = ""
            m_ax = re.search(r"arxiv\.org/abs/([0-9]+\.[0-9]+)", link or "")
            if m_ax:
                pdf_url = f"https://arxiv.org/pdf/{m_ax.group(1)}.pdf"
            m_doi = re.search(r"(10\.\d{4,9}/[^\s\"<>]+)", body_html + " " + link)
            doi = m_doi.group(1).rstrip(".,;)") if m_doi else ""

            real_src = news_source or name
            if "news.google.com" in url:
                m_src = re.search(r"\s+[-–—]\s+([^-–—]{2,28})$", title)
                if m_src:
                    real_src = m_src.group(1).strip()
                    title = title[: m_src.start()].strip()

            sum_short = (body_text[:240] + "…") if len(body_text) > 240 else body_text
            pub_date = parse_any_date(pub)
            paper_obj = {}
            if col == "paper":
                paper_obj = {"authors": author, "journal": real_src, "year": pub_date[:4], "doi": doi}
            it = {
                "id": stable_id(doi or link or title),
                "date": pub_date,
                "fetched_date": today_str(),
                "col": col,
                "title": title,
                "sum": sum_short or f"来自 {real_src} 的最新内容。",
                "full_text": body_text,
                "nature": "事实",
                "verify": "ok",
                "src": real_src,
                "url": link,
                "pdf_url": pdf_url,
                "code_url": "",
                "rel": feed.get("category", "RSS 订阅"),
                "tags": tags,
                "star": False,
                "read": False,
                "done": False,
                "notes": "",
                "paper": paper_obj,
                "ai": {},
                "source_type": "rss",
                "created": now_ms,
                "updated": now_ms,
            }
            items.append(it)
            if do_fulltext and link and len(body_text) < 600:
                pending_ft.append(it)

        # 并发抓取非论文类资讯的完整网页原文，点开即读无需手动点击
        if pending_ft:
            def _grab(item: dict) -> None:
                ft = fetch_article_fulltext(item["url"], timeout=9)
                if len(ft) > len(item.get("full_text", "")) + 60:
                    item["full_text"] = ft
                    item["sum"] = (ft[:240] + "…") if len(ft) > 240 else ft

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as fex:
                list(fex.map(_grab, pending_ft))

        return items, {"source": f"RSS: {name}", "status": "ok", "count": len(items)}
    except Exception as e:
        return [], {"source": f"RSS: {name}", "count": 0, **_source_error(e)}


def fetch_all_rss(cfg: dict, limits=None) -> tuple[list[dict], list[dict]]:
    limits = limits or SourceLimits()
    feeds = cfg.get("sources", {}).get("rss_feeds") or []
    items: list[dict] = []
    logs: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(fetch_single_rss, f, limits) for f in feeds]
        for f in concurrent.futures.as_completed(futs):
            its, lg = f.result()
            items.extend(its)
            logs.append(lg)
    return items, logs


# ==================== 大模型 AI 五维精读 & 多篇对比 ====================

def llm_is_ready(cfg: dict) -> bool:
    llm = cfg.get("llm") or {}
    base = (llm.get("base_url") or "").strip()
    model = (llm.get("model") or "").strip()
    key = (llm.get("api_key") or "").strip()
    is_local = "127.0.0.1" in base or "localhost" in base
    return bool(llm.get("enabled") and base and model and (key or is_local))


def call_llm(messages: list[dict], cfg: dict, json_mode: bool = False) -> str:
    llm = cfg.get("llm") or {}
    base = (llm.get("base_url") or "").rstrip("/")
    if not base.endswith("/chat/completions"):
        endpoint = base + "/chat/completions"
    else:
        endpoint = base
    api_key = (llm.get("api_key") or "").strip() or "ollama"
    model = llm.get("model") or "deepseek-chat"
    timeout = int(llm.get("timeout", 60))

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        res = http_post_json(endpoint, payload, timeout=timeout, headers=headers)
    except RuntimeError as e:
        # 某些兼容端不支持 response_format，自动降级重试一次
        if json_mode and "response_format" in str(e).lower():
            payload.pop("response_format", None)
            res = http_post_json(endpoint, payload, timeout=timeout, headers=headers)
        else:
            raise
    choices = res.get("choices") or []
    if not choices:
        raise RuntimeError("大模型返回为空")
    return (choices[0].get("message") or {}).get("content") or ""


def _extract_json_block(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    else:
        s, e = text.find("{"), text.rfind("}")
        if s >= 0 and e > s:
            text = text[s : e + 1]
    return json.loads(text)


def summarize_item_with_llm(item: dict, cfg: dict) -> dict:
    if not llm_is_ready(cfg):
        raise RuntimeError("尚未配置大模型 API（请点击右上角“系统设置”填写 DeepSeek / 通义千问 / Gemini / Ollama 信息）")

    content = item.get("full_text") or item.get("sum") or ""
    if not content and item.get("url"):
        content = fetch_article_fulltext(item["url"])
    p = item.get("paper") or {}
    prompt = f"""请作为“AI + 微流控 / 化工与材料科学”领域的研究助理，阅读以下论文或行业资讯，并输出严格 JSON（全部使用简洁专业的中文，不要臆造原文没有的数据；若原文未提及某项，请明确写“原文摘要未披露”）。

标题：{item.get('title', '')}
来源：{item.get('src', '')} | 日期：{item.get('date', '')}
作者：{p.get('authors', '')} | 期刊：{p.get('journal', '')}
原文摘要/正文：
{content[:6000]}

请返回以下 JSON 字段：
{{
  "title_zh": "准确的中文译题（若原标题已是中文则保持原意精炼）",
  "card_summary": "80-110字的概览总结，用 Markdown 的 **重点词** 将最关键的企业/产品、核心方法、定量指标或核心结论标粗（标粗 3-5 处）",
  "tldr": "一句话总结核心贡献或事件要点（不超过60字）",
  "problem": "研究背景与核心痛点",
  "method": "技术路线、模型算法或实验方案亮点",
  "result": "主要结论、定量指标或最新进展",
  "insight": "对 AI+微流控、微颗粒制备、自驱动实验或智能调控研究的借鉴意义",
  "abstract_zh": "对原文摘要/核心内容的流畅中文精译（150-300字）"
}}"""
    raw = call_llm(
        [
            {"role": "system", "content": "你是严谨的科研文献与前沿情报分析助手，只输出合法 JSON。"},
            {"role": "user", "content": prompt},
        ],
        cfg,
        json_mode=True,
    )
    parsed = _extract_json_block(raw)
    tldr_s = str(parsed.get("tldr") or "").strip()
    card_s = str(parsed.get("card_summary") or "").strip() or highlight_key_points(tldr_s)
    return {
        "title_zh": str(parsed.get("title_zh") or "").strip(),
        "card_summary": card_s,
        "tldr": tldr_s,
        "problem": str(parsed.get("problem") or "").strip(),
        "method": str(parsed.get("method") or "").strip(),
        "result": str(parsed.get("result") or "").strip(),
        "insight": str(parsed.get("insight") or "").strip(),
        "abstract_zh": str(parsed.get("abstract_zh") or "").strip(),
        "model": cfg.get("llm", {}).get("model", ""),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }


def _heuristic_extract_methods(text: str) -> str:
    t = text.lower()
    found = []
    kws = [
        ("CFD / 多相流仿真", ["cfd", "computational fluid", "multiphase", "finite element", "comsol", "fluent"]),
        ("深度学习 / CNN / 神经网络", ["deep learning", "neural network", "cnn", "convolutional", "transformer", "mlp", "pinn"]),
        ("机器学习 / 代理模型", ["machine learning", "surrogate", "random forest", "xgboost", "svm", "gaussian process", "regression"]),
        ("贝叶斯优化 / 主动学习", ["bayesian", "active learning", "closed-loop", "self-driving", "reinforcement learning"]),
        ("大语言模型 / Agent", ["large language model", "llm", "agent", "gpt", "chat-"]),
        ("计算机视觉 / 在线监测", ["computer vision", "image recognition", "yolo", "segmentation", "high-speed camera", "real-time monitoring"]),
        ("逆向设计", ["inverse design", "reverse design", "design automation"]),
        ("液滴 / 微粒 / LNP 体系", ["droplet", "microparticle", "microsphere", "lnp", "lipid nanoparticle", "emulsion", "non-spherical"]),
    ]
    for label, patterns in kws:
        if any(p in t for p in patterns):
            found.append(label)
    return "、".join(found) if found else "见原文摘要"


def compare_items_heuristic(items: list[dict]) -> dict:
    rows = []
    for it in items:
        p = it.get("paper") or {}
        ai = it.get("ai") or {}
        txt = f"{it.get('title', '')} {it.get('full_text') or it.get('sum') or ''}"
        rows.append({
            "id": it.get("id", ""),
            "title": ai.get("title_zh") or it.get("title", ""),
            "orig_title": it.get("title", ""),
            "meta": " · ".join(x for x in [p.get("journal") or it.get("src"), p.get("year") or it.get("date", "")[:4]] if x),
            "authors": p.get("authors") or "—",
            "problem": ai.get("problem") or "（待配置大模型后自动提炼，或查看右侧原文）",
            "method": ai.get("method") or _heuristic_extract_methods(txt),
            "result": ai.get("result") or ai.get("tldr") or (it.get("sum") or "")[:180],
            "insight": ai.get("insight") or it.get("rel") or "—",
            "cited": p.get("cited_by", "—"),
            "doi": p.get("doi") or "",
            "url": it.get("url") or "",
        })
    md_lines = [
        f"# 多篇文献横向对比表（共 {len(rows)} 篇 · {today_str()}）\n",
        "| 文献标题 | 期刊 / 年份 | 方法与关键词 | 核心结论 / 摘要 | 引用 / 关联 |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        md_lines.append(
            f"| {r['title'].replace('|', '/')} | {r['meta']} | {r['method']} | {r['result'].replace('|', '/').replace(chr(10), ' ')} | {r['insight']} |"
        )
    return {
        "mode": "heuristic",
        "rows": rows,
        "synthesis": "当前为基于元数据与关键词规则的本地结构化对比。在右上角“系统设置”填入大模型 API Key 后，点击“重新 AI 深度对比”即可由大模型自动提炼每篇的定量指标、方法优缺点与横向综合结论。",
        "markdown": "\n".join(md_lines),
    }


def compare_items(items: list[dict], cfg: dict, use_llm: bool = True) -> dict:
    if len(items) < 2:
        raise RuntimeError("请至少勾选 2 篇条目再进行横向对比")
    if not use_llm or not llm_is_ready(cfg):
        return compare_items_heuristic(items)

    snippets = []
    for idx, it in enumerate(items[:8], 1):
        p = it.get("paper") or {}
        body = (it.get("full_text") or it.get("sum") or "")[:1800]
        snippets.append(
            f"[{idx}] ID={it.get('id')}\n标题：{it.get('title')}\n期刊/来源：{p.get('journal') or it.get('src')} ({p.get('year') or it.get('date')})\n作者：{p.get('authors', '')}\n内容：{body}"
        )
    prompt = f"""请对以下 {len(snippets)} 篇论文/技术资讯进行专业横向对比（严格基于提供文本，不臆造指标，输出 JSON）：

{chr(10).join(snippets)}

返回 JSON 结构：
{{
  "rows": [
    {{
      "id": "对应条目的 ID",
      "title": "简明中文标题",
      "meta": "期刊 · 年份",
      "problem": "解决的核心问题",
      "method": "采用的方法 / 算法 / 硬件体系",
      "result": "关键定量指标或主要结论",
      "insight": "核心优势、局限性与可借鉴之处"
    }}
  ],
  "synthesis": "综合横向分析（150-250字）：对比这几篇的技术路线差异、共性趋势与最值得借鉴的切入点"
}}"""
    raw = call_llm(
        [
            {"role": "system", "content": "你是科研文献综述专家，擅长做结构化横向对比，只输出合法 JSON。"},
            {"role": "user", "content": prompt},
        ],
        cfg,
        json_mode=True,
    )
    parsed = _extract_json_block(raw)
    rows = parsed.get("rows") or []
    synthesis = str(parsed.get("synthesis") or "").strip()
    md_lines = [
        f"# 多篇文献 AI 横向对比（共 {len(rows)} 篇 · {today_str()}）\n",
        "| 文献 | 期刊 / 年份 | 核心问题 | 方法与算法 | 关键指标 / 结论 | 优势局限与启发 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        md_lines.append(
            f"| {str(r.get('title', '')).replace('|', '/')} | {r.get('meta', '')} | {str(r.get('problem', '')).replace('|', '/')} | {str(r.get('method', '')).replace('|', '/')} | {str(r.get('result', '')).replace('|', '/')} | {str(r.get('insight', '')).replace('|', '/')} |"
        )
    if synthesis:
        md_lines.append(f"\n## 综合横向研判\n\n{synthesis}\n")
    return {
        "mode": "llm",
        "model": cfg.get("llm", {}).get("model", ""),
        "rows": rows,
        "synthesis": synthesis,
        "markdown": "\n".join(md_lines),
    }


# ==================== AI 情报副驾（本地语义 RAG + 大模型双引擎问答与划词解释） ====================

_DOMAIN_GLOSSARY: dict[str, str] = {
    "in-situ dls": "**原位动态光散射（In-situ DLS）**是指在连续流微流控/微反应通道运行期间，无需中断流动或离线取样，通过光纤流通检测头实时测量布朗运动散射光强波动，从而在线追踪纳米颗粒/LNP 的实时粒径演变与分散度（PDI），是构建“工艺参数 → 粒径闭环控制”的关键在线表征手段。",
    "dls": "**动态光散射（DLS）**通过检测颗粒布朗运动引起的散射光强自相关函数，计算颗粒的流体动力学粒径及多分散指数（PDI），常用于微球、乳液与 LNP 纳米颗粒表征。",
    "pinn": "**物理信息神经网络（PINN）**将偏微分方程（如 Navier–Stokes、欧拉方程）的物理残差与边界条件直接嵌入神经网络损失函数中，相比纯数据驱动模型大幅减少 CFD 仿真样本需求，特别适合微流控流场/液滴界面代理建模。",
    "cfd": "**计算流体力学（CFD）**通过数值求解流体力学控制方程模拟微通道内速度场、压力场与多相流液滴生成过程，常与代理模型/机器学习结合以突破耗时瓶颈。",
    "lnp": "**脂质纳米颗粒（LNP）**是 mRNA/核酸药物的核心递送载体，通常通过微流控快速混合（如 T 型结、交错人字形/SHM 微混合器）将脂质乙醇相与核酸水相在毫秒级内混合自组装而成，对流速比（FRR）和总流速（TFR）高度敏感。",
    "器官芯片": "**器官芯片（Organ-on-a-Chip）**是一种融合微流控通道、仿生多孔膜与人源细胞的微生理系统，可在体外重建流体剪切力、机械拉伸及多器官界面微环境，用于临床前毒理评价、药效筛选与替代动物实验（FDA NAMs 路径）。",
    "玻璃基": "**玻璃基微流控/器官芯片**相比传统 PDMS 软光刻芯片，具备无小分子药物吸附、耐强有机溶剂、高耐压、光学透光率高及易于集成微电极/传感器的优势，是迈向规模化工业制造与 AI 原位成像采集的关键基材路线。",
    "数字微流控": "**数字微流控（DMF）**通常基于介电润湿（EWOD）原理，在平面电极阵列上以编程电信号精准操控离散微液滴的移动、合并、分裂与混合，无需复杂机械泵阀，非常适合单细胞操控与自动化生化检测。",
    "液滴微流控": "**液滴微流控**利用不相溶两相（如油包水 W/O、水包油 O/W）在微通道聚焦处受剪切力破碎，高频生成粒径高度均一（CV 常低于 2%–3%）的皮升至纳升级液滴，广泛用于均一微球制备、单细胞包裹与数字 PCR。",
    "微球": "**微流控均一功能微球**利用微通道可控剪切与固化工艺制备高度单分散微粒，应用于生物制药层析填料（如 Protein A）、药物缓释微球、体外诊断（IVD）荧光微球及医美填充材料，核心工程挑战在于高通量并行放大与防堵管。",
    "leray": "**Leray 投影（Leray Projection）**是不可压/弱可压缩流体力学中的经典算子，将任意速度场正交分解为无散度（螺线管）部分与无旋梯度部分，常用于在数值格式或 PINN 架构中严格保证质量守恒与渐近稳定性。",
    "自驱动实验室": "**自驱动实验室（Self-Driving Lab, SDL）**将“AI 算法（如贝叶斯优化/主动学习）→ 自动化流体与机器人硬件执行 → 在线表征反馈”闭环串联，实现实验配方的无人值守迭代寻优。",
    "代理模型": "**代理模型（Surrogate Model）**通过机器学习拟合昂贵的 CFD 仿真或湿实验输入-输出关系，将单次预测从小时级压缩至毫秒级，常用于微流控芯片几何与工艺参数的快速寻优与逆向设计。",
    "逆向设计": "**逆向设计（Inverse Design）**是指先给定目标产物指标（如目标粒径、粒径分布 CV、包封率或产率），由 AI 模型反向推算微通道尺寸、两相流速与配方条件，变“试错研发”为“按需求解”。",
    "fda": "**FDA 现代法案 2.0（FDA Modernization Act 2.0）**及后续 NAMs（非动物替代方法）路线图允许药企采用器官芯片、类器官与 AI 计算模型替代部分动物毒理实验，正加速器官芯片的商业化与标准化落地。",
    "openfoam": "**OpenFOAM** 是最主流的开源 C++ 计算流体力学（CFD）求解器套件，广泛用于微通道多相流、液滴破碎与多孔介质传输仿真，且易于与 Python 机器学习/PINN 框架耦合。",
    "awa-ht": "**第三代 AWA-HT 系列玻璃基器官芯片**是艾玮得生物联合沃格光电推出的玻璃基底器官芯片，主打规模化制造与原位实时成像/电生理采集，面向 AI for Biology 标准化人源生理数据产出。",
    "telos": "**Telos 高通量并行放大系统**是英国 Dolomite Microfluidics 推出的模块化微流控并行阵列装备，通过同步驱动多枚玻璃液滴芯片实现实验室工艺向公斤级微球产能的线性放大。",
}


def _extract_query_tokens(text: str) -> list[str]:
    s = to_simplified_zh(text or "")
    en = re.findall(r"[A-Za-z][A-Za-z0-9_.\-+/]{1,24}", s)
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", s)
    stop = {"什么", "哪些", "如何", "怎么", "一下", "帮我", "请问", "分析", "总结", "对比", "介绍", "近期", "最近", "目前", "这个", "这篇", "文章", "论文", "关于", "以及", "可以", "有没有", "有哪些", "核心", "主要", "重点", "相关", "一下"}
    tokens: list[str] = []
    for w in en:
        wl = w.lower()
        if len(wl) >= 2 and wl not in tokens:
            tokens.append(wl)
    # 先匹配专业词表与企业名，再做 2-4 字中文切片
    domain_hits = [
        "器官芯片", "类器官", "玻璃基", "微流控", "液滴微流控", "数字微流控", "微球", "微粒", "微胶囊",
        "脂质纳米颗粒", "纳米颗粒", "递送", "单细胞", "数字PCR", "投融资", "融资", "并购", "上市",
        "专利", "临床试验", "临床", "监管", "开源", "仿真", "流体", "神经网络", "机器学习", "深度学习",
        "大模型", "智能体", "自驱动", "自动化", "闭环", "逆向设计", "代理模型", "高通量", "放大", "光散射", "粒径",
        "澎赞", "达普", "顶旭", "毫厘", "耀速", "晶泰", "深势", "智化", "欧世盛", "艾玮得", "剂泰", "新格元",
        "褚良银", "潘大伟", "骆广生",
    ]
    for kw in domain_hits:
        if kw in s and kw not in tokens:
            tokens.append(kw)
    for ch in zh_chunks:
        cleaned = re.sub(r"^(?:请问|帮我|一下|关于|哪些|什么|近期|最近|对比|解释|介绍|总结)+", "", ch)
        cleaned = re.sub(r"(?:是什么|有哪些|怎么样|如何|吗|呢|的|了)$", "", cleaned)
        if 2 <= len(cleaned) <= 6 and cleaned not in stop and cleaned not in tokens:
            tokens.append(cleaned)
        elif len(cleaned) > 6:
            for i in range(0, min(len(cleaned) - 1, 10), 2):
                bi = cleaned[i : i + 2]
                if bi not in stop and bi not in tokens:
                    tokens.append(bi)
    return tokens[:14]


def _search_library_for_copilot(
    question: str, items: list[dict], companies: list[dict], top_k: int = 6
) -> tuple[list[dict], list[dict]]:
    q_s = to_simplified_zh(question or "")
    q_low = q_s.lower()
    tokens = _extract_query_tokens(q_s)

    # 按问题意图给对应栏目额外加权
    col_boost: dict[str, int] = {}
    if re.search(r"融资|投资|估值|IPO|上市|资本|钱", q_s, re.I):
        col_boost["funding"] = 10
        col_boost["company"] = 3
    if re.search(r"专利|知识产权|发明|授权", q_s):
        col_boost["patent"] = 10
    if re.search(r"临床|试验|NCT|招募|患者|疫苗|药企", q_s, re.I):
        col_boost["clinical"] = 10
    if re.search(r"开源|github|代码|工具|库|软件|框架|openfoam", q_s, re.I):
        col_boost["tool"] = 10
    if re.search(r"论文|文献|期刊|pinn|cfd|算法|模型|学者|褚良银|潘大伟|骆广生", q_s, re.I):
        col_boost["paper"] = 6
        col_boost["topic"] = 6

    scored_items: list[tuple[int, str, dict]] = []
    for it in items:
        ai = it.get("ai") or {}
        t_zh = (ai.get("title_zh") or it.get("title") or "").lower()
        body = (ai.get("abstract_zh") or it.get("full_text") or it.get("sum") or "").lower()
        tags = " ".join(str(t) for t in (it.get("tags") or [])).lower()
        sc = col_boost.get(it.get("col", ""), 0)
        for tk in tokens:
            tl = tk.lower()
            if tl in t_zh:
                sc += 8
            elif tl in tags:
                sc += 5
            elif tl in body:
                sc += 3
        if sc > 0:
            scored_items.append((sc, it.get("date", ""), it))
    scored_items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top_items = [x[2] for x in scored_items[:top_k]]

    scored_cos: list[tuple[int, dict]] = []
    for c in companies:
        sc = 0
        blob = " ".join([
            c.get("name", ""), c.get("en_name", ""), c.get("category", ""),
            c.get("tagline", ""), c.get("strengths", ""),
            " ".join(c.get("keywords") or []),
            " ".join((p.get("name", "") + " " + p.get("spec", "")) for p in (c.get("products") or [])),
        ]).lower()
        if c.get("name", "").lower() in q_low or (c.get("en_name") and c["en_name"].lower() in q_low):
            sc += 25
        for tk in tokens:
            if tk.lower() in blob:
                sc += 5
        if sc > 0:
            scored_cos.append((sc, c))
    scored_cos.sort(key=lambda x: x[0], reverse=True)
    top_cos = [x[1] for x in scored_cos[:4]]
    return top_items, top_cos


def answer_ai_copilot(
    question: str,
    scope: str,
    items: list[dict],
    companies: list[dict],
    cfg: dict,
    item_id: str = "",
    selected_text: str = "",
    history: list[dict] | None = None,
) -> dict:
    """AI 情报副驾：无 API Key 时自动运行本地语义检索引擎 + 术语库；配置 Key 后自动升级大模型深度推理。"""
    q = to_simplified_zh((question or "").strip())
    sel = to_simplified_zh((selected_text or "").strip())
    if not q and sel:
        q = f"请结合上下文通俗解释「{sel}」的含义与工程价值。"
    if not q:
        raise RuntimeError("请输入你想咨询的问题")

    cur_item = next((x for x in items if x.get("id") == item_id), None) if item_id else None
    use_article = (scope == "article" and cur_item is not None) or bool(sel)

    # 检索全库关联资料作为支撑引用
    search_seed = f"{sel} {q}".strip()
    rel_items, rel_cos = _search_library_for_copilot(search_seed, items, companies, top_k=6)
    if cur_item:
        rel_items = [x for x in rel_items if x.get("id") != cur_item.get("id")][:4]

    def _pack_cite(it: dict) -> dict:
        ai = it.get("ai") or {}
        return {
            "id": it.get("id", ""),
            "col": it.get("col", ""),
            "date": it.get("date", ""),
            "src": it.get("src", ""),
            "title": to_simplified_zh(ai.get("title_zh") or it.get("title", "")),
        }

    def _pack_co(c: dict) -> dict:
        return {
            "id": c.get("id", ""),
            "name": c.get("name", ""),
            "region": c.get("region", ""),
            "tagline": c.get("tagline", ""),
            "top_product": (c.get("products") or [{}])[0].get("name", ""),
        }

    citations = [_pack_cite(x) for x in ([cur_item] if use_article and cur_item else []) + rel_items[:5]]
    co_cards = [_pack_co(c) for c in rel_cos[:3]]

    # 1) 若已配置大模型 Key，调用大模型进行带引用深度推理
    if llm_is_ready(cfg):
        ctx_blocks = []
        if use_article and cur_item:
            ai = cur_item.get("ai") or {}
            ctx_blocks.append(
                f"【当前正在阅读的文章】\n标题：{ai.get('title_zh') or cur_item.get('title')}\n来源：{cur_item.get('src')}（{cur_item.get('date')}）\n正文：\n{(ai.get('abstract_zh') or cur_item.get('full_text') or cur_item.get('sum') or '')[:4200]}"
            )
            if sel:
                ctx_blocks.append(f"【用户划词选中的原文片段】\n{sel}")
        if rel_items:
            ctx_blocks.append(
                "【情报库相关参考条目】\n"
                + "\n".join(
                    f"[{i}] ({it.get('date')}, {it.get('src')}) {(it.get('ai') or {}).get('title_zh') or it.get('title')}\n摘要：{(it.get('ai') or {}).get('tldr') or it.get('sum', '')}"
                    for i, it in enumerate(rel_items[:5], 1)
                )
            )
        if rel_cos:
            ctx_blocks.append(
                "【相关微流控企业档案】\n"
                + "\n".join(
                    f"- {c['name']}（{c.get('region','')}）：{c.get('tagline','')}；核心产品：{'、'.join(p.get('name','') for p in (c.get('products') or [])[:3])}；优势：{c.get('strengths','')}"
                    for c in rel_cos[:3]
                )
            )
        msgs = [
            {
                "role": "system",
                "content": "你是专业的“AI + 微流控与科研情报”研究副驾。请严格基于提供的文章与情报库资料用清晰简洁的简体中文回答，关键结论和硬指标用 **加粗** 标出；绝不臆造未出现的数据；如有引用请在句末标出对应来源名称或日期。",
            }
        ]
        for h in (history or [])[-4:]:
            if h.get("role") in ("user", "assistant") and h.get("content"):
                msgs.append({"role": h["role"], "content": str(h["content"])[:800]})
        msgs.append({"role": "user", "content": f"参考资料：\n{chr(10).join(ctx_blocks)}\n\n用户问题：{q}"})
        try:
            ans = to_simplified_zh(call_llm(msgs, cfg, json_mode=False).strip())
            return {
                "answer": ans,
                "citations": citations[:5],
                "companies": co_cards,
                "mode": "llm",
                "model": cfg.get("llm", {}).get("model", "LLM"),
            }
        except Exception:
            pass  # 大模型暂时不可用时优雅回退到本地智能引擎

    # 2) 零 API Key 本地智能引擎（术语词典 + 当前文章结构提取 + 全库 RAG 汇总）
    parts: list[str] = []
    check_str = f"{sel} {q}".lower()

    # 2A. 划词解释 / 术语解析模式
    if sel:
        matched_gloss = [v for k, v in _DOMAIN_GLOSSARY.items() if k in sel.lower() or sel.lower() in k]
        parts.append(f"针对你选中的「**{sel[:60]}{'…' if len(sel) > 60 else ''}**」：")
        if matched_gloss:
            parts.append(matched_gloss[0])
        if cur_item:
            ai = cur_item.get("ai") or {}
            body = ai.get("abstract_zh") or cur_item.get("full_text") or cur_item.get("sum") or ""
            sents = _split_zh_sentences(body)
            ctx_s = [s for s in sents if sel[:10].lower() in s.lower() or any(t.lower() in s.lower() for t in _extract_query_tokens(sel)[:3])]
            if ctx_s:
                parts.append(f"**在本文语境中：** {highlight_key_points(ctx_s[0], max_bold=3)}")
                if len(ctx_s) > 1:
                    parts.append(f"进一步补充：{ctx_s[1]}")
            elif not matched_gloss:
                parts.append(f"该片段出自《{ai.get('title_zh') or cur_item.get('title')}》，核心主旨为：{highlight_key_points(ai.get('tldr') or '', max_bold=3)}")
        if rel_items:
            parts.append(f"**情报库关联线索：** 全库另有 **{len(rel_items)} 篇**情报提及相关技术或实体，可直接点击下方引用卡片延伸阅读。")
    elif use_article and cur_item:
        ai = cur_item.get("ai") or {}
        t_zh = ai.get("title_zh") or cur_item.get("title", "")
        body = ai.get("abstract_zh") or cur_item.get("full_text") or cur_item.get("sum") or ""
        sents = _split_zh_sentences(body)
        nums = list(dict.fromkeys(re.findall(r"\d+(?:\.\d+)?\s*(?:亿元|万元|千万|百万|%|倍|ms|毫秒|μm|微米|nm|纳米|pL|kHz|℃|天|周|名|个组)", body)))[:8]

        if re.search(r"指标|数据|参数|提升|多少|定量|结果", q):
            parts.append(f"基于《{t_zh}》原文提取的**关键数据与结论**：")
            if nums:
                parts.append("• **量化指标提取：** " + "、".join(f"**{n}**" for n in nums))
            num_sents = [s for s in sents if re.search(r"\d", s)][:3]
            for ns in (num_sents or sents[-2:]):
                parts.append(f"• {highlight_key_points(ns, max_bold=3)}")
        elif re.search(r"汇报|总结|提纲|100字|一句话|简报", q):
            lead = ai.get("tldr") or (sents[0] if sents else t_zh)
            tail = ai.get("result") or (sents[-1] if len(sents) > 1 else "")
            parts.append(f"**可直接用于汇报的精炼摘要（{cur_item.get('date','')} · {cur_item.get('src','')}）：**")
            parts.append(f"近日，{cur_item.get('src','行业媒体')}报道《{t_zh}》。{highlight_key_points(lead, max_bold=3)}" + (f" {tail}" if tail and tail not in lead else ""))
        elif re.search(r"竞品|对比|企业|同行|借鉴|落地", q):
            parts.append(f"结合《{t_zh}》与本库 **20 家微流控与 AI4S 企业档案**，可重点对标以下同行：")
            for c in rel_cos[:3]:
                prods = "、".join(p.get("name", "") for p in (c.get("products") or [])[:2])
                parts.append(f"• **{c['name']}**（{c.get('region','')}）：主打 **{prods}** — {c.get('takeaway') or c.get('tagline','')}")
            if ai.get("insight"):
                parts.append(f"• **方法借鉴方向：** {ai['insight']}")
        else:
            parts.append(f"关于《{t_zh}》的核心要点梳理：")
            if ai.get("problem"):
                parts.append(f"• **研究痛点：** {ai['problem']}")
                parts.append(f"• **方法亮点：** {ai.get('method', '见正文')}")
                parts.append(f"• **核心结论：** {ai.get('result', '见正文')}")
            else:
                # 检索与用户问题词最匹配的句子
                q_toks = _extract_query_tokens(q)
                hit_s = [s for s in sents if any(t.lower() in s.lower() for t in q_toks)][:3]
                pick_s = hit_s or sents[:3]
                for ps in pick_s:
                    parts.append(f"• {highlight_key_points(ps, max_bold=3)}")
            if nums:
                parts.append("• **提及硬指标：** " + "、".join(f"**{n}**" for n in nums[:5]))
    else:
        # 2B. 全库跨 203 篇 + 20 家企业 RAG 问答
        matched_gloss = [v for k, v in _DOMAIN_GLOSSARY.items() if k in check_str]
        if matched_gloss and len(q) <= 18:
            parts.append(matched_gloss[0])
        if rel_cos and re.search(r"对比|比较|企业|公司|产品|厂商|路线", q):
            parts.append(f"从本库 **20 家微流控与 AI4S 企业档案**中为你匹配到 **{len(rel_cos)} 家**高度相关企业：")
            for c in rel_cos[:3]:
                prods = "；".join(f"**{p.get('name','')}**（{p.get('spec','')[:42]}）" for p in (c.get("products") or [])[:2])
                parts.append(f"• **{c['name']}**（{c.get('region','')} · {c.get('stage','')}）：{prods}。核心优势：{c.get('strengths','')}")
        if rel_items:
            parts.append(f"从全库 **{len(items)} 篇**实时情报中检索到 **{len(rel_items)} 条**高相关进展：")
            for idx, it in enumerate(rel_items[:5], 1):
                ai = it.get("ai") or {}
                t_zh = ai.get("title_zh") or it.get("title", "")
                snip = (ai.get("tldr") or it.get("sum") or "")[:95]
                parts.append(f"**[{idx}] 《{t_zh}》**（{it.get('date','')} · {it.get('src','')}）：{highlight_key_points(snip, max_bold=3)}")
        if not parts:
            parts.append("暂未在当前 203 条情报中精准匹配到完全一致的关键词，建议换用更具体的技术词（如 `微球`、`器官芯片`、`LNP`、`PINN`、`融资`、`专利`、`临床` 或企业名称）重试。")

    return {
        "answer": "\n\n".join(parts),
        "citations": citations[:5],
        "companies": co_cards,
        "mode": "local_rag",
        "model": "本地情报检索引擎（配 API Key 可升格大模型）",
    }


# ==================== OPML 2.0 导出（联动 Folo / RSS 阅读器） ====================

def generate_opml(cfg: dict) -> str:
    feeds = cfg.get("sources", {}).get("rss_feeds") or []
    groups: dict[str, list[dict]] = {}
    for f in feeds:
        cat = f.get("category") or "AI + 微流控"
        groups.setdefault(cat, []).append(f)

    # 补充开放学术 RSS 推荐
    groups.setdefault("预印本", [])
    if not any("cs.AI" in (x.get("url") or "") for x in feeds):
        groups["预印本"].append({"name": "arXiv cs.AI", "url": "https://rss.arxiv.org/rss/cs.AI"})

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        '  <head>',
        '    <title>AI + 微流控 信息咨询台订阅源</title>',
        f'    <dateCreated>{dt.datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S GMT")}</dateCreated>',
        '  </head>',
        '  <body>',
    ]
    for cat, flist in groups.items():
        lines.append(f'    <outline text="{html.escape(cat)}" title="{html.escape(cat)}">')
        for f in flist:
            t = html.escape(f.get("name", "RSS"))
            u = html.escape(f.get("url", ""))
            lines.append(f'      <outline type="rss" text="{t}" title="{t}" xmlUrl="{u}"/>')
        lines.append('    </outline>')
    lines.extend(['  </body>', '</opml>', ''])
    opml = "\n".join(lines)
    if EXCLUDED_ITEM_RE.search(opml):
        raise ValueError("订阅源未通过内容检查")
    return opml


def save_opml(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OPML_PATH.write_text(generate_opml(cfg), encoding="utf-8")


# ==================== 多渠道推送（飞书 / 企业微信 / 邮件） ====================

def _pick_digest_items(items: list[dict], date_str: str | None = None, limit: int = 12) -> list[dict]:
    d = date_str or today_str()
    today_list = [i for i in items if i.get("fetched_date") == d or i.get("date") == d]
    pool = today_list if len(today_list) >= 3 else items
    pool = sorted(pool, key=lambda x: (x.get("date", ""), x.get("updated", 0)), reverse=True)
    return pool[:limit]


def push_feishu(webhook: str, digest_items: list[dict], title: str) -> dict:
    elements = []
    for idx, it in enumerate(digest_items[:10], 1):
        ai = it.get("ai") or {}
        t_show = ai.get("title_zh") or it.get("title", "")
        summary = ai.get("tldr") or (it.get("sum") or "")[:110]
        col_n = COL_NAMES.get(it.get("col", ""), "资讯")
        link = it.get("url") or it.get("pdf_url") or ""
        head = f"**{idx}. [{col_n}] [{t_show}]({link})**" if link else f"**{idx}. [{col_n}] {t_show}**"
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"{head}\n{summary}"}})
    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
            "elements": elements or [{"tag": "div", "text": {"tag": "lark_md", "content": "今日暂无新增条目"}}],
        },
    }
    res = http_post_json(webhook, payload, timeout=15)
    return {"channel": "飞书", "ok": res.get("code", 0) == 0 or res.get("StatusCode", 0) == 0, "resp": str(res)[:160]}


def push_wecom(webhook: str, digest_items: list[dict], title: str) -> dict:
    lines = [f"### {title}\n"]
    for idx, it in enumerate(digest_items[:10], 1):
        ai = it.get("ai") or {}
        t_show = ai.get("title_zh") or it.get("title", "")
        summary = ai.get("tldr") or (it.get("sum") or "")[:90]
        col_n = COL_NAMES.get(it.get("col", ""), "资讯")
        link = it.get("url") or it.get("pdf_url") or ""
        head = f"[{t_show}]({link})" if link else t_show
        lines.append(f"**{idx}. [{col_n}] {head}**\n> {summary}\n")
    payload = {"msg_type": "markdown", "msgtype": "markdown", "markdown": {"content": "\n".join(lines)[:3900]}}
    res = http_post_json(webhook, payload, timeout=15)
    return {"channel": "企业微信", "ok": res.get("errcode", 0) == 0, "resp": str(res)[:160]}


def push_email(em_cfg: dict, digest_items: list[dict], title: str) -> dict:
    host = em_cfg.get("smtp_host", "").strip()
    port = int(em_cfg.get("smtp_port", 465))
    user = em_cfg.get("username", "").strip()
    pwd = em_cfg.get("password", "").strip()
    from_addr = em_cfg.get("from_addr", "").strip() or user
    to_addrs = em_cfg.get("to_addrs") or []
    if isinstance(to_addrs, str):
        to_addrs = [x.strip() for x in to_addrs.split(",") if x.strip()]
    if not (host and user and pwd and to_addrs):
        raise RuntimeError("邮箱 SMTP 配置不完整（需填写主机、账号、授权码与收件人）")

    cards = []
    plain = [title, ""]
    for idx, it in enumerate(digest_items, 1):
        ai = it.get("ai") or {}
        t_show = ai.get("title_zh") or it.get("title", "")
        summary = ai.get("tldr") or it.get("sum") or ""
        col_n = COL_NAMES.get(it.get("col", ""), "资讯")
        link = it.get("url") or ""
        pdf = it.get("pdf_url") or ""
        plain.append(f"{idx}. [{col_n}] {t_show}\n   {summary}\n   {link}")
        links_html = ""
        if link:
            links_html += f'<a href="{html.escape(link)}" style="color:#0969da;margin-right:12px">查看原文</a>'
        if pdf:
            links_html += f'<a href="{html.escape(pdf)}" style="color:#8250df">PDF 文献</a>'
        cards.append(
            f'<div style="padding:12px 14px;border:1px solid #d0d7de;border-radius:8px;margin-bottom:10px;background:#fff">'
            f'<div style="font-size:12px;color:#656d76;margin-bottom:4px">[{html.escape(col_n)}] {html.escape(it.get("src",""))} · {html.escape(it.get("date",""))}</div>'
            f'<div style="font-size:15px;font-weight:600;margin-bottom:6px;color:#1f2328">{html.escape(t_show)}</div>'
            f'<div style="font-size:13px;color:#424a53;line-height:1.6;margin-bottom:8px">{html.escape(summary)}</div>'
            f'<div style="font-size:12px">{links_html}</div></div>'
        )
    html_body = (
        f'<div style="font-family:-apple-system,Segoe UI,Microsoft YaHei,sans-serif;max-width:740px;margin:0 auto;padding:20px;background:#f6f8fa">'
        f'<h2 style="margin:0 0 14px;color:#0969da">{html.escape(title)}</h2>'
        f'{"".join(cards)}</div>'
    )
    msg = MIMEMultipart("alternative")
    msg["Subject"] = title
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_addrs)
    msg.attach(MIMEText("\n".join(plain), "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    ctx = ssl.create_default_context()
    if em_cfg.get("smtp_ssl", True):
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
            s.login(user, pwd)
            s.sendmail(from_addr, to_addrs, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(user, pwd)
            s.sendmail(from_addr, to_addrs, msg.as_string())
    return {"channel": "邮件", "ok": True, "resp": f"已发送至 {len(to_addrs)} 个收件人"}


def push_daily_digest(items: list[dict], cfg: dict, force: bool = False) -> list[dict]:
    push = cfg.get("push") or {}
    if not force and not push.get("enabled"):
        return []
    digest_items = _pick_digest_items(items, limit=12)
    title = f"AI + 微流控 每日情报简报（{today_str()} · {len(digest_items)} 条精选）"
    results = []
    if (push.get("feishu_webhook") or "").strip():
        try:
            results.append(push_feishu(push["feishu_webhook"].strip(), digest_items, title))
        except Exception as e:
            results.append({"channel": "飞书", "ok": False, "resp": str(e)[:160]})
    if (push.get("wecom_webhook") or "").strip():
        try:
            results.append(push_wecom(push["wecom_webhook"].strip(), digest_items, title))
        except Exception as e:
            results.append({"channel": "企业微信", "ok": False, "resp": str(e)[:160]})
    em = push.get("email") or {}
    if em.get("enabled") and em.get("smtp_host"):
        try:
            results.append(push_email(em, digest_items, title))
        except Exception as e:
            results.append({"channel": "邮件", "ok": False, "resp": str(e)[:160]})
    return results


# ==================== 数据合并与持久化 ====================

def _read_data(path: Path, expected: type):
    # 新安装允许没有数据文件。已存在但损坏或不可读时，禁止把失败当成清空。
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return expected()
    data = json.loads(raw)
    if not isinstance(data, expected) or (expected is list and not all(isinstance(x, dict) for x in data)):
        raise ValueError("数据文件格式错误，已停止更新")
    return data


def _write_data(path: Path, payload: str) -> None:
    # 暂存文件放在同一目录。写入失败保留原文件，读者只会看到完整版本。
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            stream.write(payload)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def load_items() -> list[dict]:
    return _read_data(ITEMS_JSON, list)


def load_meta() -> dict:
    return _read_data(META_JSON, dict)


def load_companies() -> list[dict]:
    return _read_data(COMPANIES_JSON, list)


def save_companies(companies: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(companies, ensure_ascii=False, indent=2)
    if EXCLUDED_ITEM_RE.search(payload):
        raise ValueError("企业数据未通过内容检查")
    _write_data(COMPANIES_JSON, payload)


def load_events() -> list[dict]:
    return _read_data(EVENTS_JSON, list)


def save_all_data(items: list[dict], meta: dict, cfg: dict, *, events: list[dict] | None = None,
                  update_opml: bool = True) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    companies = load_companies()
    write_events = events is not None
    if not write_events:
        events = load_events()
    bundle = public_bundle(items, meta, companies, events)
    if update_opml:
        save_opml(cfg)
    if write_events:
        _write_data(EVENTS_JSON, json.dumps(events, ensure_ascii=False, indent=2))
    for path, payload in bundle.items():
        _write_data(path, payload)


def public_bundle(items: list[dict], meta: dict, companies: list[dict], events: list[dict]) -> dict[Path, str]:
    """从同一份快照生成公开数据，不读取本机配置、公司或日历。"""
    js_payload = json.dumps({"items": items, "meta": meta, "companies": companies, "events": events}, ensure_ascii=False)
    if EXCLUDED_ITEM_RE.search(js_payload):
        raise ValueError("发布数据未通过内容检查")
    # 拆分首屏轻量索引（剔除长正文与长译文，首屏体积瘦身 ~75%）+ 按需加载正文包
    slim_items: list[dict] = []
    bodies: dict[str, dict] = {}
    for it in items:
        s_it = dict(it)
        ft = str(s_it.pop("full_text", "") or "")
        ai_orig = s_it.get("ai")
        az = ""
        if isinstance(ai_orig, dict):
            s_ai = dict(ai_orig)
            az = str(s_ai.pop("abstract_zh", "") or "")
            s_it["ai"] = s_ai
        if ft or az:
            s_it["_has_body"] = 1
            if len(ft) >= 200:
                s_it["_has_source"] = 1
            if ft and az and ft == az:
                bodies[it["id"]] = {"f": ft, "s": 1}
            else:
                b: dict[str, str] = {}
                if ft:
                    b["f"] = ft
                if az:
                    b["a"] = az
                bodies[it["id"]] = b
        slim_items.append(s_it)
    return {
        ITEMS_JSON: json.dumps(items, ensure_ascii=False, indent=2),
        META_JSON: json.dumps(meta, ensure_ascii=False, indent=2),
        ITEMS_INDEX_JSON: json.dumps(slim_items, ensure_ascii=False, separators=(",", ":")),
        ITEMS_BODIES_JSON: json.dumps(bodies, ensure_ascii=False, separators=(",", ":")),
        ITEMS_JS: f"window.__DESK_DATA__ = {js_payload};\n",
    }


class PublicFilter:
    """仅保存匹配摘要，日志不输出原词。"""
    rules = {'981aae92d74e28ddcc7a1386e48481d1cae20830de6f1e087a26bf7aaab65536': (5, '3f8163ff10ecb2d2eb0d8d3f68f22afa4ad85aca49071311c4fd8aecf68014c0'), '67fdc78708a70de1f16d772d2baa722a79e523bba589647651a606ad116796fa': (4, 'c68ee05e7b8f0a2ccd1903f42b4b85f5f0987c3a71a587d765c15117cb5c293c')}
    def search(self, text):
        for m in re.finditer(r'[\u3400-\u9fff]{4,}', text):
            run = m[0]
            for pos in range(len(run)-3):
                rule = _prefix_rule(run[pos:pos+2])
                if rule and hashlib.sha256(run[pos:pos+rule[0]].encode()).hexdigest() == rule[1]:
                    return True
        return False


@functools.lru_cache(maxsize=65536)
def _prefix_rule(prefix):
    return PublicFilter.rules.get(hashlib.sha256(prefix.encode()).hexdigest())


EXCLUDED_ITEM_RE = PublicFilter()


def _doi_key(value: str) -> str:
    """统一 DOI 链接和大小写，保留标识符中的标点。"""
    raw = str(value or "").strip()
    if re.match(r"^https?://(?:dx\.)?doi\.org/", raw, re.I):
        raw = urllib.parse.unquote(urllib.parse.urlsplit(raw).path[1:])
    raw = re.sub(r"^doi:\s*", "", raw, flags=re.I).casefold()
    return raw if raw.startswith("10.") and "/" in raw else ""


def _paper_doi(item: dict) -> str:
    return _doi_key((item.get("paper") or {}).get("doi") or item.get("url"))


def excluded_paper_dois(cfg: dict) -> set[str]:
    """人工核对过的公开 DOI，只限制自动收录，不删除库中或手动添加的记录。"""
    values = (cfg.get("sources") or {}).get("excluded_paper_dois") or []
    return {key for value in values if (key := _doi_key(value))}


def _bid_key(item):
    """公告主键优先使用政采原链，同一公告可能经转载或 HTTP(S) 两种入口收录。"""
    p = item.get("project") or {}
    if p.get("kind") != "bid":
        return ""
    if primary := alerts.ccgp_key(alerts.ccgp_url(item)):
        return primary
    link = item.get("url") or ""
    # 上海电机学院主站与采购站共用文章编号，但栏目号不同。只合并同日同文，不合并同名重招。
    mirror = re.fullmatch(r"https://(?:www|zbb)\.sdju\.edu\.cn/(20\d{2}/\d{4})/c\d+a(\d+)/page\.htm", link)
    if mirror:
        return f"sdju:{mirror[1]}:{mirror[2]}"
    return link


def merge_items(existing: list[dict], incoming: list[dict], max_keep: int = 600, *,
                excluded_dois=()) -> tuple[list[dict], int]:
    def _is_excluded(it: dict) -> bool:
        ai = it.get("ai") or {}
        blob = " ".join(str(x or "") for x in (it.get("title"), it.get("sum"), it.get("full_text"), ai.get("title_zh"), ai.get("abstract_zh")))
        return bool(EXCLUDED_ITEM_RE.search(blob))

    existing = [x for x in existing if not _is_excluded(x)]
    incoming = [x for x in incoming if not _is_excluded(x) and _paper_doi(x) not in excluded_dois]
    by_id: dict[str, dict] = {}
    by_doi: dict[str, dict] = {}
    by_url: dict[str, dict] = {}
    by_bid: dict[str, dict] = {}
    by_title: dict[str, dict] = {}

    def index_item(it: dict) -> None:
        by_id[it["id"]] = it
        if key := _bid_key(it):
            by_bid[key] = it
        doi = _paper_doi(it)
        if doi:
            by_doi[doi] = it
        u = (it.get("url") or "").strip().rstrip("/").lower()
        if u:
            by_url[u] = it
        tk = norm_key(it.get("title") or "")
        if len(tk) >= 12:
            by_title[tk] = it

    merged = [copy.deepcopy(x) for x in existing]
    for x in merged:
        index_item(x)

    added = 0
    for inc in incoming:
        doi = _paper_doi(inc)
        u = (inc.get("url") or "").strip().rstrip("/").lower()
        tk = norm_key(inc.get("title") or "")
        bid_key = _bid_key(inc)
        match = by_id.get(inc["id"]) or by_bid.get(bid_key) or by_doi.get(doi)
        if not match:
            candidate = by_url.get(u) or by_title.get(tk)
            if candidate and bid_key and _bid_key(candidate) != bid_key and by_url.get(u) is not candidate:
                # 同名、不同公告（包括再次招标）必须独立保存。
                candidate = None
            # 同题或共用落地页的两篇论文若各有明确且不同的 DOI，分别保留。
            if candidate and (not doi or not _paper_doi(candidate)):
                match = candidate
        if match:
            if (inc.get("project") or {}).get("checked") and (
                    match.get("url") == inc.get("url") or (bid_key and _bid_key(match) == bid_key)):
                prior = match.get("project") or {}
                fresh = copy.deepcopy(inc["project"])
                for field in ("number", "buyer", "amount", "supplier", "planMonth"):
                    if not fresh.get(field) and prior.get(field):
                        fresh[field] = prior[field]
                # 截止日和领标期以同一次核验为准，不能拼接新旧日期生成“可领标”。
                if fresh.get("planMonth") and not fresh.get("credit"):
                    fresh["credit"] = "预计采购时间 " + fresh["planMonth"]
                match["project"] = fresh
                if bid_key:
                    by_bid[bid_key] = match
                # 已核验公告仅联动更新公开摘要，保留个人精读和批注。
                if (inc.get("full_text") and (match.get("ai") or {}).get("model") == "公开来源摘要"
                        and (inc.get("ai") or {}).get("model") == "公开来源摘要"):
                    match["full_text"] = inc["full_text"]
                    match["ai"] = copy.deepcopy(inc["ai"])
                    summary = inc.get("sum")
                    if fresh.get("origin") == "中国政府采购网":
                        summary = alerts.bid_summary(fresh)
                    if summary:
                        match["sum"] = match["ai"]["card_summary"] = summary
            # 保留用户个人状态（星标、已读、笔记、AI精读、核验状态），只补全缺失的全文/PDF/引用数
            if inc.get("project") and not match.get("project"):
                match["project"] = copy.deepcopy(inc["project"])
            if not match.get("full_text") and inc.get("full_text"):
                match["full_text"] = inc["full_text"]
            if not match.get("pdf_url") and inc.get("pdf_url"):
                match["pdf_url"] = inc["pdf_url"]
            if not match.get("code_url") and inc.get("code_url"):
                match["code_url"] = inc["code_url"]
            if not match.get("ai") and inc.get("ai"):
                match["ai"] = inc["ai"]
            if inc.get("paper"):
                mp = match.setdefault("paper", {})
                for k, v in inc["paper"].items():
                    if v and not mp.get(k):
                        mp[k] = v
                if inc["paper"].get("cited_by"):
                    mp["cited_by"] = inc["paper"]["cited_by"]
        else:
            merged.append(inc)
            index_item(inc)
            added += 1

    # 优先保留星标、人工录入、待办和最新条目
    merged.sort(key=lambda x: (x.get("date", ""), x.get("updated", 0)), reverse=True)
    if len(merged) > max_keep:
        pinned = [x for x in merged if x.get("star") or x.get("notes") or x.get("source_type") in (None, "manual") or x.get("col") in ("learn", "todo")]
        # 保留最近的专项线索，避免低频的采购公告被通用论文挤出。
        pinned_ids = {x["id"] for x in pinned}
        for kind, limit in (("bid", 65), ("industry", 90), ("patent", 75), ("funding", 55), ("paper", 120)):
            keep = [x for x in merged if x["id"] not in pinned_ids and (x.get("project") or {}).get("kind") == kind]
            selected = keep[:max(0,min(limit,max_keep-len(pinned)))]
            pinned.extend(selected)
            pinned_ids.update(x["id"] for x in selected)
        rest = [x for x in merged if x["id"] not in pinned_ids]
        merged = pinned + rest[: max(0, max_keep - len(pinned))]
        merged.sort(key=lambda x: (x.get("date", ""), x.get("updated", 0)), reverse=True)
    return merged, added


def _clean_table_pipes(text: str) -> str:
    """将政府采购网等抓取出的管道表格行（| 字段 | 值 |）整理为干净易读的键值对段落。"""
    out = []
    for line in re.split(r"\n+", text or ""):
        s = line.strip()
        if not s:
            continue
        if "|" in s:
            cells = [c.strip() for c in s.split("|") if c.strip() and not re.fullmatch(r"[-:：—\s]+", c.strip())]
            if not cells:
                continue
            if len(cells) == 2 and len(cells[0]) <= 24:
                s = f"{cells[0]}：{cells[1]}"
            elif len(cells) == 4 and len(cells[0]) <= 18 and len(cells[2]) <= 18:
                s = f"{cells[0]}：{cells[1]}　｜　{cells[2]}：{cells[3]}"
            else:
                s = "　｜　".join(cells)
        out.append(s)
    return "\n\n".join(out)


def _extract_google_patent(url: str) -> tuple[str, dict]:
    """从 Google Patents 中文页抽取真实专利摘要、专利权人、发明人、日期、分类号与核心权利要求。"""
    raw = http_get(url, timeout=14).decode("utf-8", errors="replace")
    m_abs = re.search(r'<section[^>]+itemprop="abstract"[^>]*>(.*?)</section>', raw, re.S | re.I)
    abs_txt = clean_text(m_abs.group(1)) if m_abs else ""
    abs_txt = re.sub(r"^(?:Abstract|摘要)\s*[:：]?\s*", "", abs_txt, flags=re.I).strip()

    assignees = list(dict.fromkeys(clean_text(x) for x in re.findall(r'<dd[^>]+itemprop="assigneeOriginal"[^>]*>(.*?)</dd>', raw, re.S | re.I) if clean_text(x)))
    inventors = list(dict.fromkeys(clean_text(x) for x in re.findall(r'<dd[^>]+itemprop="inventor"[^>]*>(.*?)</dd>', raw, re.S | re.I) if clean_text(x)))
    m_fdate = re.search(r'<time[^>]+itemprop="filingDate"[^>]*>([^<]+)</time>', raw, re.I)
    m_pdate = re.search(r'<time[^>]+itemprop="publicationDate"[^>]*>([^<]+)</time>', raw, re.I)
    ipcs = list(dict.fromkeys(clean_text(x) for x in re.findall(r'<span[^>]+itemprop="Code"[^>]*>([A-H]\d{2}[A-Z]\d+/\d+)</span>', raw, re.I)))[:4]

    claims_list = []
    for cm in re.findall(r'<div[^>]+class="claim-text"[^>]*>(.*?)</div>', raw, re.S | re.I)[:4]:
        ct = clean_text(cm)
        if len(ct) >= 24 and ct not in claims_list:
            claims_list.append(ct)
    if not claims_list:
        m_clm = re.search(r'<section[^>]+itemprop="claims"[^>]*>(.*?)</section>', raw, re.S | re.I)
        if m_clm:
            ct = re.sub(r"^(?:Claims|权利要求书?)\s*\(\d+\)\s*", "", clean_text(m_clm.group(1)), flags=re.I)
            if len(ct) >= 30:
                claims_list.append(ct[:900])

    parts = []
    if abs_txt:
        parts.append(f"【专利摘要】\n{to_simplified_zh(abs_txt)}")
    meta_bits = []
    if assignees:
        meta_bits.append(f"申请人/专利权人：{'、'.join(to_simplified_zh(x) for x in assignees[:3])}")
    if inventors:
        meta_bits.append(f"发明人：{'、'.join(to_simplified_zh(x) for x in inventors[:6])}")
    if m_fdate:
        meta_bits.append(f"申请日：{m_fdate.group(1).strip()}")
    if m_pdate:
        meta_bits.append(f"公开/公告日：{m_pdate.group(1).strip()}")
    if ipcs:
        meta_bits.append(f"IPC 分类号：{', '.join(ipcs)}")
    if meta_bits:
        parts.append("【著录信息】\n" + "；".join(meta_bits) + "。")
    if claims_list:
        clm_txt = "\n".join(to_simplified_zh(c) for c in claims_list)[:1200]
        parts.append(f"【核心权利要求（摘录）】\n{clm_txt}")

    extra = {}
    if assignees:
        extra["assignee"] = to_simplified_zh(assignees[0])
    if inventors:
        extra["inventors"] = "、".join(to_simplified_zh(x) for x in inventors[:5])
    if m_fdate:
        extra["filingDate"] = m_fdate.group(1).strip()
    if ipcs:
        extra["ipc"] = ", ".join(ipcs[:3])
    return "\n\n".join(parts), extra


def _extract_paper_by_doi(doi: str, limits=None) -> dict | None:
    """按 DOI 从 OpenAlex / Europe PMC 补全项目专项论文的完整英文摘要、作者与 OA PDF。"""
    clean_doi = _doi_key(doi)
    if not clean_doi:
        return None
    try:
        limits = limits or SourceLimits()
        try:
            url = f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(clean_doi, safe='/')}"
            w = limits.call(http_get_json, url, timeout=12)
            if not isinstance(w, dict) or _doi_key(w.get("doi")) != clean_doi:
                w = {}
        except (OSError, ValueError, SourcePaused):
            w = {}  # 主站限流、未收录或响应异常，继续查 Europe PMC。
        abs_txt = reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
        authors = ", ".join((a.get("author") or {}).get("display_name", "") for a in (w.get("authorships") or [])[:10] if (a.get("author") or {}).get("display_name"))
        if len(w.get("authorships") or []) > 10:
            authors += " et al."
        primary = w.get("primary_location") or {}
        journal = clean_text((primary.get("source") or {}).get("display_name") or "")
        oa = w.get("open_access") or {}
        best_oa = w.get("best_oa_location") or {}
        pdf_url = best_oa.get("pdf_url") or primary.get("pdf_url") or ""
        if pdf_url and not pdf_url.startswith("http"):
            pdf_url = ""
        out = {
            "abstract": abs_txt,
            "authors": authors,
            "journal": journal,
            "year": str(w.get("publication_year") or ""),
            "doi": clean_doi,
            "cited_by": int(w.get("cited_by_count") or 0),
            "is_oa": bool(oa.get("is_oa")),
            "pdf_url": pdf_url,
        }
        if len(abs_txt) >= 80:
            return out
        # OpenAlex 缺摘要时尝试 Europe PMC 兜底
        try:
            ep_q = urllib.parse.quote(f'DOI:"{clean_doi}"')
            ep = limits.call(http_get_json, f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&resultType=core&pageSize=1&query={ep_q}", timeout=10)
            r0 = (ep.get("resultList", {}).get("result") or [None])[0]
            if (r0 and _doi_key(r0.get("doi")) == clean_doi
                    and len(r0.get("abstractText") or "") >= 80):
                out["abstract"] = clean_text(r0["abstractText"])
                if not out["authors"] and r0.get("authorString"):
                    out["authors"] = clean_text(r0["authorString"])
        except Exception:
            pass
        # Springer (10.1007/) 公开摘要页面兜底
        if len(out.get("abstract") or "") < 80 and clean_doi.startswith("10.1007/"):
            try:
                sp_raw = http_get(f"https://link.springer.com/article/{urllib.parse.quote(clean_doi, safe='/')}", timeout=12)
                if sp_raw.startswith(b"\x1f\x8b"):
                    sp_raw = gzip.decompress(sp_raw)
                sp_html = sp_raw.decode("utf-8", errors="replace")
                m_abs = re.search(r'id=["\']Abs1-content["\'][^>]*>(.*?)</div>', sp_html, re.S | re.I)
                if m_abs:
                    sp_abs = clean_text(re.sub(r"<[^>]+>", " ", m_abs.group(1)))
                    if len(sp_abs) >= 80:
                        out["abstract"] = sp_abs
            except Exception:
                pass
        return out if w or out["abstract"] else None
    except Exception:
        return None


def _news_overlap(headline: str, candidate: str) -> float:
    """按原标题的连续汉字对和完整英文词计算覆盖率，避免泛词相同就串稿。"""
    def tokens(text):
        return set(re.findall(r"(?=([\u4e00-\u9fff]{2}|(?<![a-z0-9])[a-z0-9]{2,}(?![a-z0-9])))",
                              (text or "").lower()))
    wanted = tokens(headline)
    return len(wanted & tokens(candidate)) / len(wanted) if len(wanted) >= 4 else 0.0


def _resolve_gnews_via_bing(title: str, limits=None) -> tuple[str, str]:
    """针对 news.google.com 跳转链，优先按逗号前核心主句通过 Bing News 反查直达原文并抽取正文。"""
    raw_t = (title or "").strip()
    core = re.split(r"[，,：:|｜]", raw_t)[0].strip()
    core = re.sub(r"[“”\"'【】\[\]（）()]", " ", core).strip()
    if len(core) < 5:
        return "", ""
    limits = limits or SourceLimits()
    for q in dict.fromkeys([core, re.sub(r"[，,：:、]", " ", raw_t)[:34]]):
        try:
            rss_url = f"https://www.bing.com/news/search?q={urllib.parse.quote(q)}&format=rss"
            raw = limits.call(http_get, rss_url, timeout=10)
            root = ET.fromstring(raw)
            best_link, best_desc, best_ov = "", "", 0
            for row in root.findall("./channel/item")[:8]:
                rt = clean_text(row.findtext("title") or "")
                rd = clean_text(row.findtext("description") or "")
                rl = (row.findtext("link") or "").strip()
                ov = _news_overlap(raw_t, rt)
                if ov > best_ov:
                    best_ov = ov
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(rl).query)
                    best_link = (qs.get("url") or [rl])[0]
                    best_desc = rd
            if best_ov >= 0.68:
                if best_link.startswith(("https://", "http://")) and "bing.com" not in best_link:
                    ft = fetch_article_fulltext(best_link, timeout=10)
                    if len(ft) >= 140 and _news_overlap(raw_t, ft[:2000]) >= 0.50:
                        return ft, best_link
                    if len(best_desc) >= 90 and _news_overlap(raw_t, best_desc) >= 0.60:
                        return best_desc, best_link
        except SourcePaused:
            break
        except Exception:
            continue
    return "", ""


def _enrich_single_project_item(it: dict, limits=None) -> bool:
    """为单条项目追踪条目补全真实正文/专利说明书/论文摘要/招采详情与重点标粗摘要。"""
    proj = it.get("project")
    if not proj or proj.get("checked") or proj.get("summaryVerified") or proj.get("reviewChange") or len((it.get("full_text") or "").strip()) >= 220:
        return False
    kind = proj.get("kind", "")
    url = (it.get("url") or "").strip()
    changed = False

    try:
        if kind == "patent" and "patents.google.com" in url:
            txt, extra = _extract_google_patent(url)
            if len(txt) >= 120:
                it["full_text"] = txt[:6000]
                proj.update(extra)
                changed = True
        elif kind == "paper" or "doi.org/" in url:
            doi = proj.get("doi") or (url if "doi.org/" in url else "")
            info = _extract_paper_by_doi(doi, limits)
            if info and not EXCLUDED_ITEM_RE.search(json.dumps(info, ensure_ascii=False)):
                p_meta = it.get("paper") or {}
                for k in ("authors", "journal", "year", "doi", "cited_by", "is_oa"):
                    if info.get(k):
                        p_meta[k] = info[k]
                it["paper"] = p_meta
                if info.get("pdf_url") and not it.get("pdf_url"):
                    it["pdf_url"] = info["pdf_url"]
                if len(info.get("abstract") or "") >= 80:
                    it["full_text"] = info["abstract"][:6000]
                    changed = True
                elif info.get("authors"):
                    changed = True
        elif url and "news.google.com" not in url and not url.lower().endswith(".pdf"):
            raw_ft = fetch_article_fulltext(url, timeout=12, bid=kind == "bid")
            ft = _clean_table_pipes(to_simplified_zh(raw_ft))
            usable = len(ft) >= 140 or (kind == "bid" and alerts.bid_contact_block(ft))
            if usable and not EXCLUDED_ITEM_RE.search(ft):
                it["full_text"] = alerts.bid_excerpt(ft, 6500) if kind == "bid" else ft[:6500]
                if kind == "bid":
                    supplier = alerts.bid_supplier(ft)
                    buyer = alerts.bid_buyer(ft)
                    amount = alerts.bid_amount(ft, alerts.is_bid_result(it.get("title", ""), url))
                    number = alerts.bid_number(ft)
                    m_gov = re.search(r"(https?://(?:www\.)?ccgp(?:-[a-z]+)?\.gov\.cn/[^\s<>\"']+)", ft)
                    proj.update(alerts.bid_dates(ft))
                    if supplier and not proj.get("supplier"):
                        proj["supplier"] = supplier
                    if buyer and not proj.get("buyer"):
                        proj["buyer"] = buyer
                    if amount and not proj.get("amount"):
                        proj["amount"] = amount
                    if number and not proj.get("number"):
                        proj["number"] = number
                    if m_gov and not proj.get("primary"):
                        proj["primary"] = m_gov.group(1).strip()
                changed = True
        elif "news.google.com" in url:
            ft, real_u = _resolve_gnews_via_bing(it.get("title") or "", limits)
            ft = to_simplified_zh(ft)
            if len(ft) >= 90 and not EXCLUDED_ITEM_RE.search(ft):
                it["full_text"] = ft[:5000]
                if real_u and real_u.startswith("http") and "bing.com" not in real_u:
                    proj["resolved_url"] = real_u
                    if proj.pop("bodyUnverified", False):
                        proj.pop("credit", None)
                changed = True
    except Exception:
        return False

    if changed:
        # 用真实正文重新生成精炼简体中文与重点标粗摘要（保留原有备注作为兜底）
        if kind == "bid" and alerts.bid_contact_block(it.get("full_text") or ""):
            # 联系段可能是唯一可读正文。列表只用项目要素，不从联系段摘取摘要。
            note = alerts.bid_summary(proj) or "请在公告详情中核对采购要求和时间安排。"
            it["sum"] = note
            it["ai"] = {**(it.get("ai") or {}), "card_summary": note, "tldr": note,
                        "abstract_zh": it["full_text"], "model": "公开来源摘要"}
        elif len((it.get("full_text") or "").strip()) >= 90:
            ai_obj = _build_local_zh_summary(it)
            it["ai"] = ai_obj
            if ai_obj.get("tldr"):
                it["sum"] = ai_obj["tldr"]
        it["updated"] = int(dt.datetime.now().timestamp() * 1000)
    return changed


def enrich_project_items(items: list[dict], max_items: int = 120, limits=None) -> int:
    """并发为项目追踪条目补全真实正文、专利说明书、论文摘要与招采明细。"""
    cands = [x for x in items if x.get("project") and not x["project"].get("summaryVerified") and len((x.get("full_text") or "").strip()) < 220][:max_items]
    if not cands:
        return 0
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        enrich = functools.partial(_enrich_single_project_item, limits=limits or SourceLimits())
        for ok in ex.map(enrich, cands):
            if ok:
                done += 1
    return done


def _bid_noise(item: dict) -> bool:
    is_bid = ((item.get("project") or {}).get("kind") == "bid"
              or "采购招标" in (item.get("tags") or []))
    return is_bid and alerts.is_bid_noise(item.get("title"), (item.get("sum") or "") + " " + (item.get("full_text") or ""))


def update_bid_reviews(items: list[dict], now: dt.datetime | None = None) -> None:
    """按项目编号及发布日期关联后续公告。复用编号的再次招标不继承旧变更。"""
    now = now or dt.datetime.now(project_sources.CN)
    if now.tzinfo:
        now = now.astimezone(project_sources.CN)
    cutoff = (now.date() - dt.timedelta(days=30)).isoformat()
    notices = {}
    originals = []
    for item in items:
        p = item.get("project") or {}
        if p.get("kind") != "bid":
            continue
        p.pop("reviewChange", None)
        p.pop("closedByNotice", None)
        title, url = item.get("title") or "", p.get("primary") or item.get("url") or ""
        number = (p.get("number") or "").strip().casefold()
        day = item.get("date") or ""
        text = item.get("full_text") or ""
        result = alerts.is_bid_result(title, url)
        change = alerts.is_bid_change(title, url)
        if result or change:
            # 更正公告也可能明确宣告废标，此时原公告同样应停报。
            if re.search(r"结果类型\s*[：:]\s*(?:废标|流标|终止)", text):
                p["closedByNotice"] = True
                result = True
            if result and not change and text and not p.get("amount") and not re.search(r"废标|流标|撤销|终止|取消", title):
                amount = alerts.bid_amount(text, is_result=True)
                if amount:
                    p["amount"] = amount
            if number and day:
                notices.setdefault(number, []).append((day, result))
            continue
        if p.get("planMonth") or "采购意向" in title or "预计采购时间" in (p.get("credit") or ""):
            if not p.get("planMonth") or not p.get("amount"):
                month, amount = alerts.intention_fields(text, title)
                month = alerts.plan_month(p.get("credit") or "") or month
                if month and not p.get("planMonth"):
                    p["planMonth"] = month
                if amount and not p.get("amount"):
                    p["amount"] = amount
            continue
        if not p.get("amount") and text:
            amount = alerts.bid_amount(text)
            if amount:
                p["amount"] = amount
        if re.search(r"征求意见|需求公示|招标预告", title):
            continue
        deadline = (p.get("deadline") or "").replace("T", " ")
        end = deadline or (p.get("fileEnd") or "").replace("T", " ")
        if not deadline and day and day < cutoff:
            continue
        if end:
            try:
                if len(end) == 10:
                    if dt.date.fromisoformat(end) < now.date():
                        continue
                else:
                    instant = dt.datetime.fromisoformat(re.sub(r"^(\d{4}-\d\d-\d\d )(\d):", r"\g<1>0\2:", end))
                    if instant.tzinfo:
                        instant = instant.astimezone(project_sources.CN).replace(tzinfo=None)
                    if instant <= now.replace(tzinfo=None):
                        continue
            except ValueError:
                continue
        if day and number:
            originals.append((p, number, day))

    for p, number, day in originals:
        later = [result for date, result in notices.get(number, ()) if date >= day]
        if later:
            p["reviewChange"] = True
        if any(later):
            p["closedByNotice"] = True


def _merge_during_refresh(before: list[dict], fetched: list[dict], latest: list[dict]) -> list[dict]:
    """将抓取期间的增删和字段修改叠加到抓取结果，避免旧快照回写。"""
    base = {x["id"]: x for x in before}
    disk = {x["id"]: x for x in latest}
    result = {x["id"]: x for x in fetched if x["id"] not in base or x["id"] in disk}
    for key, current in disk.items():
        old = base.get(key)
        if old == current:
            continue
        if not old or key not in result:
            result[key] = current
            continue
        row = result[key]
        # URL 被用户换掉后，本轮按旧地址抓取的正文、摘要和公告字段均失效。
        if current.get("url") != old.get("url"):
            result[key] = current
            continue
        for field in old.keys() - current.keys():
            row.pop(field, None)
        for field, value in current.items():
            if field not in old or value != old[field]:
                row[field] = value
    return sorted((x for x in result.values() if not _bid_noise(x)),
                  key=lambda x: (x.get("date", ""), x.get("updated", 0)), reverse=True)


def run_fetch_pipeline(cfg: dict | None = None, do_ai: bool = True, do_push: bool = False, *,
                       data_lock=None) -> dict:
    lock = data_lock if data_lock is not None else nullcontext()
    with lock:
        cfg = cfg or load_config()
        existing = load_items()
        events = load_events()
    incoming: list[dict] = []
    logs: list[dict] = []

    limits = SourceLimits()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [
            ex.submit(fetch_openalex_queries, cfg, limits),
            ex.submit(fetch_openalex_scholars, cfg, limits),
            ex.submit(fetch_openalex_journals, cfg, limits),
            ex.submit(fetch_pubmed, cfg),
            ex.submit(fetch_clinical_trials, cfg),
            ex.submit(fetch_huggingface_papers, cfg),
            ex.submit(fetch_github_repos, cfg),
            ex.submit(fetch_all_rss, cfg, limits),
            ex.submit(project_sources.collect, http_get, stable_id, EXCLUDED_ITEM_RE, existing, limits),
        ]
        for f in concurrent.futures.as_completed(futs):
            its, lgs = f.result()
            incoming.extend(its)
            logs.extend(lgs)

    if events:
        logs.extend(alerts.discover(events, http_get, project_sources.unpack, dt.datetime.now(project_sources.CN).date()))

    max_keep = int(cfg.get("app", {}).get("max_items_keep", 600))
    merged, added = merge_items([x for x in existing if not _bid_noise(x)],
                                [x for x in incoming if not _bid_noise(x)], max_keep=max_keep,
                                excluded_dois=excluded_paper_dois(cfg))
    enrich_project_items(merged, max_items=36, limits=limits)
    update_bid_reviews(merged)

    # 若启用了大模型，自动对最新未精读的若干条目生成五维结构化总结
    ai_done = 0
    ai_errors = []
    if do_ai and llm_is_ready(cfg):
        limit = int(cfg.get("app", {}).get("auto_ai_limit_per_run", 8))
        candidates = [x for x in merged if (x.get("ai") or {}).get("model") in (None, "", "自动中文编译", "HuggingFace Daily") and (x.get("full_text") or x.get("sum"))]
        for it in candidates[:limit]:
            try:
                it["ai"] = summarize_item_with_llm(it, cfg)
                if it["ai"].get("tldr"):
                    it["sum"] = it["ai"]["tldr"]
                it["updated"] = int(dt.datetime.now().timestamp() * 1000)
                ai_done += 1
            except Exception as e:
                ai_errors.append(f"{it.get('title', '')[:30]}: {type(e).__name__}")
                break

    # 翻译不完整的条目下次可重试。对新旧记录执行相同的离线清理。
    need_zh = [x for x in merged if needs_zh(x)]
    if need_zh:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            for item, ai in zip(need_zh, ex.map(_build_local_zh_summary, need_zh)):
                item["ai"] = ai
    for item in merged:
        ai = item["ai"] = normalize_reader_ai(item)
        if item.get("full_text"):
            item["full_text"] = clean_reader_text(item["full_text"])
        summary = _reader_field(item.get("sum"))
        if not summary or summary.endswith(("…", "...", "，", "；", "、")) or summary in (_BODY_PENDING, _CITATION_ONLY):
            summary = ai["tldr"]
        item["sum"] = summary

    briefing = build_executive_briefing(merged, cfg, use_llm=bool(do_ai and llm_is_ready(cfg)))
    daily_summary = build_daily_summary_paragraphs(merged, cfg, briefing=briefing)
    weekly_archive = build_weekly_archive(merged)
    push_results = push_daily_digest(merged, cfg, force=do_push) if (do_push or (cfg.get("push") or {}).get("enabled")) else []

    meta = {
        "last_fetch": dt.datetime.now().isoformat(timespec="seconds"),
        "project_fetch": dt.datetime.now(project_sources.CN).isoformat(timespec="seconds"),
        "total_items": len(merged),
        "new_items": added,
        "ai_summarized": ai_done,
        "zh_translated": len(need_zh),
        "ai_errors": ai_errors,
        "llm_ready": llm_is_ready(cfg),
        "briefing": briefing,
        "daily_summary": daily_summary,
        "weekly_archive": weekly_archive,
        "sources": logs,
        "rate_limits": limits.report(),
        "push_results": [{"channel": r["channel"], "ok": r["ok"]} for r in push_results],
    }
    with lock:
        if data_lock is not None:
            latest = load_items()
            if latest != existing:
                merged = _merge_during_refresh(existing, merged, latest)
                update_bid_reviews(merged)
                meta["total_items"] = len(merged)
                # 仅在并发编辑改变内容或条目集合时重算本地简报，无网络调用。
                def report_fields(rows):
                    return {x["id"]: (x.get("title"), x.get("sum"), x.get("date"), x.get("col"), x.get("ai"))
                            for x in rows}

                if report_fields(existing) != report_fields(latest):
                    meta["briefing"] = build_executive_briefing(merged, cfg, use_llm=False)
                    meta["daily_summary"] = build_daily_summary_paragraphs(merged, cfg, briefing=meta["briefing"])
                    meta["weekly_archive"] = build_weekly_archive(merged)
            last_sync = load_meta().get("last_sync")
            if last_sync:
                meta["last_sync"] = last_sync
            cfg = load_config()
        save_all_data(merged, meta, cfg, events=events or None)
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="AI + 微流控 信息咨询台每日抓取与推送引擎")
    parser.add_argument("--no-ai", action="store_true", help="跳过自动 AI 精读")
    parser.add_argument("--push", action="store_true", help="强制执行多渠道推送（飞书/企业微信/邮件）")
    parser.add_argument("--opml-only", action="store_true", help="仅重新生成 OPML 文件")
    args = parser.parse_args()

    cfg = load_config()
    if args.opml_only:
        save_opml(cfg)
        print(f"已生成 OPML: {OPML_PATH}")
        return

    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] 开始抓取多源文献与热点资讯...")
    meta = run_fetch_pipeline(cfg, do_ai=not args.no_ai, do_push=args.push)
    print(f"抓取完成：总计 {meta['total_items']} 条（本次新增 {meta['new_items']} 条，AI 精读 {meta['ai_summarized']} 条）")
    for host, stats in meta["rate_limits"].items():
        print(f"  [来源] {host} 请求 {stats['requests']}，HTTP 429 共 {stats['http_429']} 次，"
              f"重试 {stats['retries']}，恢复 {stats['recovered']}，跳过 {stats['skipped']}，"
              f"{stats['stopped'] or '本轮未暂停'}")
    for lg in meta["sources"]:
        if lg["status"] == "ok":
            print(f"  ✓ {lg['source']}: {lg['count']} 条")
        else:
            print(f"  ✗ {lg['source']}: {lg.get('error')}")
    for pr in meta.get("push_results") or []:
        print(f"  [推送] {pr['channel']}: {'成功' if pr['ok'] else '失败'} - {pr['resp']}")


if __name__ == "__main__":
    main()
