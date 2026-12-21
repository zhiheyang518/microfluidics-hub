// 静态站按条目保存个人改动，公开正文、个人状态和本地服务三者分开。
const readerStore='aimf_reader_v1',queryStore='aimf_queries_v1';
const articleKeys=['star','read','notes','col','date','title','sum','full_text','src','url'];
const translationKeys=['title_zh','card_summary','tldr','abstract_zh'];
let readerEdits=new Map(),readerWritable=true;
function setPreference(key,value){
  try{localStorage.setItem(key,value);return true;}
  catch{toast('浏览器无法保存，修改仅在当前页面有效',true);return false;}
}
// 个人补充的企业与公共名录分开，服务模式也不写回公共数据。
const companyStore='aimf_private_companies_v1';
function localCompanies(strict=false){
  try{
    const list=JSON.parse(localStorage.getItem(companyStore)||'[]');
    if(!Array.isArray(list))throw new Error();
    return list.filter(c=>c?.localOnly===true&&/^local_[a-z0-9]+$/.test(c.id)&&
      typeof c.name==='string'&&Array.isArray(c.topics)&&Array.isArray(c.products));
  }catch(err){
    if(strict)throw err;
    return [];
  }
}
function saveLocalCompany(company){
  try{
    localStorage.setItem(companyStore,JSON.stringify([company,...localCompanies(true)]));
    return true;
  }catch{
    toast('此浏览器无法保存企业，请检查存储权限或可用空间',true);
    return false;
  }
}
function readEdits(){
  const raw=localStorage.getItem(readerStore);
  if(raw===null)return null;
  const rows=JSON.parse(raw);
  if(!Array.isArray(rows))throw Error('个人记录异常');
  return new Map(rows.filter(x=>x&&typeof x.id==='string').map(x=>[x.id,x]));
}
function restoreEdits(){
  if(S.live||!S.items.length)return;
  try{
    const stored=readEdits();
    if(stored)readerEdits=stored;
    else{
      // 旧版整库缓存仅恢复收藏、已读和批注，不能反向覆盖新数据。
      const old=JSON.parse(localStorage.getItem('aimf_folo_v5')||'[]');
      const known=new Set(S.items.map(i=>i.id));
      if(Array.isArray(old))for(const x of old){
        if(!x||!known.has(x.id))continue;
        const row={id:x.id};
        if(x.star===true)row.star=true;
        if(x.read===true)row.read=true;
        if(typeof x.notes==='string'&&x.notes)row.notes=x.notes;
        if(Object.keys(row).length>1)readerEdits.set(x.id,row);
      }
    }
  }catch{
    readerWritable=false;
    toast('无法读取个人记录，当前页面仍可浏览',true);
    return;
  }
  const items=[],remaining=new Map(readerEdits);
  function merge(item,row){
    const patch={},ai={...item.ai};
    for(const k of articleKeys)if(typeof row[k]===typeof item[k])patch[k]=row[k];
    for(const k of translationKeys)if(typeof row.ai?.[k]==='string')ai[k]=row.ai[k];
    return normItem({...item,...patch,ai});
  }
  for(const it of S.items){
    const row=remaining.get(it.id);
    remaining.delete(it.id);
    if(!row?.deleted)items.push(row?merge(it,row):it);
  }
  for(const row of remaining.values()){
    if(row.createdHere===true&&!row.deleted&&typeof row.title==='string'&&/^[\w-]+$/.test(row.id))
      items.unshift(merge(normItem({id:row.id}),row));
  }
  S.items=items;
}
function persistStatic(deleted,ids,fields,aiKeys){
  if(!deleted.length&&!fields.length)return true;
  if(!readerWritable){toast('无法保存，本次修改仅在当前页面有效',true);return false;}
  try{
    const rows=readEdits()||new Map(readerEdits),updated=new Set([].concat(ids));
    for(const id of deleted)rows.set(id,{id,deleted:true});
    for(const it of S.items){
      if(!updated.has(it.id))continue;
      const row=rows.get(it.id)||{id:it.id},create=fields.includes('create');
      if(create)row.createdHere=true;
      for(const k of articleKeys)if(create||fields.includes(k))row[k]=it[k];
      for(const k of translationKeys)if(create||aiKeys.includes(k)){
        row.ai??={};row.ai[k]=it.ai[k];
      }
      rows.set(it.id,row);
    }
    if(!setPreference(readerStore,JSON.stringify([...rows.values()])))return false;
    readerEdits=rows;
    return true;
  }catch{toast('未能保存，请检查本机浏览器存储空间',true);return false;}
}

