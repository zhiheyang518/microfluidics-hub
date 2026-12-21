'use strict';
// 跟进记录与公开内容独立。仅存对象编号、进度、日期和公开节点的简短快照。
const followKey='aimf_follow_v1';
const followStages={bid:['待核对','备标中','已完成'],event:['待安排','已报名','已完成'],company:['待联系','已联系','已完成']};
const agendaUI={tab:'near',more:false,finished:false};
function readFollows(){
  try{
    const rows=JSON.parse(localStorage.getItem(followKey)||'[]');
    if(!Array.isArray(rows))return new Map();
    return new Map(rows.filter(x=>x&&Object.hasOwn(followStages,x.type)&&typeof x.id==='string'
      &&[0,1,2].includes(x.stage)&&typeof x.due==='string'&&(!x.due||(/^\d{4}-\d\d-\d\d$/.test(x.due)&&bidTime(x.due)!=null)))
      .map(x=>[x.type+':'+x.id,x]));
  }catch{return new Map();}
}
let follows;
function myFollows(){return follows??=readFollows();}
function publicRecord(type,id){
  if(type==='bid')return S.items.find(x=>x.id===id);
  if(type==='event')return S.events.find(x=>x.id===id);
  if(type==='company')return S.companies.find(x=>x.id===id);
}
function followSnapshot(type,x){
  if(!x)return '';
  if(type==='event')return [x.start_date,x.end_date,!!(x.pending||x.dateConflict||x.archived)].join('|');
  if(type==='company')return x.contact?.checked||'';
  const p=x.project||{};
  return [p.fileStart,p.fileEnd,p.deadline,p.planMonth,!!(p.reviewChange||p.inlineChange),!!p.closedByNotice].join('|');
}
function followFields(type,item){
  const p=item.project||{},contact=item.contact||{};
  if(type==='company')return {
    '核验日期':contact.checked,'公开电话':contact.phone,'公开邮箱':contact.email,'官网':safeUrl(item.website)
  };
  if(type==='event')return {
    '开幕':item.start_date,'闭幕':item.end_date,'城市':item.city,
    '会期状态':item.archived?'已归档':item.dateConflict?'日期冲突':item.pending?'待核实':'已核实'
  };
  return {
    '领标开始':p.fileStart,'领标截止':p.fileEnd,'投标截止':p.deadline,'预计采购':p.planMonth,
    '公告金额':p.amount,'变更提示':p.inlineChange||p.reviewChange?'有变更':'无变更提示',
    '终结公告':p.closedByNotice?'已发布':'暂无'
  };
}
function followDiff(record,item){
  if(!item)return [];
  const current=followFields(record.type,item);
  let previous=record.fields;
  if(!previous||typeof previous!=='object'){
    // 旧记录只有日期快照。只比较当时实际保存的字段。
    const [a,b,c,d,e,f]=String(record.snapshot||'').split('|');
    if(record.type==='company')previous={'核验日期':a};
    else if(record.type==='event'){
      previous={'开幕':a,'闭幕':b};
      if((c==='true')!==!!(item.archived||item.dateConflict||item.pending))
        previous['会期状态']=c==='true'?'待核实或已归档':'已核实';
    }else previous={'领标开始':a,'领标截止':b,'投标截止':c,'预计采购':d,
      '变更提示':e==='true'?'有变更':'无变更提示','终结公告':f==='true'?'已发布':'暂无'};
  }
  const changes=[];
  for(const [field,value] of Object.entries(current)){
    if(!Object.hasOwn(previous,field))continue;
    const before=String(previous[field]??'').trim(),after=String(value??'').trim();
    if(before!==after)changes.push([field,before||'未提供',after||'未提供']);
  }
  return changes;
}
function diffMarkup(changes){
  if(!changes?.length)return '';
  return `<div class="ag-diff" aria-label="与上次保存的差异">${changes.map(([field,oldValue,newValue])=>
    `<div><b>${esc(field)}</b> <del>${esc(oldValue)}</del> → <ins>${esc(newValue)}</ins></div>`).join('')}</div>`;
}
function isVerifiedContact(c){
  const v=c.contact||{};
  return !!((v.phone||v.email)&&safeUrl(v.source)&&/^\d{4}-\d\d-\d\d$/.test(v.checked)&&bidTime(v.checked)!=null&&v.checked<=cnDay());
}
function agDay(n=0){return cnDay(Date.now()+n*864e5);}
function agShort(date){return (date||'').slice(5,10).replace('-','/');}
function agTitle(type,x){return !x?'原记录已移出当前数据':type==='bid'?zhTitle(x):x.name;}
function agDue(rec){return rec.stage!==2&&rec.due&&rec.due<=cnDay();}
function agFollowList(){
  return [...myFollows().values()].map(rec=>{
    const item=publicRecord(rec.type,rec.id);
    const changes=followDiff(rec,item);
    return {...rec,item,changes,changed:!item||changes.length>0};
  }).sort((a,b)=>Number(!!agDue(b))-Number(!!agDue(a))||Number(b.changed)-Number(a.changed)
    ||(a.due||'9999').localeCompare(b.due||'9999'));
}
function followButton(type,id){
  const rec=myFollows().get(type+':'+id);
  const label=rec?followStages[type][rec.stage]:'跟进';
  return `<button type="button" class="ag-follow${rec?' saved':''}" data-act="ag-follow" data-kind="${type}" data-id="${esc(id)}" title="设置进度和下次跟进日期">${icon(rec?'check':'plus')}${label}</button>`;
}
function syncMorningSummary(){
  const bar=document.querySelector('.todo-strip');
  if(!bar)return;
  const ag=agendaData('all'),panel=document.createElement('div');
  panel.innerHTML=renderTodoStrip(ag);
  if(!bar.isEqualNode(panel.firstElementChild))bar.replaceWith(panel.firstElementChild);
  const count=document.querySelector('.kpi-num[data-act="proj-focus"][data-v="open"] [data-count]');
  if(count&&+count.dataset.count!==ag.open.length)count.textContent=count.dataset.count=String(ag.open.length);
}
function syncAgenda(){
  const host=document.querySelector('.ag-board');
  if(host){
    const details=host.querySelector('details')?.open;
    host.outerHTML=renderAgenda(host.dataset.topic);
    if(details)document.querySelector('.ag-source').open=true;
  }
  syncMorningSummary();
  const coBadge=document.querySelector('#co-follow-cnt');
  if(coBadge&&S.coOnlyFollowed){
    const top=document.querySelector('.full-scroll')?.scrollTop||0;
    render();
    const scroll=document.querySelector('.full-scroll');
    if(scroll)scroll.scrollTop=top;
  }else if(coBadge)coBadge.textContent=String(S.companies.filter(c=>myFollows().has('company:'+c.id)).length);
  document.querySelectorAll('[data-act="ag-follow"]').forEach(el=>{
    if(el.closest('.ag-board'))return;
    el.outerHTML=followButton(el.dataset.kind,el.dataset.id);
  });
}
function editFollow(type,id){
  const item=publicRecord(type,id),key=type+':'+id,old=myFollows().get(key);
  if(!Object.hasOwn(followStages,type)||(!item&&!old))return;
  const dlg=document.createElement('dialog');
  dlg.className='ag-edit';
  dlg.setAttribute('aria-labelledby','ag-edit-title');
  const info=type==='bid'&&item?[bidStatus(item)[1],item.project?.fileEnd&&'领标至 '+item.project.fileEnd,item.project?.deadline&&'投标至 '+item.project.deadline].filter(Boolean).join(' · ')
    :type==='event'&&item?(item.pending||item.dateConflict?'会期待核实':item.start_date+' · '+item.city):'';
  const changes=old?followDiff(old,item):[];
  dlg.innerHTML=`<form>
    <div class="ag-line"><h3 id="ag-edit-title">安排跟进</h3><button type="button" class="ibtn" value="cancel" aria-label="关闭">${icon('x')}</button></div>
    <strong>${esc(agTitle(type,item))}</strong>
    ${info?`<p>${esc(info)}</p>`:''}
    ${diffMarkup(changes)}
    ${changes.length?'<p>保存后，将以本次信息作为下次对照的依据。</p>':''}
    <label>当前进度<select name="stage">${followStages[type].map((label,n)=>`<option value="${n}" ${old?.stage===n?'selected':''}>${label}</option>`).join('')}</select></label>
    <label>下次跟进日期<input type="date" name="due" value="${esc(old?.due||'')}"></label>
    <div class="ag-quick">${['今天','明天','一周后','两周后','不设日期'].map((label,i)=>`<button type="button" data-day="${[0,1,7,14,-1][i]}">${label}</button>`).join('')}</div>
    <p>仅存当前浏览器。在早报和项目页查看到期提醒，不会自动发消息。</p>
    <div class="ag-line">${old?'<button class="ag-remove" type="button" value="remove">移出跟进</button>':'<span></span>'}
    <button class="btn btn-accent" type="submit">保存跟进</button></div></form>`;
  document.body.append(dlg);
  const form=dlg.querySelector('form'),{stage,due}=form.elements;
  function updateStage(){
    due.disabled=stage.value==='2';
    dlg.querySelector('.ag-quick').hidden=due.disabled;
  }
  function save(remove){
    const list=myFollows();
    if(remove)list.delete(key);
    else list.set(key,{type,id,stage:Number(stage.value),due:due.disabled?'':due.value,snapshot:followSnapshot(type,item),fields:item?Object.fromEntries(Object.entries(followFields(type,item)).map(([k,v])=>[k,String(v??'')])):old?.fields});
    let success=true;
    try{localStorage.setItem(followKey,JSON.stringify([...list.values()]));}catch{success=false;}
    dlg.close();
    syncAgenda();
    toast(success?(remove?'已移出跟进':'已保存到「我的跟进」'):'浏览器拒绝存储，修改仅在当前页面有效',!success);
  }
  form.onsubmit=e=>{e.preventDefault();save(false);};
  form.onclick=e=>{
    const b=e.target.closest('button');
    if(!b)return;
    if(b.value==='cancel')dlg.close();
    else if(b.value==='remove')save(true);
    else if(b.hasAttribute('data-day'))due.value=+b.dataset.day<0?'':agDay(+b.dataset.day);
  };
  stage.onchange=updateStage;
  updateStage();
  dlg.onclose=()=>dlg.remove();
  dlg.showModal();
}
window.addEventListener('storage',e=>{
  if(e.key===followKey||e.key===null){follows=readFollows();syncAgenda();}
});

