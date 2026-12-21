"""公开招采、采购意向与会议日程。所有招采日期按北京时间解释。"""
import datetime as dt
import gzip
import html
import http.client
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from itertools import zip_longest
from urllib.parse import urljoin

DATE = re.compile(r'(20\d\d)\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})\s*日?(?:\s*(上午|下午)?\s*(\d{1,2})\s*[:：点时]\s*(\d{1,2})\s*分?(?:\s*\d{1,2}\s*秒)?)?')
BID = re.compile(r'(?:提交投标文件|投标文件(?:提交|递交)?|响应文件(?:提交|递交)?|递交响应文件|提交响应文件|投标|报价|响应|递交)(?:的)?\s*截止(?:时间|日期)?')
BID_CLAUSE = re.compile(r'并于\s*' + DATE.pattern + r'\s*(?:[（(]北京时间[）)])?\s*前\s*(?:提交|递交)(?:投标|响应)文件')
FILES = re.compile(r'(?:(?:获取|领取|申领|购买|下载|发售)(?:招标|采购|询价|磋商|谈判)?文件|(?:招标|采购|磋商)文件(?:获取|领取|申领|购买|下载|发售)|报名)(?:的)?(?:截止时间|截止日期|时间|期限|截止)')
SEP = r'[\s：:，,、为自从起至到（()）]*'

def stamp(m):
    y, month, day, period, hour, minute = m.groups()
    try:
        value = dt.date(int(y), int(month), int(day)).isoformat()
        if hour:
            h = int(hour)
            if period == '下午' and h < 12:
                h += 12
            value += ' ' + dt.time(h, int(minute)).strftime('%H:%M')
        return value
    except ValueError:
        return ''

def bid_dates(text):
    result = {}
    for label, key in ((BID, 'deadline'), (FILES, 'fileEnd')):
        for tag in label.finditer(text):
            tail = text[tag.end():tag.end()+115]
            if key == 'deadline':
                tail = re.sub(r'^(?:（投标截止时间，下同）)?(?:[、，,及和]?开标时间(?:和地点)?)?', '', tail)
            tail = re.sub(r'^'+SEP, '', tail)
            m = DATE.match(tail)
            if not m or not stamp(m):
                continue
            if key == 'fileEnd' and '截止' not in tag[0]:
                end = re.match(r'\s*(?:至|到|—+|~|～|-)\s*', tail[m.end():])
                if not end:
                    continue
                n = DATE.match(tail, m.end()+end.end())
                if not n or not stamp(n) or stamp(n) < stamp(m):
                    continue
                result['fileStart'] = stamp(m)
                m = n
            result[key] = stamp(m)
            break
    if 'deadline' not in result:
        mc = BID_CLAUSE.search(text)
        if mc and stamp(mc):
            result['deadline'] = stamp(mc)
    return result

BASE = 'https://www.chnenergybidding.com.cn/bidweb/001/'
ENERGY_CHANNELS = ('001001', '001002', '001003')
ENERGY = BASE + '001002/moreinfo.html'
MOF_RE = r'金属有机[骨框]架|UiO-66|ZIF-8|MIL-53|MIL-101|HKUST-1|(?<![a-z0-9./_-])MOFs?(?![a-z0-9]|\.gov)'
CAP_AGENT = r'全氟己酮|FK-5-1-12|灭火微胶?囊|灭火贴片'
CAP_SCENE = r'储能(?!学校)|锂电|电池包|配电柜'
CAP_FIRE = r'消防|灭火|火灾防控|热失控'
CAP_RE = rf'{CAP_AGENT}|(?:{CAP_SCENE}).{{0,40}}(?:{CAP_FIRE})|(?:{CAP_FIRE}).{{0,40}}(?:{CAP_SCENE})'
GAS_FIRE = re.compile(r'气体(?:自动)?灭火|自动灭火装置|七氟丙烷')
GAS_WORK = re.compile(
    r'(?:气瓶|钢瓶|瓶组|灭火剂|储瓶|七氟丙烷).{0,16}(?:检测|检验|充装|充填|年检|补充加压)'
    r'|(?:检测|检验|充装|充填).{0,10}(?:气瓶|钢瓶|瓶组|储瓶)'
    r'|气体(?:自动)?灭火.{0,30}(?:施工工程|改造工程|管网(?:施工|改造)|检测更新)'
    r'|(?:办公楼|大楼|银行|医院|图书馆).{0,30}(?:气体灭火|钢瓶|气瓶|管网).{0,16}(?:施工|改造|工程)'
)
TOPICS = {
    'cap': CAP_RE,
    'mof': MOF_RE + r'|碳捕集|CCUS|二氧化碳捕集|多孔.{0,10}(?:材料|吸附|矿物|框架)|气体吸附|比表面积|微孔分析|吸附分析仪|分子筛',
    'ps': r'聚苯乙烯微球|(?<![A-Za-z])PS\s*微球|导电粒子|导电微球|导电金球|各向异性导电膜',
    'silica': r'球形硅微粉|二氧化硅微球|硅球|硅胶微球|纳米粒度',
    'beads': r'单分散微球|微球制备|微球制造|色谱填料|纳米粒度',
}

CORE_TITLE_KEEP = re.compile(
    r'微流控|微液滴|器官芯片|微通道|微反应|金属有机[骨框]架|UiO-66|ZIF-8|' + CAP_AGENT +
    r'|球形硅微粉|二氧化硅微球|聚苯乙烯微球|导电微球|单分散微球|纳米粒度|比表面积|气体吸附|吸附分析|碳捕集|CCUS|多孔.{0,8}材料',
    re.I,
)
NOISE_BID_RE = re.compile(
    r'(?:医院|卫生院|妇幼保健|疾控中心|血站|卫生健康|中医院|公共卫生医学中心).{0,28}(?:重症医学科|手术室|检验科|临床检验|放射科|病理科|康复|急诊|超声|医疗设备|诊疗设备|病床|监护仪|耗材|药品|体检)'
    r'|环卫车辆|垃圾清运|森林防灭火|园林绿化|档案馆|物业服务|食堂|校服|储能学校|采摘园|日光温室|特种防护服|消防系列工作服|实训平台|虚实结合|仿真实训|救援支队|消防车|消防服装|路径及项目谋划|政策研究'
)


