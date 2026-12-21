"""中国政府采购网定向补抓。默认只预览，发布只基于远端快照，不读取本机业务数据。"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
import urllib.request

import alerts
import fetcher
import project_sources as projects


ORIGIN = 'https://github.com/zhiheyang518/microfluidics-hub.git'
OUTPUTS = {'data/' + name for name in ('items.json', 'items-index.json', 'items-bodies.json', 'items.js', 'meta.json')}
LABEL = '项目追踪 · 中国政府采购网定向补抓'
PRIVATE = re.compile(
    r'(?i)(?<![a-z0-9])(?:[a-z]:[\\/]|/(?:users|home)/[^/\s]+/|file://)'
    r'|(?:gh[pousr]_|github_pat_|sk-)[\w-]{20,}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
    r'|(?<!\d)\d{17}[\dX](?!\d)')
CONTACT = re.compile(r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}-\d{7,8})(?!\d)')
EQUIPMENT = re.compile(r'微流控|微反应(?:器|系统|装置|平台)|' +
                       '|'.join(pattern for _, pattern in alerts.EQUIPMENT_SEARCHES))


def check_public(value):
    text = json.dumps(value, ensure_ascii=False)
    normal = unicodedata.normalize('NFKC', html.unescape(urllib.parse.unquote(text)))
    normal = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), normal)
    normal = re.sub(r'[\u200b-\u200d\ufeff]', '', normal)
    for s in (text, normal):
        if fetcher.EXCLUDED_ITEM_RE.search(s) or PRIVATE.search(s):
            raise ValueError('公开数据检查失败')


def relevant(title, body):
    # 搜索摘要和默认赛道都不作为入库凭据。仅接受公告本身的设备、材料或消防场景证据。
    text = title + ' ' + body
    if '多孔地质材料' in title and not re.search(alerts.MOF_RE, text, re.I):
        return False
    return bool(EQUIPMENT.search(text) or alerts.bid_topics([], title, body)
                or re.search(r'化学吸附仪|物理吸附仪|气体吸附仪|微球制备|微球材料|微球生产', text))


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 允许同一公告的协议升级，防止把别的项目的电话、截止时间配到当前公告。
        old = req.full_url
        key = alerts.ccgp_key(old)
        if (not key or alerts.ccgp_key(newurl) != key) and not (
                old.startswith(alerts.CCGP_SEARCH + '?') and newurl == old.replace('http:', 'https:', 1)):
            raise ValueError('政采跳转目标不符')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def official_get(url, **kwargs):
    if not (alerts.ccgp_key(url) or url.startswith(alerts.CCGP_SEARCH + '?')):
        raise ValueError('非政采地址')
    req = urllib.request.Request(url, headers=kwargs.get('headers', {}))
    with urllib.request.build_opener(OfficialRedirect()).open(req, timeout=kwargs['timeout']) as response:
        return response.read()


def index_has_contact(item):
    # 项目编号可能恰好符合座机格式，仅豁免编号字段，不豁免相同文本在其他字段中的出现。
    slim = dict(item, ai=dict(item.get('ai') or {}), project=dict(item['project']))
    slim.pop('full_text', None)
    slim['ai'].pop('abstract_zh', None)
    slim['project'].pop('number', None)
    return CONTACT.search(json.dumps(slim, ensure_ascii=False))


def _pause(seconds):
    # 定时补抓无交互延迟要求，同一网站前后两次请求至少间隔十秒。
    time.sleep(max(10, seconds))


def collect(previous, now):
    records, log = alerts.ccgp(official_get, projects.unpack, now.date(), fetcher.EXCLUDED_ITEM_RE,
                              previous, sleep_fn=_pause)
    tracked = {p['number'].strip().casefold() for it in previous
               if (p := it.get('project') or {}).get('kind') == 'bid' and p.get('number')}
    incoming = []

    def reject():
        log['status'] = 'warn'
        log['rejected'] = log.get('rejected', 0) + 1

    for record, fields in records:
        day, title, _, link, kind, _ = record
        body = fields.get('_body', '')
        followup = (fields.get('number', '').strip().casefold() in tracked
                    and (alerts.is_bid_result(title, link) or alerts.is_bid_change(title, link)))
        if (kind != 'bid' or not alerts.ccgp_key(link) or fields.get('primary') != link
                or not body or alerts.is_bid_noise(title, body) or not (followup or relevant(title, body))):
            continue
        try:
            age = (now.date() - dt.date.fromisoformat(day)).days
        except (ValueError, TypeError):
            reject()
            continue
        if age < 0 or (age > alerts.CCGP_DAYS and not fields.get('deadline')):
            continue
        # 独立结果须具备明确的采购主体和成交依据。跟踪中的项目即使废标也需及时收录。
        if (alerts.is_bid_result(title, link) and not followup
                and not (fields.get('buyer') and (fields.get('supplier') or fields.get('amount')))):
            continue
        item = projects.make_item(record, fetcher.stable_id, now, fields)
        item['sum'] = alerts.bid_summary(fields) or item['sum']
        item['full_text'] = fetcher.clean_reader_text(body)
        try:
            check_public(item)
        except ValueError:
            # 单条公告未通过时跳过，不能阻断其他在招项目。只保留计数。
            reject()
            continue
        if index_has_contact(item):
            reject()
            continue
        incoming.append(item)
    return incoming, log


def prepare(snapshot, incoming, log, now):
    """用本轮已核验公告增量合并。没有实质变化时不刷新时间，不制造空提交。"""
    old, meta = snapshot['items'], snapshot['meta']
    before = {it['id']: it for it in old}
    if not old or len(before) != len(old) or len(old) != meta['total_items']:
        raise ValueError('远端记录数异常')
    by_link = {alerts.ccgp_key(link): it for it in old if (link := alerts.ccgp_url(it))}
    accepted = {}
    for it in incoming:
        p = it['project']
        key = alerts.ccgp_key(it['url'])
        if (not key or p.get('kind') != 'bid' or p.get('primary') != it['url']
                or it['id'] != fetcher.stable_id(it['url']) or it.get('notes')):
            raise ValueError('公告身份不符')
        prior = by_link.get(key)
        if prior:
            q = prior.get('project') or {}
            if q.get('checked', '') > p['checked']:
                continue
            # 详情可能是截断页，旧公告的联系段与截止时点不能退化。
            if ((q.get('deadline') and not p.get('deadline')) or
                    (alerts.bid_contact_block(prior.get('full_text') or '') and
                     not alerts.bid_contact_block(it['full_text']))):
                continue
        elif it['id'] in before:
            raise ValueError('公告编号冲突')
        accepted[key] = it
    if not accepted:
        return {}, 0, 0
    rows, added = fetcher.merge_items(old, list(accepted.values()), max_keep=len(old) + len(accepted))
    if len(rows) != len(old) + added or not before.keys() <= {it['id'] for it in rows}:
        raise ValueError('缺少原有记录')
    fetcher.update_bid_reviews(rows, now)
    # 新增与复查共用同一套摘要整理，避免同一条记录在两种摘要格式间反复变化。
    for it in rows:
        if fetcher._bid_key(it) in accepted and (it.get('ai') or {}).get('model') == '公开来源摘要':
            it['ai'] = fetcher.normalize_reader_ai(it)
    changed = [it for it in rows if it != before.get(it['id'])]
    # 上次有未完成的查询时，一次完整复核可解除公网警告。后续相同结果不重复发布。
    recovered = log['status'] == 'ok' and any(
        s['source'] == LABEL and s['status'] == 'warn' for s in meta['sources'])
    if not changed and not recovered:
        return {}, 0, 0
    for it in changed:
        if (it.get('project') or {}).get('kind') != 'bid':
            raise ValueError('出现非招采改动')
        check_public(it)
    summary = dict(source=LABEL, url='https://www.ccgp.gov.cn/', status=log['status'],
                   count=len(accepted), scanned=log['scanned'], failed=log['failed'])
    summary.update(added=added, updated=len(changed) - added)
    if log.get('retried'):
        summary.update(retried=log['retried'], recovered=log['recovered'])
    if log['failed'] or log.get('rejected'):
        summary['error'] = '部分查询或公告未通过核验，保留原有公告'
    updated = dict(meta, total_items=len(rows), project_fetch=now.isoformat(timespec='seconds'),
                   sources=[s for s in meta['sources'] if s['source'] != LABEL] + [summary])
    bundle = fetcher.public_bundle(rows, updated, snapshot['companies'], snapshot['events'])
    changed_ids = {it['id'] for it in changed}
    for slim in json.loads(bundle[fetcher.ITEMS_INDEX_JSON]):
        if slim['id'] in changed_ids and index_has_contact(slim):
            raise ValueError('联系信息出现在索引')
    return {'data/' + path.name: body.encode('utf8') for path, body in bundle.items()}, added, len(changed) - added


class Remote:
    """基于远端 main 的树构造单个快进提交，不切换分支，不读写用户的暂存区。"""

    def __init__(self, executable='git'):
        self.executable = executable
        self.env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never')
        for role in ('AUTHOR', 'COMMITTER'):
            self.env[f'GIT_{role}_NAME'] = 'Microfluidics Hub'
            self.env[f'GIT_{role}_EMAIL'] = 'noreply@users.noreply.github.com'
        for option in ([], ['--push']):
            if self.git('remote', 'get-url', *option, '--all', 'origin').decode().splitlines() != [ORIGIN]:
                raise ValueError('目标仓库不符')

    def git(self, *args, data=None, index=None):
        env = self.env if index is None else dict(self.env, GIT_INDEX_FILE=str(index))
        return subprocess.run([self.executable, *args], input=data, capture_output=True, check=True,
                              timeout=120, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout

    def head(self):
        self.git('fetch', '--no-tags', '--no-write-fetch-head', 'origin',
                 'refs/heads/main:refs/remotes/origin/main')
        return self.git('rev-parse', 'refs/remotes/origin/main').decode().strip()

    def snapshot(self, sha):
        return {key: json.loads(self.git('show', f'{sha}:data/{key}.json'))
                for key in ('items', 'meta', 'companies', 'events')}

    def commit(self, parent, files):
        if set(files) != OUTPUTS:
            raise ValueError('发布范围异常')
        git_dir = self.git('rev-parse', '--absolute-git-dir').decode().strip()
        with tempfile.TemporaryDirectory(dir=git_dir) as folder:
            index = Path(folder) / 'index'
            self.git('read-tree', parent, index=index)
            for path, body in files.items():
                oid = self.git('hash-object', '-w', '--stdin', data=body).decode().strip()
                self.git('update-index', '--add', '--cacheinfo', '100644', oid, path, index=index)
            tree = self.git('write-tree', index=index).decode().strip()
        return self.git('commit-tree', tree, '-p', parent, '-m',
                        'chore: sync public procurement notices').decode().strip()

    def push(self, sha):
        self.git('push', '--no-follow-tags', 'origin', sha + ':refs/heads/main')


def sync(remote, publish, now):
    base = remote.head()
    snapshot = remote.snapshot(base)
    incoming, log = collect(snapshot['items'], now)
    report = {'time': now.isoformat(timespec='seconds'), 'status': log['status'],
              'scanned': log['scanned'], 'failed': log['failed'], 'accepted': len(incoming),
              'rejected': log.get('rejected', 0), 'added': 0, 'updated': 0, 'published': False}
    if log.get('retried'):
        report.update(retried=log['retried'], recovered=log['recovered'])
    if log.get('error'):
        report['reason'] = log['error']
    for attempt in range(3):
        files, report['added'], report['updated'] = prepare(snapshot, incoming, log, now)
        if not files or not publish:
            return report
        sha = remote.commit(base, files)
        try:
            remote.push(sha)
        except subprocess.CalledProcessError:
            # 仅远端前进才重新合并，不再请求政采网，也不覆盖并发更新。
            latest = remote.head()
            if latest == base or attempt == 2:
                raise
            if latest == sha:
                report.update(published=True, commit=sha)
                return report
            base = latest
            old = {fetcher._bid_key(it): it for it in snapshot['items']}
            snapshot = remote.snapshot(base)
            current = {fetcher._bid_key(it): it for it in snapshot['items']}
            incoming = [it for it in incoming if old.get(fetcher._bid_key(it)) == current.get(fetcher._bid_key(it))]
            continue
        report.update(published=True, commit=sha)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true', help='有变更才向 origin/main 发布')
    parser.add_argument('--git', default='git', help=argparse.SUPPRESS)
    options = parser.parse_args()
    now = dt.datetime.now(projects.CN)
    try:
        report = sync(Remote(options.git), options.publish, now)
    except Exception as exc:
        # 绝不记录异常原文，其中可能包含磁盘路径、IP 或公告原文。
        report = {'time': now.isoformat(timespec='seconds'), 'status': 'error', 'type': type(exc).__name__}
    output = json.dumps(report, ensure_ascii=False)
    if sys.stdout:
        print(output)
    if sys.argv[0].endswith('.pyz'):
        Path(sys.argv[0]).with_suffix('.json').write_text(output, encoding='utf8')
    return int(report['status'] != 'ok')


if __name__ == '__main__':
    sys.exit(main())