// 所有日期按北京时间比较。日期精度不足时保留待核提示，不自行补一个截止时刻。
function agClock(value){
  if(!value||bidTime(value)==null)return '';
  return value.slice(11).replace(/^(\d):/,'0$1:');
}
function agStamp(value){
  return value&&bidTime(value)!=null?[agShort(value),agClock(value)].filter(Boolean).join(' '):'';
}
function bidNode(it){
  const state=bidStatus(it)[0],p=it.project||{};
  if(['closed','result','plan'].includes(state))return null;
  const options=[['fileEnd','领标'],['deadline','截标']];
  if(state==='check'&&bidTime(p.fileStart)===1)options.unshift(['fileStart','开始领标']);
  const next=options.filter(([key])=>[0,1].includes(bidTime(p[key]))&&!(key==='fileEnd'&&state==='held'))
    .map(([key,label])=>{
      const value=p[key],day=value.slice(0,10),clock=agClock(value);
      return {key,label,day,clock,days:daysFromToday(day),sort:day+' '+(clock||'')};
    }).sort((a,b)=>a.sort.localeCompare(b.sort))[0];
  return next||null;
}
function agBidRow(r){
  const {it,topics}=r,p=it.project||{},[state,label]=bidStatus(it),node=bidNode(it);
  const status={check:label.includes('仅已领标者')?'仅已领标者 · 待核时点':'待核实',held:'仅已领标者',change:'变更待核',open:'可领标',plan:'意向'}[state]||label;
  const action=node?(node.key==='fileEnd'?'领标截止':node.key==='deadline'?'投标截止':'开始领标'):label;
  const hint=node?[state==='change'?'请核对更正或澄清原文':action,node.key!=='deadline'&&agStamp(p.deadline)?'截标 '+agStamp(p.deadline):''].filter(Boolean).join(' · '):label;
  const amount=(p.amount||'').replace(/(\.\d*?[1-9])0+(?=\s*[万亿]?元)|\.0+(?=\s*[万亿]?元)/g,'$1');
  const direction=(topics||[]).map(t=>projectTopics[t]?.[0]).filter(Boolean)[0];
  return {type:'bid',id:it.id,item:it,day:node?.day,clock:node?.clock,sort:node?.sort||'9999',
    status,tone:state==='open'?'good':'warn',hint:[hint,amount,direction].filter(Boolean).join(' · '),
    title:zhTitle(it),url:safeUrl(p.primary)||safeUrl(it.url),state};
}
function agEventRow(ev){
  return {type:'event',id:ev.id,title:ev.name,day:ev.start_date,sort:ev.start_date,clock:'',item:ev,
    status:'会议',tone:'blue',hint:[ev.city,ev.kind].filter(Boolean).join(' · '),url:safeUrl(ev.url)};
}
function agPersonalRow(rec){
  const {type,id,item,due,stage,changed}=rec;
  const title=agTitle(type,item);
  let hint='',url='';
  if(item&&type==='bid'){
    const p=item.project||{};
    hint=[bidStatus(item)[1],p.fileEnd&&'领标至 '+agStamp(p.fileEnd),p.deadline&&'截标 '+agStamp(p.deadline)].filter(Boolean).join(' · ');
    url=safeUrl(p.primary)||safeUrl(item.url);
  }else if(item&&type==='event'){
    hint=item.pending||item.dateConflict?'会期待核实':(item.archived||(item.end_date||item.start_date)<cnDay()?'已结束':item.start_date+' · '+item.city);
    url=safeUrl(item.url);
  }else if(item){
    hint=[item.contact?.phone||item.contact?.email,item.role].filter(Boolean).join(' · ');
    url=safeUrl(item.website);
  }
  const flag=changed?(item?'信息变更':'已移出'):stage===2?'已完成':agDue(rec)?(due<cnDay()?'已逾期':'今日跟进'):{bid:'招采',event:'会议',company:'企业'}[type];
  return {type,id,item,title,day:due,hint,url,status:flag,tone:changed||agDue(rec)?'warn':'blue',personal:true,changes:rec.changes};
}
function agRow(row){
  const {day,type,id,item,title,status,tone,hint,url,clock,personal}=row;
  const d=daysFromToday(day);
  const when=d===0?'今天':d===1?'明天':d===null?'待定':agShort(day);
  const sub=clock||(!day?'未设时间':d<0?day.slice(0,4)+' 年':d===0?'时点待核':d===1?agShort(day):d+' 天后');
  const detail=type==='bid'?'proj-read':type==='company'?'open-company':'ag-event';
  const timeText=personal&&!day?'未排期':when;
  return `<div class="ag-row" data-row="${esc(type+':'+id)}">
    <div class="ag-time ${day&&d<=1?'urgent':''}"><b>${esc(timeText)}</b><span>${esc(personal&&d===0?'跟进':type==='event'&&d===0?'开幕':sub)}</span></div>
    <div class="ag-main">
      <div class="ag-name"><span class="ag-tag ${tone}">${esc(status)}</span><button data-act="${detail}" data-id="${esc(id)}" title="${esc(title)}" ${!item?'disabled':''}>${esc(title)}</button></div>
      <div class="ag-hint" title="${esc(hint)}">${esc(hint)}</div>
      ${diffMarkup(row.changes)}
    </div>
    <div class="ag-ops">${url?`<a target="_blank" rel="noopener noreferrer" href="${esc(url)}" aria-label="${type==='bid'?'公告原文':'官网'}" title="${type==='bid'?'公告原文':'官网'}">${icon('ext')}</a>`:''}
      ${followButton(type,id)}</div>
  </div>`;
}
function agFreshness(){
  const meta=S.meta||{},logs=meta.sources||[];
  const direct=logs.filter(x=>/^项目追踪 · (国能 e 招|中国政府采购网检索|政采云采购意向公示)$/.test(x.source));
  const meetings=logs.filter(x=>x.source?.startsWith('会议 · '));
  const failures=[...direct,...meetings].filter(x=>x.status!=='ok');
  const stamp=String(meta.project_fetch||meta.last_fetch||'');
  const t=Date.parse(stamp.replace(/(T\d\d:\d\d(?::\d\d(?:\.\d+)?)?)$/,'$1+08:00'));
  const known=Number.isFinite(t)&&t<=Date.now();
  const last=known?new Date(t+28800000).toISOString().slice(5,16).replace('T',' '):'时间未知';
  const stale=!known||Date.now()-t>864e5;
  const score=(arr,total)=>arr.length?arr.filter(x=>x.status==='ok').length+'/'+total:'未记录';
  return `<details class="ag-source"><summary>采集于 ${esc(last)} · 北京时间
    ${stale?'<span>请复核时效，截止时间以公告为准</span>':''}${failures.length?`<span>${failures.length} 个来源异常</span>`:''}</summary>
    <div>招采直连正常 ${score(direct,3)}　会议巡检正常 ${score(meetings,meetings.length)}。${known?'':'采集时间无法确认。'}可领标状态按已收录公告计算，请以原发布页为准。</div>
    ${failures.map(x=>`<div>${esc(x.source.split(' · ').pop())} · ${esc(x.error||'本次未完整抓取')}</div>`).join('')}
    <div class="ag-links"><a href="https://www.ccgp.gov.cn/" target="_blank" rel="noopener noreferrer">中国政府采购网 ↗</a>
      <a href="https://www.chnenergybidding.com.cn/bidweb/001/001002/moreinfo.html" target="_blank" rel="noopener noreferrer">国能 e 招 ↗</a>
      <a href="https://bulletin.cebpubservice.com/" target="_blank" rel="noopener noreferrer">招标公共服务平台 ↗</a></div></details>`;
}
function agAside(topic,events){
  const first=events[0],cos=targetCompanies(topic),verified=cos.filter(isVerifiedContact).length;
  const focus=[['cap','灭火微胶囊'],['mof','MOF 材料'],['silica','硅球与封装'],['ps','PS 导电微球']];
  return `<aside class="ag-aside">
    <div class="ag-feature">
      <div class="ag-line"><strong>${icon('calendar')} ${first?.daysLeft<0?'正在举行':'下一场会议'}</strong>
        <button data-act="proj-events" data-v="${topic}">全部 ${events.length} 场 ${icon('chevR')}</button></div>
      ${first?`<div class="ag-dates"><b>${esc(agShort(first.start_date))}</b><span>${first.daysLeft<0?'进行中':first.daysLeft===0?'今天开幕':'距开幕 '+first.daysLeft+' 天'}</span></div>
      <button class="ag-event-name" data-act="ag-event" data-id="${esc(first.id)}">${esc(first.name)}</button>
      <div class="ag-place">${esc(first.start_date.slice(0,4))} 年 · ${esc(first.city)}</div>
      ${first.focus?`<p class="ag-focus" title="${esc(first.focus)}">${esc(first.focus)}</p>`:''}
      <div class="ag-links"><button data-act="ag-ics" data-id="${esc(first.id)}">${icon('plus')} 加日历</button>
      <button data-act="ag-related" data-id="${esc(first.id)}">同方向企业 ${icon('chevR')}</button>${followButton('event',first.id)}</div>`
      :'<p>此方向暂无已核实会期</p><button data-act="proj-events" data-v="all">查看全部方向 →</button>'}
    </div>
    <div class="ag-contacts">
      <div class="ag-line"><strong>${icon('building')} 企业对接</strong><button data-act="proj-cos" data-v="${topic}">${topic==='all'?'全部':'本方向'} ${cos.length} 家 ${icon('chevR')}</button></div>
      <div class="ag-hint">${verified} 家有已核渠道 · ${targetCompanies(topic,true).length} 家国内下游及合作方</div>
      <div class="ag-groups">${focus.map(([id,name])=>`<button data-act="proj-cos" data-v="${id}"><i></i>${name}<b>${targetCompanies(id).length}</b></button>`).join('')}</div>
    </div>
  </aside>`;
}

