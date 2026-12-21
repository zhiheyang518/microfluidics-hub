"""调研日程离线回归。直接运行网页函数，时间固定为北京时间 2026-12-18 上午。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("node"), "需要 Node 校验调研日程")
class AgendaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html = (ROOT / "index.html").read_text(encoding="utf-8")

        def section(start, stop):
            pos = html.index(start)
            return html[pos:html.index(stop, pos)]

        cls.js = r"""
'use strict';
const assert = require('node:assert/strict');
Date.now = () => Date.parse('2026-12-18T10:00:00+08:00');
const S = {items:[], events:[], companies:[], meta:{}};
const store = new Map(), listeners = {}, files = [];
const localStorage = {getItem:key=>store.get(key)??null, setItem:(key,val)=>store.set(key,val)};
const window = {addEventListener:(key,fn)=>{listeners[key]=fn;}};
const document = {querySelector:()=>null, querySelectorAll:()=>[]};
const dl = (name,text)=>files.push({name,text}), icon = ()=>'', toast = ()=>{};
globalThis.fetch = ()=>assert.fail('跟进记录不应发出网络请求');
const ids = rows=>rows.map(row=>row.id);
function bid(id,fields={},title='设备采购公告'){
  return {id,title,date:'2026-12-16',sum:'',src:'',tags:[],paper:{},url:'https://example.org/'+id,
    project:{kind:'bid',topics:['mof'],checked:'2026-12-18',...fields}};
}
function meeting(id,start,end,extra={}){
  return {id,name:id,topics:['cap'],city:'示例城市',focus:'行业交流',url:'https://example.org/'+id,
    start_date:start,end_date:end,...extra};
}
""" + "\n".join((
            section("const esc=", "const isRealPdf="),
            section("const zhTitle=", "function fallbackMathToUnicode("),
            section("const projectTopics=", "function projectLabels("),
            section("function daysFromToday(", "function exportEventsCsv("),
            (ROOT / "assets/agenda.js").read_text(encoding="utf-8"),
        ))

    def run_js(self, checks):
        subprocess.run(["node", "-"], input=(self.js + "\n" + checks).encode(), check=True, timeout=15)

    def test_next_action_and_window(self):
        self.run_js(r"""
const change = bid('change',{fileEnd:'2026-12-18 11:00',deadline:'2026-12-28 10:00'},'设备更正公告');
const later = bid('later',{fileEnd:'2026-12-30',deadline:'2027-01-01'});
const early = bid('early',{fileEnd:'2026-12-20',deadline:'2026-12-25'});
S.items = [later, early, change, {...early},
  bid('held',{fileEnd:'2026-12-17',deadline:'2026-12-27'}),
  bid('six',{fileEnd:'2026-12-21',deadline:'2026-12-24'}),
  bid('fifteen',{fileEnd:'2026-12-31',deadline:'2027-01-02'}),
  bid('plan',{planMonth:'2027-01'}), bid('closed',{deadline:'2026-12-17'}),
  bid('result',{deadline:'2026-12-25'},'设备成交公告')];
const data=agendaData('all');
assert.deepEqual(ids(data.near),['change','early','six','later','fifteen']);
assert.deepEqual(ids(data.window),['early','later']);
assert.deepEqual(ids(data.held),['held']);
assert.deepEqual(ids(data.verify),['change']);
assert.deepEqual(ids(data.plan),['plan']);
assert.deepEqual(agendaData('cap').near,[]);
assert.equal(bidNode(change).days,0);
assert.equal(bidNode(later).days,12);
""")

    def test_china_clock_at_cutoff(self):
        self.run_js(r"""
const it=bid('clock',{fileStart:'2026-12-18 9:00',fileEnd:'2026-12-18T10:00:01',deadline:'2026-12-25'});
assert.equal(bidStatus(it)[0],'open');
assert.equal(bidNode(it).key,'fileEnd');
it.project.fileEnd='2026-12-18 10:00';
assert.equal(bidTime(it.project.fileEnd),-1);
assert.equal(bidStatus(it)[0],'held');
assert.equal(bidNode(it).key,'deadline');
it.project.deadline='2026-12-18 10:00:00';
assert.equal(bidNode(it),null);
it.project={fileStart:'2026-12-18 10:01',fileEnd:'2026-12-20',deadline:'2026-12-25'};
assert.equal(bidNode(it).key,'fileStart');
assert.equal(bidTime('2026-12-18'),0);
assert.equal(bidTime('2026-12-18 24:00'),null);
""")

    def test_meeting_validation_and_single_calendar(self):
        self.run_js(r"""
