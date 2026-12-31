'use strict';
const $ = id => document.getElementById(id);
const page = $('page');
const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
}[c]));
const pct = v => v == null ? '—' : (v>0?'+':'')+(v*100).toFixed(2)+'%';
const num = v => v == null ? '—' : Number(v).toLocaleString('zh-CN',{maximumFractionDigits:2});
const colored = v => `<strong class="${v>0?'up':'down'}">${pct(v)}</strong>`;
const labels = {success:'已完成',running:'运行中',incomplete:'未完成',queued:'等待中',
  failed:'失败',cancelled:'已取消',cancelling:'取消中',pending:'待执行'};
const pill = s => `<span class="pill ${esc(s)}">${labels[s] || '未知状态'}</span>`;
const fmt = t => new Date(t).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const created = id => fmt(id.replace(/^backtest-(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)\d+Z$/,'$1-$2-$3T$4:$5:$6Z'));
// Month helpers shared by the signal-record calendar and the paper-account operation log.
function shiftMonth(ym, delta){
  const [y, m] = ym.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1 + delta, 1)).toISOString().slice(0, 7);
}
const monthLabel = ym => `${ym.slice(0, 4)} 年 ${Number(ym.slice(5))} 月`;
// Monday-first month grid. marks maps each marked day (YYYY-MM-DD) to its data;
// cell(dayOfMonth, day, data, isSelected) returns the markup for a marked day.
function monthCalendarCells(month, marks, selectedDay, cell){
  const [y, m] = month.split('-').map(Number);
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
  const count = new Date(Date.UTC(y, m, 0)).getUTCDate();
  let cells = ['一','二','三','四','五','六','日'].map(w => `<span class="log-week">${w}</span>`).join('');
  cells += '<span></span>'.repeat(lead);
  for (let d = 1; d <= count; d++) {
    const day = `${month}-${String(d).padStart(2, '0')}`;
    cells += marks.has(day) ? cell(d, day, marks.get(day), day === selectedDay) : `<span class="log-day">${d}</span>`;
  }
  return cells;
}
const selected=new Set();
let opts, runs=[], jobs=[], dispose, route='', version=0, active=false;
function accounts(r){
  if(r.batch)return [];
  return r.cases.flatMap(c=>c.periods?
    c.periods.filter(w=>w.status==='success').map(w=>({...c,metrics:w,period:w.period,
      run:r,id:r.id+'/'+c.key+'~'+w.period})):
    c.status==='success'?[{...c,run:r,id:r.id+'/'+c.key}]:[]);
}
const cases = () => runs.flatMap(accounts);
const accountName=c=>c.key+(c.period?' · 第 '+c.period+' 段':'');
const accountRange=c=>c.period?esc(c.metrics.actual_start)+' 至 '+esc(c.metrics.actual_end):range(c.run);
const find = id => cases().find(c=>c.id===id);
const range = r => esc(r.options.actual_start)+' 至 '+esc(r.options.actual_end);
const link = (c,label) => `<a href="#case/${esc(c.id)}">${label}</a>`;
function notice(msg=''){
  $('notice').textContent=msg;
  $('notice').hidden=!msg;
}
function jobList(all){
  const data=all?jobs:jobs.filter(j=>['running','queued','cancelling'].includes(j.status));
  if(!data.length)return all?'<section class="empty">还没有网页任务，前往「<a href="#new">新建回测</a>」开始。</section>':'';
  return `<section><div class="row"><h2>${all?'最近任务':'正在执行与排队'}</h2>${all?'':'<a href="#jobs">任务队列 →</a>'}</div>`+
    data.map(j=>{
      const r=runs.find(r=>r.id===j.run_id);
      return `<div class="list" data-job="${esc(j.id)}"><div class="row"><b>${esc(j.label)}</b>${pill(j.status)}</div>
      <div class="row"><small>${fmt(j.created*1000)} · ${esc(j.stage)} ${j.status==='running'?j.progress+'%':''}</small>
      ${['running','queued'].includes(j.status)?`<button class="danger subtle" data-cancel="${esc(j.id)}">取消任务</button>`:
        r?`<a href="#${r.batch?'batch':r.options.periods?'periods':'run'}/${encodeURIComponent(r.id)}">查看结果 →</a>`:!j.screening&&!j.combination&&j.status==='success'?'<small>结果已清理</small>':''}</div>
      ${j.status==='running'?`<progress value="${j.progress}" max="100"></progress>`:''}
      ${j.combination?`<a href="#combinations/${encodeURIComponent(j.id)}">查看组合研究 →</a>`:''}
      ${j.daily?'<a href="#factor/daily">查看研究日报 →</a>':''}
      ${j.screening?`<a href="#factor/screen/${encodeURIComponent(j.id)}">查看自动筛选 →</a>`:''}
      ${j.seconds!=null?`<small>用时 ${num(j.seconds)} 秒 · 峰值 ${num(j.peak_mb)} MiB${j.status==='running'&&j.progress>=5&&j.progress<99?' · 预计剩余约 '+Math.ceil(j.seconds*(100-j.progress)/j.progress/60)+' 分钟':''}</small>`:''}
      ${j.error?`<p class="error">${esc(j.last_stage)} · ${esc(j.error)}</p>`:''}
      ${!j.daily&&!j.screening&&!j.combination&&['failed','cancelled'].includes(j.status)?`<div class="tools">
        <a href="#retry/${encodeURIComponent(j.id)}">修改参数</a><button class="subtle" data-retry="${esc(j.id)}">重新运行</button></div>`:''}</div>`;
    }).join('')+'</section>';
}
function defaultRunName(configs){
  const first=configs[0], code=first.portfolio.universe;
  const pool=configs.every(c=>c.portfolio.universe===code)?opts.universes[code]||code:'跨股票池';
  if(configs.length>1)return pool+' · 方案对比';
  const model=first.strategies[0].name;
  const title=first.strategies.length>1?'组合策略':opts.models[model]?.title||model;
  return pool+' · '+(title.length>8?title.slice(0,7)+'…':title);
}
const runTitle=r=>r.name||defaultRunName(r.cases.map(c=>c.config));
const isMulti=r=>r.options.periods?.length>1;
const historyTab=r=>r.batch||isMulti(r)?'robust':'normal';
function periodPicks(c,id){
  const rows=c.periods.map(w=>{
    const key=id+'~'+w.period, ready=w.status==='success';
    return `<label class="periodPick">
      <input type="checkbox" data-pick="${key}" aria-label="对比 ${esc(c.key)} 第 ${w.period} 段"
        ${ready?'':'disabled'} ${selected.has(key)?'checked':''}>
      <span>第 ${w.period} 段<small>${esc(w.actual_start||w.start)} 至 ${esc(w.actual_end||w.end)}</small></span>
      ${ready?colored(w.net_return):pill(w.status)}</label>`;
  });
  const more=rows.length>3?`<details data-periods="${esc(id)}" ${c.periods.slice(3).some(w=>selected.has(id+'~'+w.period))?'open':''}>
    <summary>其余 ${rows.length-3} 个区间</summary>${rows.slice(3).join('')}</details>`:'';
  return `<div class="periodPicks"><div class="row"><small>勾选区间对比</small><small>累计净收益</small></div>
    ${rows.slice(0,3).join('')}${more}</div>`;
}
function card(r){
  const windows=r.options.periods;
  const multiple=!r.batch&&(r.cases.length>1||!!windows);
  const dates=`<span>${isMulti(r)?(r.batch?'':'时间区间分析 · ')+windows.length+' 个独立区间':'回测区间'}</span>
    <time>${esc(r.options.actual_start)}</time> 至 <time>${esc(r.options.actual_end)}</time>`;
  const body=r.cases.map(c=>{
    const id=r.id+'/'+c.key, p=c.config.portfolio;
    const success=c.status==='success';
    const strategies=c.config.strategies.map(s=>opts.models[s.name]?.title||s.name).join(' + ');
    const deletable=['success','incomplete'].includes(r.status);
    const pick=success&&!windows?`<label class="check"><input type="checkbox" data-pick="${esc(id)}" aria-label="对比 ${esc(c.key)}" ${selected.has(id)?'checked':''}>对比</label>`:'';
    const title=`<div class="caseTitle"><h3>${esc(c.key)}</h3>
      <small>${esc(strategies)}</small><small>${esc(opts.universes[p.universe])} · 每 ${esc(p.interval)} 日调仓</small></div>`;
    return `<div class="swipe" data-id="${esc(id)}">
      ${deletable?`<button class="removeCase" data-delete="${esc(id)}" tabindex="-1" aria-hidden="true">删除</button>`:''}
      <div class="swipeSurface">
      ${r.batch?`<a class="caseLink" href="#batch/${encodeURIComponent(r.id)}"><div class="caseTitle"><h3>${esc(strategies)} · 稳健性报告</h3>
        <small>${batchCountLabel(r.batch.groups,r.batch.control)} × ${windows.length} 段 · ${r.batch.completed} 次成功${r.batch.failed?' · '+r.batch.failed+' 次失败':''}</small>${r.batch.summary?studyCard(r):''}</div>
        <span aria-hidden="true">›</span></a>`:windows?`<a class="caseLink" href="#periods/${encodeURIComponent(r.id)}">${title}
        <div class="caseReturn"><small>完成区间</small>${c.periods.filter(w=>w.status==='success').length} / ${windows.length}</div><span aria-hidden="true">›</span></a>`:
        success?`<a class="caseLink" href="#case/${esc(id)}">${title}
        <div class="caseReturn"><small>累计净收益</small>${colored(c.metrics.net_return)}</div><span aria-hidden="true">›</span></a>`:
        `<div class="row">${title}${pill(c.status)}</div>${c.error?`<p class="error">${esc(c.error)}</p>`:''}`}
      ${route==='history'&&c.periods&&!r.batch?periodPicks(c,id):''}
      <div class="caseTools">${r.batch?'':windows?`<a href="#periods/${encodeURIComponent(r.id)}">查看区间汇总 →</a>`:pick}
        ${!multiple?`<button class="subtle" data-copy="${esc(r.id)}">${r.batch?'复用分析设置':'复用参数'}</button>
        <button class="subtle star" aria-pressed="${r.favorite}" data-favorite="${esc(r.id)}">${r.favorite?'★ 已收藏':'☆ 收藏'}</button>`:''}
        <button class="subtle caseMore" aria-label="${esc(c.key)} 更多操作" data-more="${esc(id)}">•••</button>
      </div></div></div>`;
  }).join('');
  return `<section class="experiment" data-run="${esc(r.id)}">
    <div class="runHeader">
      <div class="runTop"><h2 class="runName" title="${esc(runTitle(r))}">${esc(runTitle(r))}</h2>
      <button class="subtle renameRun" data-rename="${esc(r.id)}" aria-label="编辑回测名称和备注">
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">
          <path d="M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zM14 6l4 4M13 21h8"/>
        </svg>
      </button></div>
    ${windows?`<a class="runDates" href="#${r.batch?'batch':'periods'}/${encodeURIComponent(r.id)}">${dates} ›</a>`:`<div class="runDates">${dates}</div>`}
    <div class="runMeta"><small>基准 ${esc(benchmarkName(activeBenchmark(r)))}</small><small>创建于 ${created(r.id)}${multiple&&r.cases.length>1?` · ${r.cases.length} 个方案`:''}</small>${pill(r.status)}</div></div>
    ${r.note?`<p class="note">${esc(r.note)}</p>`:''}
    ${body}
    ${multiple?`<div class="tools runTools"><button class="subtle" data-copy="${esc(r.id)}">${windows?'复用分析设置':'复用全部参数'}</button>
      <button class="subtle star" aria-pressed="${r.favorite}" data-favorite="${esc(r.id)}">${r.favorite?'★ 已收藏':'☆ 收藏'}</button>
      ${r.comparison?`<a href="${reportURL(r)}">${windows?'区间报告':'对比报告'} ↗</a>
      <a href="${reportURL(r,'',true)}" download>导出</a>`:''}</div>`:''}
    </section>`;
}
function reveal(row,open){
  if(!row)return;
  row.classList.toggle('revealed',open);
  const button=row.querySelector('.removeCase');
  if(button){
    button.tabIndex=open?0:-1;
    button.setAttribute('aria-hidden',String(!open));
  }
  row.querySelector('.swipeSurface').style.transform='';
}
function closeSwipe(except){
  for(const row of page.querySelectorAll('.revealed'))if(row!==except)reveal(row,false);
}
let drag, suppressed;
document.addEventListener('pointerdown',e=>{
  suppressed=null;
  const row=e.target.closest('.swipe');
  closeSwipe(row);
  if(!row?.querySelector('.removeCase')||!e.isPrimary||e.button!==0||e.target.closest('button,input,label,summary'))return;
  drag={row,x:e.clientX,y:e.clientY,id:e.pointerId,open:row.classList.contains('revealed')};
});
page.addEventListener('pointermove',e=>{
  if(!drag||drag.id!==e.pointerId)return;
  const {row,x,y,open}=drag, dx=e.clientX-x, dy=e.clientY-y;
  if(!drag.active){
    if(Math.abs(dx)+Math.abs(dy)<9)return;
    if(Math.abs(dx)<Math.abs(dy)*1.3){drag=null;return;}
    drag.active=true;
    row.setPointerCapture(e.pointerId);
    row.classList.add('dragging');
  }
  drag.offset=Math.max(0,Math.min(76,(open?76:0)-dx));
  row.querySelector('.swipeSurface').style.transform='translateX(-'+drag.offset+'px)';
});
function endSwipe(e){
  if(!drag||drag.id!==e.pointerId)return;
  const {row,active,offset,open}=drag;
  drag=null;
  if(!active)return;
  row.classList.remove('dragging');
  reveal(row,e.type==='pointercancel'?open:offset>=38);
  suppressed=row;
}
document.addEventListener('pointerup',endSwipe);
document.addEventListener('pointercancel',endSwipe);
page.addEventListener('click',e=>{
  const row=e.target.closest('.swipe');
  if(!row||e.target.closest('.removeCase'))return;
  if(row===suppressed||row.classList.contains('revealed')){
    e.preventDefault();e.stopPropagation();
    if(row!==suppressed)reveal(row,false);
    suppressed=null;
  }
},true);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeSwipe();});

