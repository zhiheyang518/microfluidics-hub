"""一次抓取内的按站限速。只对 HTTP 429 重试只读请求。"""
import datetime as dt
import email.utils
import http.client
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse


class SourcePaused(RuntimeError):
    """只含可公开的本地诊断，不带原始响应、请求地址或凭据。"""


def _retry_after(headers):
    raw = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
    if not raw:
        return 0
    try:
        value = str(raw).strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            return float(value)
        when = email.utils.parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        return max(0, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


def _daily_budget(exc):
    try:
        body = json.loads(exc.read(4096))
        return isinstance(body, dict) and body.get("reason") == "daily_budget"
    except (OSError, http.client.HTTPException, ValueError, TypeError, RecursionError):
        return False


class _Host:
    def __init__(self, interval):
        self.lock = threading.Lock()
        self.interval = interval
        self.next_start = 0
        self.waited = 0
        self.timeouts = 0
        self.stopped = ""
        self.stats = dict(requests=0, http_429=0, retries=0, recovered=0, skipped=0)


class SourceLimits:
    """各站独立排队，同站的检索、学者、期刊和 DOI 补全共享本轮状态。"""

    def __init__(self, sleep_fn=time.sleep, clock=time.monotonic):
        self.sleep = sleep_fn
        self.clock = clock
        self.hosts = {
            "api.openalex.org": _Host(1.05),
            "api.crossref.org": _Host(1.05),
            "news.google.com": _Host(1.05),
            "www.bing.com": _Host(1.05),
            "www.ebi.ac.uk": _Host(0.25),
        }

    def report(self):
        return {name: dict(host.stats, stopped=host.stopped)
                for name, host in self.hosts.items() if host.stats["http_429"] or host.stopped}

    def call(self, get, url, **kwargs):
        name = urllib.parse.urlsplit(url).hostname
        host = self.hosts.get(name)
        if not host:
            return get(url, **kwargs)
        with host.lock:
            if host.stopped:
                host.stats["skipped"] += 1
                raise SourcePaused(f"本轮跳过，本站已暂停（{host.stopped}）")
            for attempt in range(3):
                wait = host.next_start - self.clock()
                if wait > 0:
                    self.sleep(wait)
                host.next_start = self.clock() + host.interval
                host.stats["requests"] += 1
                if attempt:
                    host.stats["retries"] += 1
                try:
                    result = get(url, **kwargs)
                except urllib.error.HTTPError as exc:
                    host.timeouts = 0
                    if exc.code != 429:
                        if name == "api.openalex.org" and exc.code in (401, 403):
                            host.stopped = f"HTTP {exc.code}，请检查访问权限或密钥"
                        raise
                    host.stats["http_429"] += 1
                    try:
                        retry = _retry_after(exc.headers)
                        daily = name == "api.openalex.org" and _daily_budget(exc)
                    finally:
                        exc.close()
                    # 不提前重试长 Retry-After，也不让一批关键词逐个等到超时。
                    delay = max(retry, 2 ** attempt) + random.uniform(0, 0.25)
                    if daily:
                        host.stopped = "日额度耗尽"
                    elif retry > 8:
                        host.stopped = "服务端要求长时间等待"
                    elif attempt == 2:
                        host.stopped = "连续 3 次限流"
                    elif host.waited + delay > 20:
                        host.stopped = "累计退避达到上限"
                    else:
                        host.waited += delay
                        host.next_start = max(host.next_start, self.clock() + delay)
                        continue
                    host.stopped = "HTTP 429，" + host.stopped
                    raise SourcePaused(f"{host.stopped}，本站本轮已暂停") from None
                except OSError as exc:
                    # 串行队列遇到持续超时，避免每个关键词重复耗尽网络超时。
                    timeout = isinstance(getattr(exc, "reason", exc), TimeoutError)
                    host.timeouts = host.timeouts + 1 if timeout else 0
                    if host.timeouts >= 2:
                        host.stopped = "连续 2 次请求超时"
                        raise SourcePaused(f"{host.stopped}，本站本轮已暂停") from None
                    raise
                host.timeouts = 0
                if attempt:
                    host.stats["recovered"] += 1
                return result