def _gas_noise(evidence):
    return bool(GAS_WORK.search(evidence) or (GAS_FIRE.search(evidence) and not re.search(CAP_RE, evidence, re.I)))


def is_bid_noise(title, snippet=''):
    """气体灭火须有具体应用证据。其他研发设备不因正文提到通用消防要求被移除。"""
    t = title or ''
    evidence = t + ' ' + (snippet or '')[:4000]
    if GAS_WORK.search(t) or ((GAS_FIRE.search(t) or not CORE_TITLE_KEEP.search(t)) and _gas_noise(evidence)):
        return True
    if CORE_TITLE_KEEP.search(t):
        return False
    return bool(NOISE_BID_RE.search(t + ' ' + (snippet or '')[:240]))


def bid_topics(defaults, title, text):
    # “储能”检索会返回通用测试设备，旧标签也可能来自宽词。消防方向只认本次公告证据。
    topics = [topic for topic in defaults if topic != 'cap']
    evidence = title + ' ' + text
    for topic, pattern in TOPICS.items():
        if topic == 'cap' and _gas_noise(evidence):
            continue
        if topic not in topics and re.search(pattern, evidence, re.I):
            topics.append(topic)
    return topics


def is_bid_result(title, url=''):
    return bool(re.search(r'中标|中选|成交|结果(?:更正)?(?:公告|公示)|合同公告|终止|流标|废标|撤销|失败公告|取消', title or '')
                or re.search(r'/(?:zbgg|cjgg|fbgg|htgg)/', url or '', re.I))


def is_bid_change(title, url=''):
    return bool(re.search(r'更正|延期|变更|澄清|补充公告|暂停', title or '') or '/gzgg/' in (url or '').lower())


def decode_page(raw, decode):
    if isinstance(raw, str):
        return raw
    if raw.startswith(b'\x1f\x8b'):
        raw = gzip.decompress(raw)
    try:
        return raw.decode('utf-8-sig') if decode is str else decode(raw)
    except UnicodeDecodeError:
        return raw.decode('gb18030', errors='replace')


def plain(raw):
    s = re.sub(r'<(script|style)\b.*?</\1>', ' ', raw, flags=re.S|re.I)
    return ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', s)).split())


# 招采联系段常在长文末尾。只从当前公告取有明确标签的段落，不追访其他链接。
_CONTACT_START = re.compile(
    r'以下方式联系|(?:采购人|招标人|采购代理机构|招标代理机构)信息'
    r'|(?:招标人|采购人|采购单位|采购代理机构|招标代理机构)\s*[：:]'
    r'|项目联系方式|项目联系电话|采购单位联系方式|(?:项目|技术)?联系人\s*[：:]'
)
_CONTACT_END = re.compile(
    r'相关附件|附件[：:\d]|同级政府采购|监督部门|监督投诉|监督电话|投诉电话|举报电话|廉政监督|纪检|质疑电话|质疑联系人|质疑联系方式|'
    r'开户银行|开户行|(?:银行)?账[号户]|投标保证金|统一社会信用代码|身份证|'
    r'下一篇|上一篇|网站地图|主办单位|版权所有|技术支持|网站维护|服务热线|备案号|Copyright', re.I)
_CONTACT_VALUE = re.compile(
    r'(?:联系方式|联系电话|电话|电子邮[箱件]|电子信箱|邮箱|联系人)(?:[（(]询问[）)])?'
    r'[：:\s]+[^。；;\n]{0,65}?(?:(?<!\d)(?:\d{3,4}-\d{4}-\d{4}|\d{7,11})(?!\d)'
    r'(?:\s*(?:转|[*#/-]|、)\s*\d{1,11}(?!\d))*|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,})')


def bid_contact_block(text):
    """保留公告原有的角色和号码对应顺序，排除页脚、支付和监督信息。"""
    for label in ('招标人', '采购人', '联系人', '电话', '地址', '名称', '电子邮箱', '招标代理机构', '采购代理机构'):
        text = re.sub(r'[ \t　]*'.join(label), label, text)
    for start in _CONTACT_START.finditer(text):
        if re.search(r'(?:质疑|投诉|监督|举报|网站)\s*$', text[max(0, start.start()-8):start.start()]):
            continue
        part = _CONTACT_END.split(text[start.start():start.start()+1100], 1)[0]
        matches = list(_CONTACT_VALUE.finditer(part))
        if matches:
            return part[:matches[-1].end()].strip()
    return ''


def bid_excerpt(text, limit, *, source=None):
    """在原字数上限内为联系段留位，不额外写入列表字段。"""
    head = text[:limit]
    if source is None and len(text) <= limit:
        return head
    block = bid_contact_block(source if source is not None else text)
    if not block or ''.join(block.split()) in ''.join(head.split()):
        return head
    if block in text:
        head = head[:text.index(block)]
    gap = '\n\n…\n\n' if len(text) > limit else '\n\n'
    return (head[:limit-len(block)-len(gap)].rstrip() + gap + block).strip()


def energy_links(page, ch='001002'):
    links = {}
    pat = r'<a\b[^>]*href=["\x27](/bidweb/001/' + re.escape(ch) + r'/\d+/\d{8}/[\w-]+\.html)["\x27][^>]*>(.*?)</a>'
    for path, body in re.findall(pat, page, re.S|re.I):
        title = plain(body)
        if len(title) >= 8 and re.search(r'招标|采购|预审|询价|竞价', title):
            links[urljoin('https://www.chnenergybidding.com.cn', path)] = title
    return links

