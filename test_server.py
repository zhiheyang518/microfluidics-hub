"""本地服务离线回归。HTTP 请求、DNS 和外部站点响应在内存中模拟。"""
import datetime as dt
import gzip
import io
import json
import shutil
import socket
import subprocess
import unittest
from unittest.mock import Mock, patch

import server


def request(method, path, body=None, *, extra_headers=""):
    payload = json.dumps(body).encode() if body is not None else b""
    headers = f"{method} {path} HTTP/1.0\r\n{extra_headers}Content-Length: {len(payload)}\r\n\r\n"
    client = Mock()
    client.makefile.return_value = io.BytesIO(headers.encode() + payload)
    with patch.object(server.DeskHandler, "log_message"):
        server.DeskHandler(client, ("test", 0), None)
    raw = b"".join(call.args[0] for call in client.sendall.call_args_list)
    return int(raw.split()[1]), raw.partition(b"\r\n\r\n")[2]


def address(ip, port=80):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return family, socket.SOCK_STREAM, 6, "", (ip, port)


class ServerTest(unittest.TestCase):
    def test_static_and_live(self):
        for method in ("GET", "HEAD"):
            for path in ("/%63onfig.local.json?x=1", "/%2Eenv", "/.git/config",
                         "/data/%2e%2e/config.local.json", "/assets/%2eenv", "/data/events.tmp", "/data/"):
                with self.subTest(method=method, path=path):
                    self.assertEqual(request(method, path)[0], 403)
        self.assertIn(b'name="desk-live"', request("GET", "/")[1])
        for path in ("/index.html", "/assets/icon.svg", "/manifest.webmanifest", "/data/items-index.json?v=1"):
            self.assertEqual(request("HEAD", path), (200, b""))

    @patch.object(server.fetcher, "load_items", return_value=[])
    @patch.object(server.fetcher, "load_meta", return_value={})
    @patch.object(server.fetcher, "load_config", return_value={})
    def test_refresh_locks(self, config, meta, items):
        def pipeline(cfg, *, do_ai, do_push, data_lock):
            self.assertIs(data_lock, server.DATA_LOCK)
            self.assertFalse(data_lock.locked())
            self.assertTrue(server.FETCH_LOCK.locked())
            self.assertEqual(request("GET", "/api/status")[0], 200)
            self.assertEqual(request("POST", "/api/refresh", {})[0], 409)
            return {"total_items": 0}

        with patch.object(server.fetcher, "run_fetch_pipeline", side_effect=pipeline) as run:
            meta.return_value = {"total_items": 1}
            items.return_value = [{"id": "new"}]
            def events():
                self.assertTrue(server.DATA_LOCK.locked())
                return [{"id": "event"}]

            with patch.object(server.fetcher, "load_events", side_effect=events):
                status, body = request("POST", "/api/refresh", {})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["events"], [{"id": "event"}])
            self.assertEqual(data["meta"]["total_items"], len(data["items"]))
            daily = dict(do_ai=True, do_push=False, daily=True)
            self.assertIsNotNone(server._run_refresh(**daily))
            meta.return_value = {"last_fetch": dt.date.today().isoformat()}
            self.assertIsNone(server._run_refresh(**daily))
            self.assertEqual(run.call_count, 2)
            run.side_effect = TimeoutError()
            self.assertEqual(request("POST", "/api/refresh", {})[0], 500)
            self.assertFalse(server.FETCH_LOCK.locked())
            self.assertFalse(server.DATA_LOCK.locked())

    @unittest.skipUnless(shutil.which("node"), "需要 Node 校验前端同步")
    def test_refresh_keeps_edits_waiting_for_sync(self):
        page = (server.ROOT / "index.html").read_text(encoding="utf-8")
        start = page.index("const pendingDeletes=")
        js = page[start:page.index("/*", start)]
        js += page[page.index("async function refreshNow("):page.index("async function aiSummarizeOne(")]
        js += """
const assert=require('node:assert/strict');
let SYNC_TIMER,REFRESHING=false,fail=false;
const S={live:true,items:[{id:'a',star:false,notes:''},{id:'b'}]};
const $=()=>({}),toast=()=>{},render=()=>{},normItem=x=>x,localStorage={setItem(){}};
const snapshot={ok:true,items:[...S.items.map(x=>({...x})),{id:'new'}],meta:{},events:[{id:'schedule'}]};
let disk,calls=0;
async function fetch(url,opts){
  if(url==='/api/refresh')return {ok:true,json:async()=>snapshot};
  if(url==='/api/items/sync'){
    if(fail)return {ok:false};
    const body=JSON.parse(opts.body);
    assert.deepEqual(body.deleted_ids,['b']);
    assert.deepEqual(body.edits,{a:['star','notes']});
    assert.equal(body.items.length,1);
    disk={...snapshot,items:[body.items[0],{id:'new'}]};
    calls++;
    return {ok:true};
  }
  assert.equal(url,'/api/data');
  return {ok:true,json:async()=>disk};
}
(async()=>{
  const refreshing=refreshNow();
  S.items.pop();persist(['b']);
  Object.assign(S.items[0],{star:true,notes:'更新批注'});persist([],'a',['star','notes']);
  await refreshing;
  assert.equal(calls,1);
  assert.deepEqual(S.events,snapshot.events);
  assert.deepEqual(S.items,[{id:'a',star:true,notes:'更新批注'},{id:'new'}]);
  fail=true;
  const retry=refreshNow();
  S.items[0].notes='保留未同步的批注';persist([],'a',['notes']);
  await retry;
  assert.equal(S.items[0].notes,'保留未同步的批注');
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(["node", "-"], input=js.encode(), check=True)

    @patch.object(server.fetcher, "save_all_data")
    @patch.object(server.fetcher, "load_meta", return_value={})
    @patch.object(server.fetcher, "load_config", return_value={})
    @patch.object(server.fetcher, "load_items")
    def test_sync_keeps_verified_fields(self, load, cfg, meta, save):
        project = {"kind": "bid", "checked": "2026-12-16", "planMonth": "2027-01"}
        load.return_value = [{"id": "a", "updated": 10, "project": project, "source_type": "project"},
                             {"id": "b", "updated": 10}]
        stale = {"id": "a", "updated": 12, "title": "编辑标题", "project": {"kind": "bid"},
                 "star": True, "notes": "新批注", "_has_body": True}
        items = [stale, {"id": "b"}, {"id": "removed", "project": project},
                 {"id": "noise", "title": "教学楼气体灭火系统钢瓶检测", "project": {"kind": "bid"}}]
        self.assertEqual(request("POST", "/api/items/sync", {"items": items, "deleted_ids": ["b"]})[0], 200)
        rows, data, _ = save.call_args.args
        self.assertEqual(data["total_items"], 1)
        self.assertEqual(rows[0]["project"]["planMonth"], "2027-01")
        self.assertEqual(rows[0]["source_type"], "project")
        self.assertEqual(rows[0]["title"], "编辑标题")
        self.assertEqual(rows[0]["notes"], "新批注")
        self.assertNotIn("_has_body", rows[0])

    @patch.object(server.fetcher, "save_all_data")
    @patch.object(server.fetcher, "load_meta", return_value={})
    @patch.object(server.fetcher, "load_config", return_value={"sources": {"excluded_paper_dois": ["10.0000/A"]}})
    @patch.object(server.fetcher, "load_items", return_value=[])
    def test_stale_tab_cannot_restore_removed_paper(self, load, cfg, meta, save):
        stale = {"id": server.fetcher.stable_id("10.0000/a"), "paper": {"doi": "10.0000/a"}}
        manual = dict(stale, id="manual", notes="保留")
        self.assertEqual(request("POST", "/api/items/sync", {"items": [stale, manual]})[0], 200)
        self.assertEqual(save.call_args.args[0], [manual])

    @patch.object(server.fetcher, "save_all_data")
    @patch.object(server.fetcher, "load_meta", return_value={})
    @patch.object(server.fetcher, "load_config", return_value={})
    @patch.object(server.fetcher, "load_items")
    def test_sync_edit_mask(self, load, cfg, meta, save):
        original = {"id": "a", "title": "新标题", "notes": "新批注", "read": False, "star": True}
        stale = dict(original, updated=9999999999999, title="旧标题", notes="", read=True, star=False)
        payload = {"items": [stale, {"id": "removed"}, {"id": "new"}], "edits": {}}
        path = "/api/items/sync"
        load.return_value = [original.copy()]
        self.assertEqual(request("POST", path, payload)[0], 200)
        self.assertEqual(save.call_args.args[0], [original])

        payload["edits"] = {"a": ["read", "updated"], "new": ["create"], "removed": ["star"]}
        self.assertEqual(request("POST", path, payload)[0], 200)
        rows = {item["id"]: item for item in save.call_args.args[0]}
        self.assertEqual(set(rows), {"a", "new"})
        self.assertTrue(rows["a"]["read"])
        self.assertTrue(rows["a"]["star"])
        self.assertEqual(rows["a"]["notes"], "新批注")
        self.assertEqual(rows["a"]["title"], "新标题")
        self.assertNotEqual(rows["a"]["updated"], stale["updated"])

        payload["edits"] = {"a": ["notes", "star"]}
        self.assertEqual(request("POST", path, payload)[0], 200)
        row = save.call_args.args[0][0]
        self.assertEqual(row["notes"], "")
        self.assertFalse(row["star"])
        payload["items"][0]["notes"] = "过期批注"
        payload["edits"] = {"a": ["read"]}
        self.assertEqual(request("POST", path, payload)[0], 200)
        self.assertEqual(save.call_args.args[0][0]["notes"], "")

        save.reset_mock()
        for edits in (None, [], {"a": "notes"}, {"a": [None]}):
            self.assertEqual(request("POST", path, dict(payload, edits=edits))[0], 400)
        load.side_effect = OSError()
        self.assertEqual(request("POST", path, payload)[0], 500)
        save.assert_not_called()

    @patch.object(server.fetcher, "save_all_data")
    @patch.object(server.fetcher, "load_config", return_value={})
    @patch.object(server.fetcher, "load_items")
    @patch.object(server.fetcher, "summarize_item_with_llm")
    def test_summary_snapshot(self, summarize, load, config, save):
        path = "/api/ai/summarize"
        item = {"id": "a", "title": "原文", "url": "https://example.org/a", "full_text": "正文"}
        payload = {"id": "a", "item": item}
        load.return_value = [item]
        for key in ("id", "title", "url", "full_text", "sum", "ai"):
            with self.subTest(field=key):
                stale = dict(item, **{key: "旧值"})
                self.assertEqual(request("POST", path, dict(payload, item=stale))[0], 409)
        load.return_value = []
        self.assertEqual(request("POST", path, payload)[0], 409)
        summarize.assert_not_called()

        def infer(article, cfg):
            self.assertFalse(server.DATA_LOCK.locked())
            return {"tldr": "精读结果"}

        summarize.side_effect = infer
        for latest in ([], [dict(item, title="修改")], [dict(item, full_text="修订")],
                       [dict(item, ai={"tldr": "较新摘要"})]):
            load.side_effect = [[item], latest]
            self.assertEqual(request("POST", path, payload)[0], 409)
        load.side_effect = [[item], OSError()]
        self.assertEqual(request("POST", path, payload)[0], 500)
        save.assert_not_called()

        load.side_effect = [[item], [dict(item, notes="保留", star=True)]]
        with patch.object(server.fetcher, "load_meta", return_value={}):
            self.assertEqual(request("POST", path, {"id": "a"})[0], 200)
        saved = save.call_args.args[0][0]
        self.assertEqual(saved["sum"], "精读结果")
        self.assertEqual(saved["notes"], "保留")
        self.assertTrue(saved["star"])

        save.reset_mock()
        self.assertEqual(request("POST", path, {"item": item})[0], 200)
        with patch.object(server, "_fetch_public_article", side_effect=ValueError):
            self.assertEqual(request("POST", path, {"item": {"url": "file:///example"}})[0], 400)
        save.assert_not_called()

    def test_unreadable_snapshot_never_echoes_exception_or_overwrites(self):
        with patch.object(server.fetcher, "load_items", side_effect=PermissionError("sample-detail")), \
                patch.object(server.fetcher, "save_all_data") as save:
            for method, path, payload in (("GET", "/api/data", None), ("POST", "/api/items/sync", {"items": []})):
                status, body = request(method, path, payload)
                self.assertEqual(status, 500)
                self.assertFalse(json.loads(body)["ok"])
                self.assertNotIn(b"sample-detail", body)
            save.assert_not_called()
        self.assertFalse(server.DATA_LOCK.locked())

    def test_snapshot_reads_public_data_under_lock(self):
        def read():
            self.assertTrue(server.DATA_LOCK.locked())
            return b"[]"

        with patch.object(server.Path, "read_bytes", side_effect=read):
            self.assertEqual(request("GET", "/data/events.json"), (200, b"[]"))
        self.assertFalse(server.DATA_LOCK.locked())

    @patch.object(server.fetcher, "save_all_data")
    @patch.object(server.fetcher, "load_items")
    @patch.object(server, "_fetch_public_article")
    def test_fulltext_conflict(self, fetch, load, save):
        target = {"id": "a", "url": "https://example.org/a", "full_text": ""}
        load.return_value = [target]
        path = "/api/fetch-fulltext"
        self.assertEqual(request("POST", path, {"id": "absent", "url": target["url"]})[0], 404)
        self.assertEqual(request("POST", path, {"id": "a", "url": "https://example.org/b"})[0], 409)
        fetch.assert_not_called()

        def article(url):
            self.assertFalse(server.DATA_LOCK.locked())
            self.assertEqual(url, target["url"])
            return "新正文"

        def summarize(item):
            self.assertFalse(server.DATA_LOCK.locked())
            return {"tldr": "新摘要"}

        fetch.side_effect = article
        with patch.object(server.fetcher, "_build_local_zh_summary", side_effect=summarize):
            for latest in ([], [dict(target, full_text="人工修改")], [dict(target, url="https://example.org/b")]):
                load.side_effect = [[target], latest]
                self.assertEqual(request("POST", path, {"id": "a"})[0], 409)
            save.assert_not_called()
            load.side_effect = [[target], [dict(target, notes="保留", ai={"tldr": "人工摘要"})]]
            with patch.object(server.fetcher, "load_config", return_value={}), \
                    patch.object(server.fetcher, "load_meta", return_value={}):
                self.assertEqual(request("POST", path, {"id": "a"})[0], 200)
            saved = save.call_args.args[0][0]
            self.assertEqual(saved["full_text"], "新正文")
            self.assertEqual(saved["notes"], "保留")
            self.assertEqual(saved["ai"], {"tldr": "人工摘要"})

    def test_write_request_guards(self):
        path = "/api/items/sync"
        headers = "Host: localhost\r\nOrigin: https://example.org\r\n"
        self.assertEqual(request("POST", path, {}, extra_headers=headers)[0], 403)
        headers = "Host: localhost\r\nOrigin: http://localhost\r\n"
        for payload in ([], {"items": [42]}, {"items": [], "deleted_ids": "bad"}):
            self.assertEqual(request("POST", path, payload, extra_headers=headers)[0], 400)

    @patch("socket.socket")
    @patch("socket.getaddrinfo")
    def test_public_targets_only(self, resolve, connect):
        def post(url):
            return request("POST", "/api/fetch-fulltext", {"url": url})[0]

        for url in ("file:///example", "ftp://example.org/", "https://user@example.org/",
                    "https://localhost./", "http://example.local/", "http://example.org:0/"):
            self.assertEqual(post(url), 400)
        resolve.assert_not_called()
        for ip in ("127.0.0.1", "10.1.2.3", "169.254.1.2", "100.64.0.1", "224.0.0.1",
                   "::1", "fc00::1", "::ffff:127.0.0.1"):
            with self.subTest(ip=ip):
                resolve.return_value = [address("8.8.8.8"), address(ip)]
                self.assertEqual(post("http://example.org"), 400)
        connect.assert_not_called()

    @patch("socket.socket")
    @patch("socket.getaddrinfo")
    def test_redirect_rechecks_dns(self, resolve, connect):
        resolve.side_effect = [[address("8.8.8.8")], [address("127.0.0.1")]]
        connect.return_value.makefile.return_value = io.BytesIO(
            b"HTTP/1.0 302 Found\r\nLocation: /next\r\n\r\n")
        with self.assertRaises(ValueError):
            server._fetch_public_article("http://example.org")
        connect.return_value.connect.assert_called_once_with(("8.8.8.8", 80))

    @patch("ssl.create_default_context")
    @patch("socket.socket")
    @patch("socket.getaddrinfo", return_value=[address("8.8.8.8", 443)])
    def test_public_https(self, resolve, connect, context):
        wrap = context.return_value.wrap_socket
        wrap.return_value.makefile.return_value = io.BytesIO(
            b"HTTP/1.0 200 OK\r\n\r\n" + gzip.compress(b"<article>text</article>"))
        with patch.object(server.fetcher, "parse_article_fulltext", return_value="text") as parse:
            self.assertEqual(server._fetch_public_article("https://example.org/report"), "text")
            parse.assert_called_once_with(b"<article>text</article>")
        resolve.assert_called_once()
        connect.return_value.connect.assert_called_once_with(("8.8.8.8", 443))
        wrap.assert_called_once_with(connect.return_value, server_hostname="example.org")
        self.assertIn(b"Host: example.org\r\n", wrap.return_value.sendall.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