S.events=[meeting('ongoing','2026-12-17','2026-12-19'), meeting('today','2026-12-18'),
  meeting('year','2026-12-30','2027-01-02',{name:'年度/展会',focus:'粉体材料'.repeat(30)}),
  meeting('fourteen','2027-01-01'),meeting('fifteen','2027-01-02'),
  meeting('invalid','2027-02-30'),meeting('bad-end','2026-12-29','2027-02-30'),
  meeting('reverse','2026-12-30','2026-12-29'),meeting('past','2026-12-17'),
  ...['pending','dateConflict','archived'].map(k=>meeting(k,'2026-12-20',null,{[k]:true}))];
assert.deepEqual(ids(upcomingEvents()),['ongoing','today','year','fourteen','fifteen']);
assert.deepEqual(ids(agendaData('cap').near),['today','year','fourteen']);
assert.deepEqual(upcomingEvents('mof'),[]);
for(const id of ['invalid','reverse','dateConflict','pending','past','unknown'])exportCalendar('all',false,id);
assert.equal(files.length,0);
exportCalendar('all',false,'year');
assert.equal(files.length,1);
const {text,name}=files[0];
assert.doesNotMatch(name,/[\\/]/);
assert.equal(text.match(/BEGIN:VEVENT/g).length,1);
assert.match(text,/DTSTART;VALUE=DATE:20261230\r\nDTEND;VALUE=DATE:20270103/);
assert.match(text,/TRIGGER:-P7D/);
assert.doesNotMatch(text,/TRIGGER:-P14D/);
assert.ok(text.split('\r\n').every(line=>Buffer.byteLength(line)<=75));
""")

    def test_bid_calendar_times_and_states(self):
        self.run_js(r"""
const open=bid('open',{fileEnd:'2026-12-20 9:30',deadline:'2026-12-28T09:30:50'});
S.items=[open,bid('held',{fileEnd:'2026-12-17',deadline:'2026-12-25'}),
  bid('changed',{...open.project,reviewChange:true}),bid('result',{...open.project},'设备中标公告')];
exportCalendar('all',true);
assert.equal(files.length,1);
const text=files[0].text;
assert.equal(text.match(/BEGIN:VEVENT/g).length,2);
assert.match(text,/DTSTART:20261220T013000Z/);
assert.match(text,/DTSTART:20261228T013050Z/);
assert.doesNotMatch(text,/VALUE=DATE/);
""")

    def test_cutoff_precision_and_short_notice_alarms(self):
        self.run_js(r"""
const today=bid('today',{fileEnd:'2026-12-17',deadline:'2026-12-18'});
assert.equal(bidStatus(today)[0],'check');
assert.match(agBidRow({it:today}).status,/仅已领标者/);
assert.equal(bidNode(today).key,'deadline');
const same=bid('same',{fileEnd:'2026-12-21 12:00:00',deadline:'2026-12-21 12:00'});
assert.equal(bidStatus(same)[0],'open');
const soon=bid('soon',{fileEnd:'2026-12-18 11:00',deadline:'2026-12-18 15:00'});
S.items=[soon,today];
exportCalendar('all',true);
const ics=files[0].text;
assert.equal(ics.match(/TRIGGER:-PT30M/g).length,2);
assert.equal(ics.match(/TRIGGER:-PT2H/g).length,1);
assert.doesNotMatch(ics,/UID:today/);
""")

    def test_change_details_and_legacy_records(self):
        self.run_js(r"""