def energy(get, decode, today, excluded, previous=()):
    links, hits, errors = {}, [], 0
    for ch in ENERGY_CHANNELS:
        ch_base = BASE + ch + '/'
        pages = [ch_base + 'moreinfo.html'] + [ch_base + str(i) + '.html' for i in range(2, 6 if ch == '001002' else 4)]
        ch_got = 0
        for u in pages:
            try:
                page = energy_links(decode_page(get(u, timeout=10), decode), ch)
                if not page:
                    if ch_got == 0 and ch == '001002':
                        raise ValueError()
                    break
                links.update(page)
                ch_got += len(page)
            except Exception:
                errors += 1
                if ch_got == 0:
                    break
    broad_re = r'储能电站|电化学储能|储能系统|碳捕集|CCUS|全氟己酮|吸附|分子筛'
    candidates = [(u, t) for u, t in links.items()
                  if (GAS_FIRE.search(t) and not GAS_WORK.search(t))
                  or (not is_bid_noise(t) and (any(re.search(p, t, re.I) for p in TOPICS.values()) or re.search(broad_re, t, re.I)))]
    candidates.sort(key=lambda x: not any(re.search(p, x[1], re.I) for p in TOPICS.values()))
    # 列表翻页后仍需复查近期项目，避免领标期限内失去跟踪。
    watch = {it['url']: it['title'] for it in previous
             if re.fullmatch(re.escape(BASE) + r'00100[123]/\d+/\d{8}/[\w-]+\.html', it.get('url') or '')
             and (it.get('project') or {}).get('checked')
             and ((it['project'].get('deadline') or '9999')[:10] >= today.isoformat())}
    for u, t in dict(candidates[:12] + list(watch.items())[:12]).items():
        try:
            day = dt.datetime.strptime(u.split('/')[-2], '%Y%m%d').date()
        except ValueError:
            continue
        if not 0 <= (today - day).days <= 35 or excluded.search(t) or (is_bid_noise(t) and not GAS_FIRE.search(t)):
            continue
        try:
            text = plain(decode_page(get(u, timeout=10), decode))
            if excluded.search(text):
                continue
            if '招标范围' not in text and '采购范围' not in text:
                errors += 1
                continue
            anchor = '招标范围' if '招标范围' in text else '采购范围'
            scope = re.split(r'投标人资格|资格要求|业绩要求', text.split(anchor, 1)[1])[0][:4000]
            topics = bid_topics([], t, scope)
            if not topics or is_bid_noise(t, scope):
                continue
            meta = bid_dates(text)
            start = re.search(r'购买时间[：:\s]*(20\d\d-\d\d-\d\d \d\d:\d\d)', text)
            if start:
                meta['fileStart'] = start[1]
            if meta.get('deadline', '9999')[:10] < today.isoformat():
                continue
            num = re.search(r'(?:招标|采购)编号[：:为\s]+([A-Za-z0-9_-]{6,})', text)
            if num:
                meta['number'] = num[1]
            if re.search(r'变更公告\s*(?!\s*暂无)[^\s]|终止公告\s*[\d【]', text[:340]):
                meta['inlineChange'] = True
            is_pre = '/001001/' in u or '资格预审' in t
            origin = '央企资格预审/预告' if is_pre else '央企公开招标'
            meta.update(topics=topics, primary=u, checked=today.isoformat())
            # 该来源已核验，后续不会再补抓详情。正文包只补公开联系段。
            meta['_body'] = bid_contact_block(text) or bid_summary(meta)
            hits.append(((day.isoformat(), t, '国能 e 招', u, 'bid', origin), meta))
        except Exception:
            errors += 1
    log = dict(source='项目追踪 · 国能 e 招', url=ENERGY, scanned=len(links),
               count=len(hits), status='ok', failed=errors)
    if errors:
        log['status'] = 'warn' if links else 'error'
        log['error'] = f'{errors} 次列表或详情获取失败，已保留有效结果' if links else '未能获取有效公告列表'
    return hits, log


def plan_month(text):
    m = re.search(r'预计采购(?:时间|月份)(?:\s*[（(]填写到月[)）])?[：:\s]*(20\d\d)\s*[年/.-]\s*(\d{1,2})(?!\d)', text)
    return f'{m[1]}-{int(m[2]):02d}' if m and 1 <= int(m[2]) <= 12 else ''


# 同一次匹配限定表头单位、金额和行内单位，避免从其他采购行借用单位。
AMOUNT_RE = re.compile(
    r'(?P<label>预算总?金额|总预算金额|采购预算(?:金额)?|最高(?:投标)?限价|报价总额不得超过|总?(?:中标(?:[（(]成交[）)])?|成交)总?金额|(?:中标|成交)价格)'
    r'(?:\s*[（(]如有[）)])?[：:\s为]*'
    r'(?:[（(]?\s*(?:人民币[：:，,\s]*)?(?P<head>亿元|万元|元)\s*[）)]?)?'
    r'[：:\s｜|]*(?P<currency>[（(]?人民币[）)]?|[￥¥])?[：:\s￥¥]*'
    r'(?P<value>\d+(?:[,，]\d{3})*(?:\.\d+)?)(?![\d.]|[,，]\d|\s*(?:年|月|日|个|套|项|台|/\d))'
    r'(?:\s*[（(]?\s*(?P<tail>[万亿]\s*(?:元|人民币)|元)\s*[）)]?)?'
)