// 常用筛选以“上次确认的条目编号”为基准，旧资料新匹配也能被发现。
const watchDays=[0,7,30,180];
const watchBids=['all','open','active','window','plan','held','change','check','verify','result','closed'];
function watchFilter(src=track,q=S.q){
  const id=Object.hasOwn(projectTopics,src.id)?src.id:'all';
  const kind=Number.isInteger(src.kind)&&projectKinds[src.kind]?src.kind:0;
  const sub=PROJECT_SUBTRACKS[id]?.some(x=>x[0]===src.sub)?src.sub:'all';
  const bid=kind===2&&watchBids.includes(src.bid)?src.bid:'all';
  const days=watchDays.includes(src.days)?src.days:0;
  return {id,kind,sub,bid,days,noNoise:src.noNoise!==false,saved:src.saved===true,q:typeof q==='string'?q.trim():''};
}
function savedQueries(){
  try{
    const list=JSON.parse(localStorage.getItem(queryStore)||'[]');
    if(Array.isArray(list))return list.filter(x=>x&&typeof x.name==='string'&&x.filter&&Array.isArray(x.seen))
      .map(x=>({name:x.name.slice(0,48),filter:watchFilter(x.filter,x.filter.q||''),seen:x.seen.filter(k=>typeof k==='string')}));
  }catch{}
  return [];
}
function filterLabel(f){
  const route=PROJECT_SUBTRACKS[f.id]?.find(x=>x[0]===f.sub);
  const labels={window:'截标 7–14 天',open:'领标期内',active:'在招与待核',plan:'采购意向',check:'待核实',change:'公告变更',verify:'变更及待核',held:'仅已领标者',closed:'已结束',result:'结果公告'};
  return [projectTopics[f.id][0],f.sub!=='all'?route?.[1]:'',labels[f.bid]||projectKinds[f.kind],f.days?'近'+f.days+'天':'',f.saved?'已标有用':'',f.q].filter(Boolean).join(' · ');
}
function matchingQuery(list){
  const key=JSON.stringify(watchFilter());
  return list.findIndex(x=>JSON.stringify(x.filter)===key);
}
function watchBar(list,current,count,waiting){
  return `<section class="watch-bar" aria-label="常用筛选">
    <div class="watch-line"><strong>常用筛选</strong>
    ${list.map((x,n)=>`<span class="watch-chip">
      <button data-act="watch-open" data-v="${n}" aria-pressed="${n===current}" title="${esc(filterLabel(x.filter))}">${esc(x.name)}</button>
      <button data-act="watch-remove" data-v="${n}" aria-label="移除筛选 ${esc(x.name)}" title="移除筛选">×</button>
    </span>`).join('')}
    ${current<0?`<button data-act="watch-save" ${waiting?'disabled':''}>＋ 保存当前筛选</button>`:''}
    ${!list.length?'<span class="muted">保存项目列表的方向、时间和搜索词，方便下次查看。</span>':''}</div>
    ${current>=0&&!waiting?`<div class="watch-line"><span>${count?`有 ${count} 条新匹配，已排在前面`:'与上次确认相比，暂无新匹配'}</span>
      ${count?'<button data-act="watch-seen">确认全部新匹配</button>':''}</div>`:''}
    ${waiting?`<div class="watch-line">${S._bodyFailure?'正文未加载完整，搜索结果可能有遗漏。<button data-act="retry-body">重试</button>':'正在核对正文…'}</div>`:''}
  </section>`;
}
function watchAction(act,v){
  const list=savedQueries(),n=Number(v);
  if(act==='watch-open'){
    if(!list[n])return;
    const {q,...filter}=list[n].filter;
    clearTimeout(qt);
    Object.assign(track,filter,{limit:12});
    S.q=q;$('#q').value=q;
    agendaUI.tab=filter.kind===2&&['window','open','plan','verify','held'].includes(filter.bid)?filter.bid:'near';
    agendaUI.more=false;
  }else{
    if(act==='watch-remove'){
      if(!list[n]||!window.confirm('移除筛选“'+list[n].name+'”？资料和跟进记录会保留。'))return;
      list.splice(n,1);
    }else{
      if(S.q&&!S._bodiesLoaded){toast('正文未完整加载，请重试后再保存',true);return;}
      const seen=projectList().map(r=>r.it.id),index=matchingQuery(list);
      if(act==='watch-seen'){
        if(index<0)return;
        list[index].seen=seen;
      }else if(act==='watch-save'){
        if(index>=0)return;
        const filter=watchFilter();
        const name=window.prompt('为筛选取名，搜索词和匹配记录仅存当前浏览器',filterLabel(filter).slice(0,48))?.trim();
        if(!name)return;
        if(name.length>48||list.some(x=>x.name===name)){toast('名称重复或超过 48 字，请换一个名称',true);return;}
        list.push({name,filter,seen});
      }else return;
    }
    if(!setPreference(queryStore,JSON.stringify(list)))return;
  }
  render();
  document.querySelector('.watch-bar')?.scrollIntoView({block:'center'});
}