const it=bid('item',{fileEnd:'2026-12-22',deadline:'2026-12-25'});
const legacy={type:'bid',snapshot:followSnapshot('bid',it)};
assert.deepEqual(followDiff(legacy,it),[]);
it.project.deadline='2026-12-28';
assert.deepEqual(followDiff(legacy,it),[['投标截止','2026-12-25','2026-12-28']]);
const co={website:'https://example.org',contact:{checked:'2026-12-15',phone:'001'}};
const old={type:'company',fields:followFields('company',co)};
co.contact.phone='002';
assert.deepEqual(followDiff(old,co),[['公开电话','001','002']]);
const ev=meeting('event','2026-12-24','2026-12-26');
const saved={type:'event',fields:followFields('event',ev)};
ev.city='<测试>';
assert.match(diffMarkup(followDiff(saved,ev)),/&lt;测试&gt;/);
assert.doesNotMatch(diffMarkup(followDiff(saved,ev)),/<测试>/);
""")

    def test_source_time_and_scope(self):
        self.run_js(r"""
S.meta={project_fetch:'2026-12-16T16:30:00Z',last_fetch:'2026-12-18T09:30:00',sources:[
  {source:'项目追踪 · 中国政府采购网检索',status:'warn',error:'<本轮失败>'},
  {source:'项目追踪 · 政采云采购意向公示',status:'ok'},
  {source:'项目追踪 · 国能 e 招',status:'ok'},
  {source:'会议 · 样例展会',status:'error'},
  {source:'会议 · 样例论坛',status:'ok'},
  {source:'其他 · 项目追踪',status:'error'}]};
const stale=agFreshness();
assert.ok(stale.includes('12-17 00:30'));
assert.ok(stale.includes('2/3')&&stale.includes('1/2'));
assert.ok(stale.includes('复核时效'));
assert.doesNotMatch(stale,/<本轮失败>/);
delete S.meta.project_fetch;
const fresh=agFreshness();
assert.ok(fresh.includes('12-18 09:30'));
assert.doesNotMatch(fresh,/复核时效/);
S.meta={last_fetch:'2026-12-18T10:00:01'};
assert.match(agFreshness(),/时间未知/);
""")

    def test_follow_local_storage_and_change_detection(self):
        self.run_js(r"""
S.items=[bid('a',{deadline:'2026-12-26'})];
S.events=[meeting('a','2027-01-12')];
S.companies=[{id:'a',name:'示例企业',contact:{checked:'2026-12-16'}}];
const before=JSON.stringify(S);
const form={elements:{stage:{},due:{}}};
const dlg={setAttribute(){},showModal(){},close(){},querySelector:x=>x==='form'?form:{}};
document.createElement=()=>dlg;
document.body={append(){}};
function save(type,stage,due){
  editFollow(type,'a');
  form.elements.stage.value=String(stage);
  form.elements.stage.onchange();
  form.elements.due.value=due;
  form.onsubmit({preventDefault(){}});
}
save('company',0,'2026-12-18');
save('bid',1,'2026-12-24');
save('event',2,'2026-12-17');
assert.equal(JSON.stringify(S),before);
assert.deepEqual([...store.keys()],[followKey]);
const records=JSON.parse(store.get(followKey));
assert.equal(records.length,3);
assert.equal(records.find(x=>x.type==='event').due,'');
assert.equal(agFollowList().some(x=>x.changed),false);
assert.deepEqual(agFollowList().filter(agDue).map(x=>x.type),['company']);
agendaAction({dataset:{act:'ag-export',v:'near'}});
assert.equal(files.length,1);
assert.match(files[0].text,/2026-12-26/);
assert.doesNotMatch(files[0].text,/2026-12-24|备标中|示例企业/);
files.length=0;
S.items[0].project.deadline='2026-12-29';
S.events[0].dateConflict=true;
S.companies[0].contact.checked='2026-12-17';
assert.ok(agFollowList().every(x=>x.changed));
save('bid',1,'2026-12-26');
assert.equal(agFollowList().find(x=>x.type==='bid').changed,false);
S.items=[];
assert.equal(agFollowList().find(x=>x.type==='bid').changed,true);
agendaAction({dataset:{act:'ag-export',v:'follow'}});
assert.equal(files.length,0);
store.set(followKey,'[{"type":"bid","id":"bad","stage":0,"due":"2027-02-30"}]');
listeners.storage({key:followKey});
assert.equal(agFollowList().length,0);
""")


if __name__ == "__main__":
    unittest.main()