def bid_amount(text, is_result=False):
    """优先取结果总额或正文预算，避免误用代理费阶梯、分项金额和更正前的预算。"""
    choices = []
    body_start = text.find('一、项目基本情况')
    revision = re.compile(r'(?:更正|变更|调整|修改)(前|后)|现(?:更正|变更|调整)为')
    for m in AMOUNT_RE.finditer(text):
        lead = text[max(0, m.start() - 80):m.start()]
        if re.search(r'原(?:公告(?:中|的|中的)?)?[：:\s]*$', lead):
            continue
        changes = list(revision.finditer(lead))
        if changes and changes[-1][1] == '前':
            continue
        label = m['label']
        award = '中标' in label or '成交' in label
        if award != is_result:
            continue
        if re.match(r'\s*(?:[（(]含[)）])?\s*(?:以下|以上|以内|部分|[%％]|[-~～至]\s*\d)', text[m.end():]):
            continue
        # 未识别的量级或数字被标签拆开时，不能把前半段当作人民币元。
        if not m['tail'] and re.match(r'\s*(?:[万亿千百]|\d{1,3}\b)', text[m.end():]):
            continue
        unit = m['tail'][0] + '元' if m['tail'] and m['tail'] != '元' else m['tail']
        if unit and m['head'] and unit != m['head']:
            continue
        unit = unit or m['head'] or ('元' if m['currency'] else '')
        if not unit:
            continue
        if award:
            prefix = '成交' if '中标' not in label else '中标'
            rank = 0 if '总' in label else 1
        elif '预算' in label:
            prefix = '预算'
            rank = 0 if '总' in label else (1 if m.start() >= body_start else 2)
        else:
            prefix, rank = '最高限价', 3
        # 明示的修订值优先于公告概要中沿用的旧预算。
        choices.append(((not changes, rank), f"{prefix} {m['value']} {unit}"))
    return min(choices, key=lambda pair: pair[0])[1] if choices else ''


def intention_fields(content, title=''):
    """横表按行配对列名和金额、月份。多项目无唯一匹配时，不借用首行预算或月份。"""
    records = []
    header = None
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr\s*>', content, re.I | re.S):
        cells = [plain(c) for c in re.findall(r'<t[dh]\b[^>]*>(.*?)</t[dh]\s*>', row, re.I | re.S)]
        if not cells:
            continue
        labels = [re.sub(r'\s+', '', c) for c in cells]
        if (not any(re.match(r'[￥¥0-9]', c) for c in cells)
                and any(c.startswith('预计采购') and not plan_month(c) for c in labels)
                and any('预算金额' in c or '采购预算' in c for c in labels)):
            header = labels
            continue
        if not header or len(cells) != len(header):
            continue
        fields = list(zip(header, cells))
        name = next((v for k, v in fields if '项目名称' in k or '标的名称' in k), '')
        data = '；'.join(k + '：' + v for k, v in fields if k.startswith(('预计采购', '预算金额', '采购预算')))
        month, amount = plan_month(data), bid_amount(data)
        if (name or month or amount) and not re.match(r'^(?:合计|总计)', name or cells[0]):
            records.append((name, month, amount))
    if header:
        chosen = [rec for rec in records if rec[0] and rec[0] in title] or records
        return chosen[0][1:] if len(chosen) == 1 else ('', '')
    # 对纵表和段落保留行边界，空预算行不能将下一行序号或年月识别成金额。
    text = plain(re.sub(r'</(?:tr|p)\s*>', '；', content, flags=re.I))
    sections = re.split(r'采购项目名称[：:\s]+', text)
    if len(sections) > 2:
        relevant = [part for part in sections[1:] if part.split('；')[0].strip() in title]
        if len(relevant) != 1:
            return '', ''
        text = relevant[0]
    elif len(re.findall(r'预计采购(?:时间|月份)', text)) > 1:
        # 纯文本失去表格的行列边界，不能把不同采购意向拼为一条。
        return '', ''
    return plan_month(text), bid_amount(text)


def bid_number(text):
    m = re.search(r'(?:(?:项目(?:代理)?|招标)编号为?|(?:采购项目[，,]\s*|现进行)编号为)[：:\s]+'
                  r'([A-Za-z0-9\[\]/_-]{5,}(?:[（(](?:第\d+次|[A-Za-z0-9/_-]+)[）)])?|[\u4e00-\u9fff]{1,8}第\d+号)', text)
    return m[1] if m else ''


def bid_buyer(text):
    """仅取机构名称，网页表格展平时不把地址、联系人等相邻字段写进索引。"""
    m = re.search(r'(?:采购人(?:信息)?|采购单位|招标人)(?:[：:\s]*名\s*称)?[：:\s]+'
                  r'([^\s；;，,。:：]{2,64})', text)
    if not m:
        return ''
    name = re.split(r'(?:采购单位)?(?:地址|联系人|联系方式|联系电话|电话|邮箱)|代理机构|项目联系人', m[1])[0]
    return name if len(name) >= 2 and not re.search(r'@|\d{7}', name) else ''


def bid_supplier(text):
    # 先取明示字段，再识别已知的中标表表头，不能将下一列“供应商地址”当成公司名。
    names = re.findall(r'供应商名称\s*[：:]\s*(?!(?:中标|成交)?供应商地址)([^\s；;，,。]{3,64})', text)
    if not names:
        names = re.findall(
            r'供应商名称\s+供应商地址\s+(?:统一社会信用代码\s+企业办公电话\s+)?'
            r'中标(?:（成交）)?金额(?:\(万元\))?\s+(?:(?:评审总?得分|评审报价)\s+)?(?:\d+\s+)?'
            r'([^\s；;，,。]{2,60}公司)(?=\s)', text)
    if not names:
        # 部分结果表按「金额、名称、地址」排列，只接收表头后的明确成交行。
        names = re.findall(
            r'(?:中标|成交)供应商名称\s+(?:中标|成交)供应商地址\s+(?:评审总?得分\s+)?'
            r'\d+\s+总价[：:]\s*[\d,，.]+\s*[（(]元[）)]\s+([^\s；;，,。]{2,60}公司)(?=\s|$)', text)
    if not names:
        names = re.findall(r'(?:确定|确认)([\u4e00-\u9fffA-Za-z0-9（）()·]{2,58}公司)为(?:成交|中标)单位', text)
    return '、'.join(dict.fromkeys(names))


def bid_summary(meta):
    fields = [('buyer', '采购单位：'), ('amount', ''), ('fileEnd', '领标截止：'),
              ('deadline', '投标/响应截止：'), ('supplier', '成交供应商：')]
    parts = [label + meta[key] for key, label in fields if meta.get(key)]
    return ' ｜ '.join(parts) + '。' if parts else ''