function agendaData(topic){
  const bids=bidRows(topic).filter(r=>r.cd).map(agBidRow),events=upcomingEvents(topic);
  const near=bids.filter(r=>r.day&&r.day>=cnDay()&&r.day<=agDay(14)&&r.state!=='held');
  for(const e of events)if(e.daysLeft>=0&&e.daysLeft<=14)near.push(agEventRow(e));
  const order=(a,b)=>a.sort.localeCompare(b.sort);
  const mine=agFollowList(),todo=mine.filter(r=>r.stage!==2);
  return {events,near:near.sort(order),window:bids.filter(r=>inBidWindow(r.item)).sort(order),
    open:bids.filter(r=>r.state==='open').sort(order),plan:bids.filter(r=>r.state==='plan'),
    verify:bids.filter(r=>['check','change'].includes(r.state)).sort(order),
    held:bids.filter(r=>r.state==='held').sort(order),
    todo,follow:mine.filter(r=>(r.stage===2)===agendaUI.finished).map(agPersonalRow)};
}
function renderAgenda(topic='all'){
  const data=agendaData(topic),tab=agendaUI.tab,personal=tab==='follow',rows=data[tab];
  const due=data.todo.filter(agDue).length,updates=data.todo.filter(r=>r.changed).length;
  const tabs=[['near','两周内'],['window','截标 7–14 天'],['open','可领标'],['verify','待核实'],['plan','采购意向'],['held','已过领标期']];
  const visible=agendaUI.more?rows:rows.slice(0,4);
  const label={window:'仅含仍可领标且距截标 7–14 天的项目',held:'仅供已领标者核对投标截止时间',plan:'预计采购月份不等于投标截止日期',verify:'原文核实后再决定是否备标'}[tab];
  const inProject=S.mode==='projects';
  const current=topic==='all'?'全部方向':projectTopics[topic][0];
  const listAction='proj-pulse-bid';
  const chooser='<select class="ag-topic" aria-label="日程方向">'+Object.entries({all:'全部方向',cap:'灭火微胶囊',mof:'MOF 材料',silica:'硅球',ps:'PS 微球',beads:'微球材料',equip:'工艺设备'})
    .map(([k,v])=>`<option value="${k}" ${k===topic?'selected':''}>${v}</option>`).join('')+'</select>';
  return `<section class="ag-board" data-topic="${esc(topic)}" aria-label="调研日程">
    <div class="ag-content">
      <div class="ag-line ag-heading">
        <div><h2>${personal?'我的跟进':'调研日程'}</h2>${personal?'<small>仅此浏览器 · 全部方向</small>':chooser+(tab==='near'?`<small>${agShort(agDay())} – ${agShort(agDay(14))}</small>`:'')}</div>
        <button class="ag-mine" data-act="ag-tab" data-v="${personal?'near':'follow'}">${icon(personal?'chevL':'check')}${personal?'返回日程':'我的跟进 '+data.todo.length}${!personal&&due?`<b>${due} 到期</b>`:''}${!personal&&updates?`<b>${updates} 变更</b>`:''}</button>
      </div>
      ${agFreshness()}
      ${personal?`<div class="ag-tabs"><button data-act="ag-done" data-v="0" aria-pressed="${!agendaUI.finished}">跟进中 ${data.todo.length}</button>
        <button data-act="ag-done" data-v="1" aria-pressed="${agendaUI.finished}">已完成</button></div>`:
        `<div class="ag-tabs">${tabs.map(([id,label])=>`<button data-act="ag-tab" data-v="${id}" aria-pressed="${tab===id}">${label} <b>${data[id].length}</b></button>`).join('')}</div>`}
      ${label?`<div class="ag-note">${label}</div>`:''}
      <div aria-live="polite">${visible.map(agRow).join('')||`<div class="ag-empty">${icon(personal?'check':'calendar')}
        ${personal?(agendaUI.finished?'暂无已完成事项':'在招采、会议或企业旁点击「跟进」，即可安排下次处理日期。'):'当前快照暂无匹配事项'}
        ${personal?'':`<button data-act="${listAction}" data-v="all">查看${esc(current)}招采 →</button>`}</div>`}</div>
      ${rows.length>4?`<button class="ag-more" data-act="ag-more">${agendaUI.more?'收起':'再看 '+(rows.length-4)+' 项 ↓'}</button>`:''}
      <div class="ag-footer">${personal?'<span>点击进度即可修改日期或移出清单</span>':`<button data-act="${listAction}" data-v="${tab==='near'?'all':tab}">查看招采列表 ${icon('chevR')}</button>
        <button data-act="ag-export" data-v="${tab}" ${!rows.length?'disabled':''}>${icon('download')} 导出当前清单</button>
        <button data-act="ag-bid-calendar" ${data.open.length?'':'disabled'}>${icon('calendar')} 备标日历</button>
        ${inProject?'<button data-act="proj-export-bids">备标 CSV</button><button data-act="proj-export-allbids">全量 CSV</button>':''}`}</div>

    </div>
    ${agAside(topic,data.events)}
  </section>`;
}
function agendaAction(el){
  const {act,id,v,kind}=el.dataset;
  const board=document.querySelector('.ag-board'),topic=board?.dataset.topic||'all';
  switch(act){
    case 'ag-follow':editFollow(kind,id);return;
    case 'ag-tab':agendaUI.tab=v;agendaUI.finished=false;agendaUI.more=false;break;
    case 'ag-more':agendaUI.more=!agendaUI.more;break;
    case 'ag-done':agendaUI.finished=v==='1';agendaUI.more=false;break;
    case 'ag-ics':exportCalendar('all',false,id);return;
    case 'ag-bid-calendar':exportCalendar(topic,true);return;
    case 'ag-related':openTargetCompaniesModal('all',id);return;
    case 'ag-event':openEventsModal('all',id);return;
    case 'ag-export':{
      if(v==='follow')return;
      const rows=agendaData(topic)[v];
      if(!rows?.length)return;
      const csv=[['节点日期','时间（北京）','状态','名称','下一节点及说明','领标截止','投标截止','预计采购月','金额','来源链接']];
      for(const row of rows){
        const p=row.item.project||{};
        csv.push([row.day,row.clock,row.status,row.title,row.hint,p.fileEnd,p.deadline,p.planMonth,p.amount,row.url]);
      }
      dl(`调研日程_${projectTopics[topic][0]}_${cnDay()}.csv`,'\uFEFF'+csv.map(row=>row.map(csvField).join(',')).join('\r\n'),'text/csv;charset=utf-8');
      return;
    }
    default:return;
  }
  syncAgenda();
  const btn=[...document.querySelectorAll('.ag-board [data-act]')].find(b=>b.dataset.act===act&&b.dataset.v===v);
  btn?.focus({preventScroll:true});
}

// 页面长时间打开时，在本地重新判断已到的节点，不触发抓取或消息发送。
function refreshAgendaTime(){
  const host=document.querySelector('.ag-board');
  if(!host||document.hidden||document.querySelector('.ag-edit[open]'))return;
  syncMorningSummary();
  const panel=document.createElement('div');
  panel.innerHTML=renderAgenda(host.dataset.topic);
  const other=panel.firstElementChild;
  other.querySelector('.ag-source').open=host.querySelector('.ag-source').open;
  if(host.isEqualNode(other))return;
  const active=document.activeElement;
  const followFocus=host.contains(active)?[...host.querySelectorAll('button,a,select,summary')].indexOf(active):-1;
  host.replaceWith(other);
  if(followFocus>=0)other.querySelectorAll('button,a,select,summary')[followFocus]?.focus({preventScroll:true});
}
if(typeof document!=='undefined'&&document.addEventListener){
  document.addEventListener('visibilitychange',refreshAgendaTime);
  window.setInterval?.(refreshAgendaTime,60000);
}