async function updateRun(r,el,body){
  const updated=await api('runs/'+r.id+'/notes',body);
  Object.assign(runs.find(item=>item.id===r.id)||r,updated);
  if($('search'))$('search').oninput();
  else el.outerHTML=card(r);
}
function editRun(r,el){
  const dialog=$('editor');
  $('name').placeholder=defaultRunName(r.cases.map(c=>c.config));
  $('name').value=r.name;$('note').value=r.note;
  $('noteError').textContent='';
  $('cancelNotes').onclick=()=>dialog.close();
  dialog.querySelector('form').onsubmit=async event=>{
    event.preventDefault();
    $('saveNotes').disabled=true;
    try{
      await updateRun(r,el,{name:$('name').value,note:$('note').value});
      dialog.close();
    }catch(e){$('noteError').textContent=e.message;}
    finally{$('saveNotes').disabled=false;}
  };
  dialog.showModal();
}
function caseOptions(b){
  const row=b.closest('.swipe'), [run,key]=row.dataset.id.split('/');
  const r=runs.find(x=>x.id===run), dialog=$('caseOptions');
  const target=r.cases.find(c=>c.key===key);
  if(b.dataset.more&&!r.batch&&target?.status==='success'){
    dialog.innerHTML=`<h2 id="optionTitle">${esc(runTitle(r))}</h2><p>方案 ${esc(key)}</p>
      <div class="caseMenu">
        <a class="btn primary" href="#study/${run}/${key}">稳健性分析</a>
        <a class="btn" href="#new/${run}/${key}">复用方案参数</a>
        <button type="button" id="menuRemove" class="danger">删除方案</button>
        <button type="button" class="subtle" id="dismiss">取消</button>
      </div>`;
    $('dismiss').onclick=()=>dialog.close();
    $('menuRemove').onclick=()=>{dialog.close();caseOptions(row.querySelector('[data-delete]'));};
    $('menuRemove').disabled=!row.querySelector('[data-delete]');
    dialog.showModal();
    return;
  }
  const blocked=r.favorite?'请先取消收藏，再删除方案。':
    !['success','incomplete'].includes(r.status)?'请等待回测结束后再删除。':'';
  const impact=r.batch?'将删除整批参数、全部区间结果和备注。':r.cases.length===1?'这是最后一个方案，整次回测的结果和备注将一并删除。':
    '仅删除这个方案的回测结果，其余方案和备注会保留。';
  dialog.innerHTML=`<h2 id="optionTitle">${r.batch?'删除整批测试？':'删除方案「'+esc(key)+'」？'}</h2>
    <p>${esc(runTitle(r))}</p><p>${range(r)} · ${created(r.id)} 创建</p>
    <p class="deleteInfo">${blocked||(!r.batch&&r.options.periods?'会删除此方案在全部 '+r.options.periods.length+' 个区间的结果。':'')+impact+'删除后无法恢复。'}</p>
    <p role="alert" class="error" id="deleteError"></p>
    <div class="row"><button id="dismiss" autofocus>取消</button>
      ${blocked?'':'<button class="confirmDelete" id="removeResult">确认删除</button>'}</div>`;
  $('dismiss').onclick=()=>dialog.close();
  const action=$('removeResult');
  if(action)action.onclick=async()=>{
    action.disabled=true;
    try{
      await api('runs/'+row.dataset.id+'/delete',{cases:r.cases.map(c=>c.key)});
      dialog.close();
      if($('search')){
        const search=$('search'), updated=await api('runs');
        if(!search.isConnected)return;
        setRuns(updated);
        $('search')?.oninput?.();
      }else await navigate();
    }catch(error){
      if(dialog.open){$('deleteError').textContent=error.message;action.disabled=false;}
      else notice(error.message);
    }
  };
  reveal(row,false);
  dialog.showModal();
}
function setRuns(data){
  runs=data;
  // A deleted multi-period case can have several selected accounts.
  for(const id of selected)if(!find(id))selected.delete(id);
  updatePicks();
}
function updatePicks(){
  const n=selected.size;
  $('pickBar').hidden=!n||!['home','history','run','periods'].includes(route);
  $('picked').textContent=n===1?'已选 1 个，再选 1 个':`已选 ${n} / ${opts.max_cases} 个`;
  $('comparePicks').disabled=n<2;
}
$('comparePicks').onclick=()=>location.hash='compare';
$('clearPicks').onclick=()=>{
  selected.clear();
  for(const box of page.querySelectorAll('[data-pick]'))box.checked=false;
  notice();
  updatePicks();
};
function historyCards(list=runs){
  return list.length?`<div class="deck">${list.map(card).join('')}</div>`:'<div class="empty">没有匹配的回测</div>';
}
// Keep the list filters when returning from a result or comparison.
const historyFilter={query:'',favorite:false,tab:null};
function matchesHistory(r,q){
  if(!q)return true;
  const code=activeBenchmark(r);
  const fields=[runTitle(r),r.note,r.batch?.study,r.options.analysis?.study,benchmarkName(code),code,range(r)];
  for(const w of r.options.periods??[])fields.push(w.start,w.end,w.actual_start,w.actual_end);
  for(const c of r.cases){
    const pool=c.config.portfolio.universe;
    fields.push(c.key,pool,opts.universes[pool]);
    for(const s of c.config.strategies)fields.push(s.name,opts.models[s.name]?.title);
  }
  return fields.join(' ').toLowerCase().includes(q);
}
function historyPage(id){
  const single=route==='run';
  const filter=single?{query:'',favorite:false}:historyFilter;
  if(!single){
    if(id==='multi')id='robust';
    if(['normal','robust'].includes(id))filter.tab=id;
    else filter.tab??=runs.length&&runs.every(r=>historyTab(r)==='robust')?'robust':'normal';
  }
  page.innerHTML=`<section class="hero">
      <div class="row">
        <div>
          <h1>回测管理</h1>
          <p>对比回测表现，检查参数与交易条件变化对收益的影响。</p>
        </div>
        <div class="tools"><a href="#trials">实验记录</a><a class="btn primary" href="#new">＋ 新建回测</a></div>
      </div>
    </section>
    <section class="manage-bar">
      <div class="row risk-header">
        ${single?'<a href="#history">← 查看全部回测</a>':`<div id="historyTabs" class="risk-tabs" role="tablist" aria-label="回测类型">
          <button type="button" role="tab" data-tab="normal" aria-controls="list">普通回测</button>
          <button type="button" role="tab" data-tab="robust" aria-controls="list">稳健性分析</button>
        </div>`}
        <div class="tools"><input class="search" type="search" id="search" placeholder="搜索名称、备注、方案、基准或日期" aria-label="筛选回测">
          <label class="check"><input type="checkbox" id="favorites">只看收藏</label>
          <button class="subtle" id="reindex" title="重新读取本地回测记录">刷新记录</button></div>
      </div>
    </section>
    <div id="list"></div>`;
  const search=$('search'), favorites=$('favorites');
  search.value=filter.query;
  favorites.checked=filter.favorite;
  function render(){
    filter.query=search.value;
    filter.favorite=favorites.checked;
    const q=filter.query.trim().toLowerCase();
    const matched=runs.filter(r=>(!single||r.id===id)&&(!filter.favorite||r.favorite)&&matchesHistory(r,q));
    if(single){
      replaceResults($('list'),historyCards(matched));
      return;
    }
    const list=matched.filter(r=>historyTab(r)===filter.tab);
    for(const el of $('historyTabs').querySelectorAll('button')){
      el.setAttribute('aria-selected',String(el.dataset.tab===filter.tab));
    }
    const empty=q||filter.favorite?'没有匹配的记录':filter.tab==='robust'?
      '暂无分析报告。在已完成的回测方案中点「•••」，选择「稳健性分析」。':
      '暂无普通回测';
    replaceResults($('list'),list.length?historyCards(list):managementEmpty(empty));
  }
  if(!single)$('historyTabs').onclick=e=>{
    const button=e.target.closest('button');
    if(!button)return;
    filter.tab=button.dataset.tab;
    window.history.replaceState(null,'','#history/'+filter.tab);
    notice();
    render();
  };
  $('reindex').onclick=async()=>{
    const updated=await api('runs/reindex',{});
    if(!search.isConnected)return;
    setRuns(updated);
    render();
  };
  favorites.onchange=search.oninput=render;
  render();
}
async function navigate(){
  const current=++version;
  cancelPageReads();
  try{
    return await renderRoute(current);
  }catch(error){
    if(current===version && error.name!=='AbortError')throw error;
  }
}
async function renderRoute(current){
  dispose?.(); dispose=null;
  for(const modal of document.querySelectorAll('dialog[open]'))modal.close();
  notice();window.scrollTo(0,0);
  const [name,id,key,group]=location.hash.slice(1).split('/');
  const initial=!route; // Startup already fetched options for the first route.
  route=name||'home';
  $('pickBar').hidden=true;
  const tab=['compare','run','periods','batch','study','trials','case','new','retry','split'].includes(route)?'history':route;
  for(const link of document.querySelectorAll('#homeLink, #primaryNav a')){
    const isCurrent=link.hash==='#'+tab;
    if(isCurrent)link.setAttribute('aria-current',route===tab?'page':'location');
    else link.removeAttribute('aria-current');
  }
  page.innerHTML='正在加载…';
  if(!initial&&['data','factor','combinations','new','retry','split','study'].includes(route)){
    const next=await api('options');
    if(current!==version)return;
    opts=next;
  }
  if(route==='new'||route==='retry'||route==='split'){
    if(current!==version)return;
    const timer=setInterval(()=>{
      if(!document.hidden)refreshModels();
    },5000);
    dispose=()=>clearInterval(timer);
  }
  if(['study','batch','trials'].includes(route)&&typeof studyForm!=='function'){
    page.innerHTML='<section>稳健性分析模块尚未加载，请在工作台更新并重启后刷新。<a href="#history">返回回测管理</a></section>';
    return;
  }
  if(route==='trials')return trialPage(current,id);
  if(route==='risk')return riskPage(current);
  if(route==='research'){
    const module=await import('/static/overview.js');
    if(current===version)return module.researchPage(current,id);
    return;
  }
  if(route==='combinations'){
    const module=await import('/static/combinations.js');
    if(current===version)return module.combinationPage(current,id);
    return;
  }
  if(route==='factor')return factorPage(current);
  if(route==='paper')return paperPage(current,id,key);
  if(route==='signals')return signalsPage(current,id,key);
  if(route==='new'&&!id)return buildForm();
  if(route==='retry'){
    const p=await api('jobs/'+encodeURIComponent(id)+'/options');
    if(current!==version)return;
    const draft={retryName:p.name,options:{...p,...p.trading},batch:p.batch,
      cases:Object.entries(p.config.cases).map(([key,config])=>({key,config}))};
    return p.batch||isMulti(draft)?studyForm(draft):buildForm(draft);
  }
  const data=await api('runs');
  if(current!==version)return;
  setRuns(data);
  if(route==='data')return qualityPage(id&&key?id+'/'+key:null);
  if(route==='split'){
    const c=find(id+'/'+key);
    if(!c||c.config.strategies.length<2)throw Error('找不到组合方案，请重新选择');
    if(group==='allocation')return allocationForm(c);
    return independentForm(c,Number(group||1));
  }
  if(route==='study'||route==='new'){
    const src=runs.find(r=>r.id===id);
    if(!src)throw Error('该实验已清理，无法复用');
    if(route==='study'||(!key&&historyTab(src)==='robust'))return studyForm(src,key);
    if(key&&src.batch){
      const groups=await api('runs/'+id+'/batch');
      if(current!==version)return;
      const group=groups.find(g=>g.key===key);
      if(!group)throw Error('找不到所选参数组合');
      const options={...src.options};
      if(src.batch.holdout)options.periods=options.periods.slice(0,-1);
      return buildForm({options,cases:[{key:src.cases[0].key,config:group.config}]});
    }
    if(key&&!src.cases.some(c=>c.key===key))throw Error('原方案已删除');
    return buildForm(key?{...src,cases:src.cases.filter(c=>c.key===key)}:src);
  }
  if(route==='batch'){
    const r=runs.find(x=>x.id===id);
    if(!r?.batch){page.innerHTML='<section>找不到这次批量测试。<a href="#history">返回历史</a></section>';return;}
    const [groups,analysis]=await Promise.all([api('runs/'+id+'/batch'),api('runs/'+id+'/robustness')]);
    if(current===version)return batchResults(r,groups,analysis);
    return;
  }
  if(route==='periods'){
    const r=runs.find(x=>x.id===id);
    if(r?.batch)return location.hash='batch/'+id;
    if(r?.options.periods)return key?periodComparison(r,Number(key)):periodSummary(r);
    page.innerHTML='<section>区间回测不可用。<a href="#history">返回历史</a></section>';
    return;
  }
  if(route==='case'&&!find(id+'/'+key)){page.innerHTML='<section>该方案不可用或已被清理。<a href="#history">返回历史</a></section>';return;}
  if(route==='case'&&find(id+'/'+key))return detail(find(id+'/'+key));
  if(route==='compare')return compare();
  if(route==='jobs'){
    page.innerHTML=`<section class="hero">
      <div class="row">
        <div>
          <h1>任务队列</h1>
          <p>最多同时运行一个回测。页面关闭后，服务器继续执行。</p>
        </div>
      </div>
    </section>
    <div id="queue"></div>`;
    return poll(true);
  }
  if(route==='history'||route==='run')return historyPage(id);
  const latest=runs.find(r=>accounts(r).length);
  const list=latest?accounts(latest):[];
  let remembered;
  if(latest?.options.periods){
    try{remembered=sessionStorage.getItem('homeAccount');}catch{}
  }
  const c=list.find(item=>item.id===remembered)||
    list.sort((a,b)=>(b.metrics.actual_end||'').localeCompare(a.metrics.actual_end||''))[0];
  page.innerHTML=`<div class="row overviewLink"><a href="#research">研究总览 →</a><small>候选、组合、模拟跟踪与待复核事项</small></div><div id="queue">${jobList(false)}</div>`+
    (c?hero(c)+chart(periodPicker(c)):runs[0]?.batch?'':'<section class="empty"><h2>开始第一次回测</h2><p>设置策略和时间区间，即可生成一份报告。</p><p><a class="btn primary" href="#new">＋ 新建回测</a></p></section>')+
    `<div class="row title"><h2>最近回测</h2><a href="#history">全部 →</a></div>`+
    historyCards(runs.slice(0,2));
  if(c)return homeChart(c,list);
}
let lastJobs='',lastQueue,timer,polling,lastDiskBytes=null,marketBusy=false,marketSync=null;
function schedulePoll(){
  clearTimeout(timer);
  if(!polling&&!document.hidden)timer=setTimeout(poll,(active||marketBusy)?2000:60000);
}
function poll(force=false){
  clearTimeout(timer);
  if(polling)return force?polling.then(()=>poll()):polling;
  polling=refresh().catch(error=>{
    if(error.name!=='AbortError')throw error;
  }).finally(()=>{
    polling=null;
    schedulePoll();
  });
  return polling;
}
async function refresh(){
  const data=await api('jobs',undefined,undefined,{pageRead:false});
  const statuses=JSON.stringify(data.jobs.map(j=>[j.id,j.status]));
  const changed=statuses!==lastJobs;
  const finished=data.jobs.some(j=>['success','failed','cancelled'].includes(j.status)&&
    !jobs.some(before=>before.id===j.id&&before.status===j.status));
  active=data.jobs.some(j=>['running','queued','cancelling'].includes(j.status));
  const wasMarketBusy=marketBusy;
  marketBusy=Boolean(data.market_busy);
  lastDiskBytes=typeof data.disk_bytes==='number'?data.disk_bytes:(data.disk==null?null:data.disk*2**20);
  jobs=data.jobs;
  $('health').textContent=data.free==null?'已连接':`内存可用 ${data.free} MiB · 磁盘剩余 ${marketSize(lastDiskBytes)}`;
  if(marketSync)marketSync(lastDiskBytes,marketBusy,wasMarketBusy);
  if(changed){
    lastJobs=statuses;
    if(route==='jobs'){
      const current=version;
      const updated=await api('runs');
      if(current!==version)return;
      runs=updated;
    }
    const batchFinished=route==='batch'&&data.jobs.some(j=>j.run_id===location.hash.split('/')[1]&&
      ['success','failed','cancelled'].includes(j.status)&&runs.find(r=>r.id===j.run_id)?.status==='running');
    if(finished&&(['home','periods'].includes(route)||batchFinished)&&!document.querySelector('dialog[open]'))return navigate();
    if(finished&&['history','run'].includes(route)){
      const current=version;
      const updated=await api('runs');
      if(current===version){
        setRuns(updated);
        $('search')?.oninput?.();
      }
    }
  }
  if($('queue')){
    const html=jobList(route==='jobs');
    if(lastQueue?.node!==$('queue')||lastQueue.html!==html){
      replaceResults($('queue'),html);
      lastQueue={node:$('queue'),html};
    }
  }
}
page.addEventListener('change',e=>{
  const id=e.target.dataset.pick;
  if(!id)return;
  if(e.target.checked&&selected.size>=opts.max_cases){e.target.checked=false;notice(`最多同时比较 ${opts.max_cases} 个方案`);return;}
  notice();
  if(e.target.checked)selected.add(id);else selected.delete(id);
  updatePicks();
});
page.addEventListener('click',async e=>{
  const b=e.target.closest('button');
  if(!b)return;
  notice();
  const d=b.dataset;
  if(d.rename)return editRun(runs.find(r=>r.id===d.rename),b.closest('.experiment'));
  if(d.more||d.delete)return caseOptions(b);
  if(d.favorite){
    const r=runs.find(x=>x.id===d.favorite);
    if(r.favorite&&!confirm('取消收藏后，过期清理可能会删除本次回测。继续吗？'))return;
    b.disabled=true;
    try{await updateRun(r,b.closest('.experiment'),{favorite:!r.favorite});}finally{b.disabled=false;}
  }
  if(d.retry){
    b.disabled=true;
    try{
      const payload=await api('jobs/'+d.retry+'/options');
      if(Object.keys(payload.config.cases).length>opts.max_cases){
        location.hash='retry/'+d.retry;
        return;
      }
      await enqueue(payload,b);
      await poll(true);
    }finally{b.disabled=false;}
  }
  if(d.copy){
    const source=runs.find(r=>r.id===d.copy);
    location.hash=(source&&historyTab(source)==='robust'?'study/':'new/')+d.copy;
  }
  if(d.remove){selected.delete(d.remove);await navigate();}
  if(d.edit)edit(b);
  if(d.cancel&&confirm('确认取消这次任务？')){
    await api('jobs/'+d.cancel+'/cancel',{});
    await poll(true);
  }
});
const navGroups=[...$('primaryNav').querySelectorAll('details')];
document.addEventListener('click',e=>{
  const summary=e.target.closest('#primaryNav summary');
  for(const group of navGroups){
    if(group!==summary?.parentElement)group.open=false;
  }
});
$('primaryNav').addEventListener('keydown',e=>{
  const group=e.target.closest('details[open]');
  if(e.key==='Escape'&&group){
    e.preventDefault();
    group.open=false;
    group.querySelector('summary').focus();
  }
});
window.addEventListener('unhandledrejection',e=>{
  if(e.reason?.name==='AbortError')e.preventDefault();
  else notice(e.reason.message);
});
window.addEventListener('hashchange',()=>{
  if(!opts)return;
  for(const group of navGroups)group.open=false;
  return navigate();
});
document.addEventListener('DOMContentLoaded',async()=>{
  opts=await api('options',undefined,undefined,{pageRead:false});
  try{await poll();}catch{ $('health').textContent='任务状态暂不可用，稍后重试'; }
  await navigate();
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)clearTimeout(timer);
    else {poll();if($('form'))refreshModels();}
  });
},{once:true});