CCGP_SEARCH = 'http://search.ccgp.gov.cn/bxsearch'
CCGP_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9',
}
# 在官方检索中单列设备名称。仅搜“微流控”会漏掉以装置命名的采购。
EQUIPMENT_SEARCHES = (
    ('微液滴', r'微液滴'),
    ('器官芯片', r'器官芯片'),
    ('微通道', r'微通道(?:玻璃)?反应(?:器|系统|装置|平台)'),
    ('微反应器', r'微反应器'),
    ('微反实验装置', r'微反实验装置'),
    ('微全流控', r'微全流控'),
)

# (关键词, 检索范围 1=标题 2=全文, 页数, 默认赛道, 关联证据)
CCGP_KEYWORDS = [
    ('全氟己酮', 2, 1, ['cap'], CAP_RE),
    ('气体灭火', 1, 1, ['cap'], CAP_RE),
    ('储能', 1, 1, ['cap'], CAP_RE),
    ('金属有机框架', 2, 1, ['mof'], MOF_RE),
    ('多孔', 1, 1, ['mof'], r'多孔.{0,12}(?:材料|吸附|矿物|框架|碳|分离|制备)'),
    ('吸附', 1, 1, ['mof'], r'气体吸附|吸附分析|吸附材料|吸附仪|比表面积|碳捕集|微孔'),
    ('比表面积', 2, 1, ['mof'], r'比表面积|孔隙度|微孔分析|气体吸附|\bBET\b|' + MOF_RE),
    ('碳捕集', 2, 1, ['mof'], r'碳捕集|CCUS|二氧化碳捕集|吸附.{0,10}二氧化碳'),
    ('微流控', 1, 1, ['equip'], r'微流控|微液滴|器官芯片|微通道|微反应'),
    *((kw, 1, 1, ['equip'], pattern) for kw, pattern in EQUIPMENT_SEARCHES),
    ('微球', 1, 1, ['beads'], r'微球|单分散|微胶囊|球形硅|导电粒子|色谱填料'),
    ('纳米粒度仪', 1, 1, ['silica', 'beads'], r'纳米粒度|微球|二氧化硅|Zeta|粒径'),
]

class _ThrottledPage(ValueError):
    """政采站点以正常状态码返回访问频率提示页。"""


class _VerificationPage(ValueError):
    """政采网站要求人工验证或限制访问。"""


class _IncompleteSearchPage(ValueError):
    """检索页没有可解析的列表，也没有明确的零结果信息。"""


def _retryable_search(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (502, 504) and not (exc.headers or {}).get('Retry-After')
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, (TimeoutError, ConnectionError, http.client.IncompleteRead,
                               _IncompleteSearchPage))


class _SourceRun:
    """区分有效空列表和无效响应。列表与详情共用本轮的连续失败次数。"""
    def __init__(self, source, url):
        self.source = source
        self.url = url
        self.scanned = self.failed = self.streak = 0
        self.retried = self.recovered = 0

    def success(self, rows=0):
        self.scanned += rows
        self.streak = 0

    def failure(self, exc):
        self.reason = _fetch_error(exc, '政采')
        self.failed += 1
        self.streak += 1
        return self.streak >= 2

    def finish(self, hits):
        log = dict(source=self.source, url=self.url, scanned=self.scanned,
                   count=len(hits), failed=self.failed, status='ok')
        if self.retried:
            log.update(retried=self.retried, recovered=self.recovered)
        if self.failed:
            log['status'] = 'warn'
            note = ('连续 2 次无有效响应，本轮已熔断，请检查海外IP访问限制或网络状态'
                    if self.streak >= 2 else '部分检索或详情未能获取')
            log['error'] = f'{note}（{self.reason}）'
        return hits, log


def _search_candidate(title, snippet, must_pat):
    # 无场景的气体灭火标题仅作为待核候选，入库前必须用详情确认场景。
    if must_pat == CAP_RE and GAS_FIRE.search(title):
        return not GAS_WORK.search(title + ' ' + snippet)
    return not is_bid_noise(title, snippet) and re.search(must_pat, title + ' ' + snippet, re.I)


CCGP_LINK = re.compile(
    r'https?://(?:[a-z0-9-]+\.)*ccgp\.gov\.cn/cggg/(?:[\w-]+/)*[\w-]+\.html?', re.I)


def ccgp_url(it):
    primary = (it.get('project') or {}).get('primary')
    return next((u for u in (primary, it.get('url')) if ccgp_key(u)), '')


def ccgp_key(url):
    """将同一公告的 HTTP 与 HTTPS 链接归一化，非政采详情链接返回空字符串。"""
    if not isinstance(url, str) or not CCGP_LINK.fullmatch(url):
        return ''
    return url.split('://', 1)[1].lower()


CCGP_DAYS = 25


def _ccgp_watch(previous, today, excluded):
    watch = {}
    for it in previous:
        p = it.get('project') or {}
        title, link = it.get('title') or '', ccgp_url(it)
        if (p.get('kind', 'bid') != 'bid' or p.get('closedByNotice') or not title or not link
                or is_bid_result(title, link) or is_bid_change(title, link)
                or p.get('planMonth') or '采购意向' in title or excluded.search(title)):
            continue
        try:
            if p.get('deadline'):
                if dt.date.fromisoformat(p['deadline'][:10]) < today:
                    continue
            elif not 0 <= (today - dt.date.fromisoformat(it.get('date') or '')).days <= CCGP_DAYS:
                continue
        except (TypeError, ValueError):
            continue
        watch.setdefault(ccgp_key(link), it)
    # 同日核验的链接按天轮换，优先复查最久未核验的公告。
    rows = list(watch.values())
    offset = today.toordinal() % max(1, len(rows))
    rows = rows[offset:] + rows[:offset]
    # 老版本曾收录过无匹配方向的宽词公告，先复核有赛道的项目。
    def priority(it):
        project = it.get('project') or {}
        return project.get('topics') == [], project.get('checked') or ''
    return sorted(rows, key=priority)[:6]


def _ccgp_get(get, decode, url, timeout=18):
    try:
        raw = get(url, timeout=timeout, headers=CCGP_HEADERS)
    except TypeError as exc:
        if 'headers' not in str(exc):
            raise
        raw = get(url, timeout=timeout)
    page = decode_page(raw, decode)
    if re.search(r'访问过于频繁|频繁访问[!！]', plain(page[:5000])):
        raise _ThrottledPage()
    return page


def _ccgp_blocks(page):
    # 部分列表在标题外还有容器。仅接受同一列表项内的正式公告链接。
    blocks = []
    for row in re.findall(r'<li\b[^>]*>(.*?)</li>', page, re.S | re.I):
        for anchor in re.finditer(r'<a\b[^>]*?\shref\s*=\s*["\x27]([^"\x27]+)["\x27][^>]*>(.*?)</a>', row, re.S | re.I):
            link = html.unescape(anchor[1]).strip()
            if link.startswith('//'):
                link = urljoin(CCGP_SEARCH, link)
            link = link.split('#', 1)[0].split('?', 1)[0]
            if CCGP_LINK.fullmatch(link) and plain(anchor[2]):
                blocks.append((link, anchor[2], row[anchor.end():]))
                break
    if not blocks:
        visible = plain(page)
        if re.search(r'(?:共找到|共计|共)\s*0\s*条|未找到相关公告', visible):
            return []
        # 正常的列表页也可能含有验证脚本，不能将脚本中的字样当成验证提示。
        if re.search(r'验证码|请求验证|访问受限|安全验证|拒绝访问|Access Denied|Captcha', visible, re.I):
            raise _VerificationPage()
        raise _IncompleteSearchPage()
    return blocks


def ccgp(get, decode, today, excluded, previous=(), sleep_fn=time.sleep):
    """按关键词检索中国政府采购网近 25 天公开招标/磋商/谈判及近期结果，过滤临床医疗噪声，自动解析领标与投标截止时间。"""
    start_s = (today - dt.timedelta(days=CCGP_DAYS)).strftime('%Y:%m:%d')
    end_s = today.strftime('%Y:%m:%d')
    previous = tuple(previous)
    known = {ccgp_key(ccgp_url(it)) for it in previous}
    batches = []
    hits = []
    run = _SourceRun('项目追踪 · 中国政府采购网检索', 'https://www.ccgp.gov.cn/')
    req_idx = 0
    # 零散的超时或残缺列表留到其他词查完后再补一次。拒绝访问和限流不补查。
    queue = deque((kw, mode, range(1, pages + 1), topics, pattern, False)
                  for kw, mode, pages, topics, pattern in CCGP_KEYWORDS)
    remaining = 2
    restricted = False
    while queue:
        kw, stype, pages, def_topics, must_pat, retry = queue.popleft()
        if retry and restricted:
            break
        candidates = {}
        for pg in pages:
            if req_idx > 0:
                sleep_fn(12 if retry else 2.6)
            if retry:
                run.retried += 1
                run.failed -= 1  # 同一页只计最终失败，不重复累计。
            req_idx += 1
            q_url = (
                f"{CCGP_SEARCH}?searchtype={stype}&page_index={pg}&bidSort=0&buyerName=&projectId="
                f"&pinMu=0&bidType=0&dbselect=bidx&kw={urllib.parse.quote(kw)}"
                f"&start_time={urllib.parse.quote(start_s)}&end_time={urllib.parse.quote(end_s)}&timeType=2"
            )
            try:
                html_s = _ccgp_get(get, decode, q_url, timeout=18)
                blocks = _ccgp_blocks(html_s)
                run.success(len(blocks))
                if retry:
                    run.recovered += 1
                # 先排除已收录及重复链接，旧公告只走独立复查配额。
                for lk, tt, rest in blocks:
                    key = ccgp_key(lk)
                    if key in known or key in candidates:
                        continue
                    title = re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])', '', plain(tt))
                    snippet = plain(rest)
                    if excluded.search(title + ' ' + snippet) or not _search_candidate(title, snippet, must_pat):
                        continue
                    candidates[key] = (lk, title, def_topics, is_bid_result(title, lk), None)
            except Exception as exc:
                if run.failure(exc):
                    return run.finish(hits)
                if isinstance(exc, (_ThrottledPage, _VerificationPage)) or getattr(exc, 'code', None) in (401, 403, 429):
                    restricted = True
                if not restricted and not retry and remaining and _retryable_search(exc):
                    queue.append((kw, stype, (pg,), def_topics, must_pat, True))
                    remaining -= 1
        # 每词先选 4 条。强相关原公告和更正可候补，不能提前占掉其他词的名额。
        ranked = sorted(candidates.values(), key=lambda row: row[3])
        batch = ranked[:4]
        known.update(ccgp_key(row[0]) for row in batch)
        for row in ranked[4:]:
            title = row[1]
            if not row[3] and (CORE_TITLE_KEEP.search(title) or
                               any(re.search(pattern, title) for _, pattern in EQUIPMENT_SEARCHES)):
                batch.append(row)
        batches.append(batch)

    # 按轮次合并，候补可能也在其他词的前 4 条内。结果公告只用剩余名额。
    fresh = {}
    for group in zip_longest(*batches):
        for row in group:
            if row:
                fresh.setdefault(ccgp_key(row[0]), row)
    selected = sorted(fresh.values(), key=lambda row: row[3])[:18]
    ordered = [row for row in selected if not row[3]]
    for it in _ccgp_watch(previous, today, excluded):
        ordered.append((ccgp_url(it), it['title'], (it.get('project') or {}).get('topics') or [], False, it))
    ordered.extend(row for row in selected if row[3])
    for lk, title, def_topics, is_res, original in ordered:
        if req_idx:
            sleep_fn(1.5)
        req_idx += 1
        m_day = re.search(r'/t(20\d\d)(\d\d)(\d\d)_', lk)
        day_iso = f"{m_day[1]}-{m_day[2]}-{m_day[3]}" if m_day else (original or {}).get('date') or today.isoformat()
        try:
            text = plain(_ccgp_get(get, decode, lk, timeout=18))
            if not re.search(r'项目编号|采购单位|投标|采购公告|采购人|预算金额|最高限价|中标|成交|响应文件|截止时间', text):
                raise ValueError('未识别到公告详情')
            meta = bid_dates(text) if not is_res else {}
            if original:
                # 复查只接受完整的截止信息，不用残缺页覆盖已知日期或精确时点。
                prior = original.get('project') or {}
                for field in ('deadline', 'fileEnd', 'fileStart'):
                    old = prior.get(field) or ''
                    current = meta.get(field) or ''
                    if old and (not current or (':' in old and ':' not in current)):
                        raise ValueError('复查未取得完整截止信息')
                if not meta.get('deadline'):
                    run.success()
                    continue
            run.success()
            if excluded.search(text) or is_bid_noise(title, text):
                continue
            fields = dict(number=bid_number(text), amount=bid_amount(text, is_res),
                          buyer=bid_buyer(text), supplier=bid_supplier(text) if is_res else '')
            meta.update({k: v for k, v in fields.items() if v})
            topics = bid_topics(def_topics, title, text[:3500])
            if not topics and not original:
                continue
            meta.update(topics=topics, primary=lk, checked=today.isoformat())
            meta['summary'] = bid_summary(meta)
            meta['_body'] = bid_excerpt(text, 4800)
            hits.append(((day_iso, title, '中国政府采购网', lk, 'bid', '中国政府采购网'), meta))
        except Exception as exc:
            if run.failure(exc):
                break
    return run.finish(hits)


ZCY_BASE = 'https://zfcg.czt.zj.gov.cn'
ZCY_KEYWORDS = [
    ('全氟己酮', ['cap'], CAP_RE),
    ('气体灭火', ['cap'], CAP_RE),
    ('储能', ['cap'], CAP_RE),
    ('金属有机框架', ['mof'], MOF_RE),
    ('吸附', ['mof'], r'气体吸附|吸附分析|吸附材料|吸附仪|比表面积|碳捕集|微孔'),
    ('比表面积', ['mof'], r'比表面积|孔隙度|微孔分析|气体吸附|\bBET\b'),
    ('微流控', ['equip'], r'微流控|微液滴|器官芯片|微通道|微反应'),
    *((kw, ['equip'], pattern) for kw, pattern in EQUIPMENT_SEARCHES),
    ('微球', ['beads'], r'微球|单分散|微胶囊|球形硅|导电粒子|色谱填料'),
]


def _zcy_http(url, payload=None, timeout=12):
    headers = {
        'User-Agent': CCGP_HEADERS['User-Agent'],
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9',
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json;charset=UTF-8'
    req = urllib.request.Request(url, data=data, headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(decode_page(resp.read(), bytes.decode))


def zcy_intentions(today, excluded, previous=(), http_fn=None, sleep_fn=time.sleep):
    """检索浙江政府采购网公开 API 近 75 天采购意向公示（提前 1–4 周备标），提取预计采购时间与预算。"""
    call = http_fn or _zcy_http
    cn_tz = dt.timezone(dt.timedelta(hours=8))
    cur_ym = today.strftime('%Y-%m')
    candidates = {}
    hits = []
    run = _SourceRun('项目追踪 · 政采云采购意向公示', ZCY_BASE)
    for idx, (kw, def_topics, must_pat) in enumerate(ZCY_KEYWORDS):
        if idx:
            sleep_fn(1.3)
        try:
            res = call(
                ZCY_BASE + '/portal/category',
                {'pageNo': 1, 'pageSize': 8, 'keyword': kw, 'categoryCode': '110-600268', 'isGov': True},
                12,
            )
            rows = res['result']['data']['data']
            if not isinstance(rows, list) or (rows and not any(
                    isinstance(r, dict) and r.get('articleId') and r.get('title') for r in rows)):
                raise ValueError('未识别到意向列表')
            run.success(len(rows))
            for row in rows:
                if not isinstance(row, dict):
                    continue
                aid = str(row.get('articleId') or '').strip()
                title = plain(str(row.get('title') or ''))
                if not aid or not title or excluded.search(title) or not _search_candidate(title, '', must_pat):
                    continue
                ts = row.get('publishDate')
                if not isinstance(ts, (int, float)):
                    continue
                try:
                    day = dt.datetime.fromtimestamp(ts / 1000.0, cn_tz).date()
                except (ValueError, OverflowError, OSError):
                    continue
                if not 0 <= (today - day).days <= 75:
                    continue
                if '采购意向' not in title:
                    title = '采购意向 · ' + title
                candidates.setdefault(aid, (day.isoformat(), title, def_topics))
        except Exception as exc:
            if run.failure(exc):
                return run.finish(hits)

    for i, (aid, (day_iso, title, def_topics)) in enumerate(list(candidates.items())[:10]):
        if i:
            sleep_fn(1.1)
        try:
            det = call(ZCY_BASE + '/portal/detail?articleId=' + urllib.parse.quote(aid), None, 12)
            dd = (det.get('result') or {}).get('data') or {}
            text = plain(dd.get('content') or '')
            if not re.search(r'采购单位|采购需求|预算金额|预计采购时间|采购意向', text):
                raise ValueError('未识别到采购意向详情')
            run.success()
            if excluded.search(text) or is_bid_noise(title, text):
                continue
            # 解析预计采购时间（如 2027年01月 / 2026年12月），已过期的往月意向不再当作待公告预警
            plan_ym, amount = intention_fields(dd['content'], title)
            if plan_ym and plan_ym < cur_ym:
                continue
            if not plan_ym and (today - dt.date.fromisoformat(day_iso)).days > 35:
                continue
            buyer = (dd.get('author') or '').strip()
            if not buyer:
                buyer = bid_buyer(text)
            topics = bid_topics(def_topics, title, text[:2500])
            if not topics:
                continue
            web_url = f"{ZCY_BASE}/site/detail?parentId=600007&articleId={urllib.parse.quote(aid)}"
            meta = dict(topics=topics, primary=web_url, checked=today.isoformat())
            if buyer:
                meta['buyer'] = buyer
            if amount:
                meta['amount'] = amount
            if plan_ym:
                meta['planMonth'] = plan_ym
                meta['credit'] = f"预计采购时间 {plan_ym}（提前备标意向）"
            parts = []
            if buyer:
                parts.append('采购单位：' + buyer)
            if amount:
                parts.append(amount)
            if plan_ym:
                parts.append('预计采购时间：' + plan_ym)
            if parts:
                meta['summary'] = ' ｜ '.join(parts) + '（采购意向公示，通常提前 1–4 周发布）。'
            meta['_body'] = bid_excerpt(text, 4500)
            hits.append(((day_iso, title, '浙江政采云 · 采购意向', web_url, 'bid', '政府采购意向公示'), meta))
        except Exception as exc:
            if run.failure(exc):
                break
    return run.finish(hits)


# 仅从系列会议自己的固定入口识别下一届，避免将同页新闻或往届日期当作新场次。
SERIES = {
    'ev_esie': ('储能国际峰会暨展览会','首都国际会展中心','ESIE 储能国际峰会暨展览会'),
    'ev_cies': ('储能大会','杭州洲际酒店','CIES 中国国际储能大会暨展览会'),
    'ev_bj_fire': ('消防技术与设备展览会','首钢国际会展中心','中国（北京）国际消防技术与设备展览会'),
    'ev_ctouch_film': ('薄膜与胶带展','深圳国际会展中心','深圳国际薄膜与胶带展'),
    'ev_ipb': ('粉体','上海世博展览馆','IPB 国际粉体、散料、流体加工展览会'),
    'ev_cibf': ('电池技术交流会','深圳国际会展中心','CIBF 国际电池技术交流会暨展览会'),
}
RANGE = re.compile(r'(20\d\d)年(\d{1,2})月(\d{1,2})日?(?:至|到|[-—~～])(?:(20\d\d)年)?(?:(\d{1,2})月)?(\d{1,2})日')


def _event_origin(url):
    # 诊断只显示来源站，不带用户信息、路径、查询参数或片段。
    if isinstance(url, str):
        try:
            parts = urllib.parse.urlsplit(url)
            if parts.scheme in ('http', 'https') and re.fullmatch(r'[a-z0-9.-]+', parts.hostname or ''):
                return f'{parts.scheme}://{parts.hostname}/'
        except ValueError:
            pass
    return ''


def _fetch_error(exc, site='会展'):
    # 只允许固定文案和数字状态码进入公开数据，异常原文可能包含完整请求信息。
    if isinstance(exc, _ThrottledPage):
        return '政采网站提示访问频繁'
    if isinstance(exc, _VerificationPage):
        return '政采网站要求验证或访问受限'
    if isinstance(exc, _IncompleteSearchPage):
        return '政采检索页没有可核验的列表或空结果提示'
    if isinstance(exc, urllib.error.HTTPError) and type(exc.code) is int and 100 <= exc.code <= 599:
        return 'HTTP 429 请求受限' if exc.code == 429 else f'HTTP {exc.code} {site}页面请求失败'
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return f'{site}页面内容不完整或格式异常'
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, TimeoutError):
        return f'{site}页面请求超时'
    if isinstance(reason, socket.gaierror):
        return f'{site}网站域名解析失败'
    if isinstance(reason, ssl.SSLError):
        return f'{site}页面 TLS 连接失败'
    return f'{site}页面网络请求失败'


def discover(events, get, decode, today):
    logs = []
    for key,(name,venue,label) in SERIES.items():
        series = [e for e in events if e['id'].startswith(key+'_')]
        if not series:
            continue
        last = max(series,key=lambda e:e['start_date'])
        log = dict(source='会议 · '+label, url=_event_origin(last.get('url')), count=0, status='ok')
        logs.append(log)
        try:
            raw = get(last['url'], timeout=10)
        except Exception as exc:
            log.update(status='error', error=_fetch_error(exc))
            continue
        try:
            text = re.sub(r'\s+', '', plain(decode_page(raw, decode))) if raw else ''
        except Exception:
            log.update(status='error', error='会展页面解压或解码失败')
            continue
        if not text:
            log.update(status='error', error='会展页面正文为空')
            continue
        missing = [field for field, marker in (('会展名称', name), ('场馆', venue)) if marker not in text]
        if missing:
            log.update(status='error', error='页面缺少' + '和'.join(missing) + '标识')
            continue
        try:
            matches = set()
            for m in RANGE.finditer(text):
                if venue not in text[max(0,m.start()-70):m.end()+70]:
                    continue
                y, mo, d = map(int, m.groups()[:3])
                end_mo = int(m[5] or mo)
                end_y = int(m[4]) if m[4] else y + (end_mo < mo)
                try:
                    start, finish = dt.date(y, mo, d), dt.date(end_y, end_mo, int(m[6]))
                except ValueError:
                    continue
                if 0 <= (start-today).days <= 550 and 0 <= (finish-start).days <= 9:
                    matches.add((start.isoformat(),finish.isoformat()))
            log['scanned'] = len(matches)
            if len(matches) != 1:
                log.update(status='warn', error='场馆附近未识别到有效会期' if not matches else '匹配到多个候选会期，未更新')
                continue
            begin,finish = matches.pop()
            if begin[:4] == last['start_date'][:4]:
                last['dateConflict'] = (begin,finish)!=(last['start_date'],last['end_date'])
                if last['dateConflict']:
                    log.update(status='warn', error='会期与已有记录冲突，保留原日期待核实')
                else:
                    last['checked']=today.isoformat()
            elif begin > last['end_date']:
                events.append(dict(id=key+'_'+begin[:4],name=begin[:4]+' 年 '+label,
                    start_date=begin,end_date=finish,city=venue,topics=last['topics'],
                    kind=last['kind'],priority=last['priority'],focus='查看主办方议程及参展商名单，提前预约交流。',
                    url=last['url'],source='主办方公开日程',checked=today.isoformat()))
                log['count']=1
        except Exception:
            log.update(status='error', error='会期解析或更新失败')
    for e in events:
        e['archived'] = e.get('end_date',e['start_date']) < today.isoformat()
    return logs
