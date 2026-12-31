'use strict';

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
  if($('list')?._refresh)$('list')._refresh();
  else if($('search'))$('search').oninput();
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
        if($('list')?._refresh)$('list')._refresh();
        else $('search')?.oninput?.();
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
function historyCards(list=runs, total=list.length){
  return list.length?`<div class="deck">${list.map(card).join('')}</div>${deckPager(list.length,total)}`:'<div class="empty">没有匹配的回测</div>';
}
// Keep the list filters when returning from a result or comparison.
const historyFilter={query:'',favorite:false,tab:null};
const _historyHaystack=new WeakMap();
function historySearchText(r){
  const code=activeBenchmark(r);
  const sig=`${r.name||''}\0${r.note||''}\0${code}`;
  const cached=_historyHaystack.get(r);
  if(cached&&cached.sig===sig)return cached.text;
  const fields=[runTitle(r),r.note,r.batch?.study,r.options.analysis?.study,benchmarkName(code),code,range(r)];
  for(const w of r.options.periods??[])fields.push(w.start,w.end,w.actual_start,w.actual_end);
  for(const c of r.cases){
    const pool=c.config.portfolio.universe;
    fields.push(c.key,pool,opts.universes[pool]);
    for(const s of c.config.strategies)fields.push(s.name,opts.models[s.name]?.title);
  }
  const text=fields.join(' ').toLowerCase();
  _historyHaystack.set(r,{sig,text});
  return text;
}
function matchesHistory(r,q){
  if(!q)return true;
  return historySearchText(r).includes(q);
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
  const search=$('search'), favorites=$('favorites'), listBox=$('list');
  search.value=filter.query;
  favorites.checked=filter.favorite;
  let limit=DECK_PAGE_SIZE, currentList=[], shownCount=0;
  function bindPager(){
    const more=listBox.querySelector?.('[data-deck-more]');
    const all=listBox.querySelector?.('[data-deck-all]');
    if(more)more.onclick=()=>{
      limit+=DECK_PAGE_SIZE;
      appendMore();
    };
    if(all)all.onclick=()=>{
      limit=currentList.length;
      appendMore();
    };
  }
  function appendMore(){
    const deck=listBox.querySelector?.('.deck');
    const next=Math.min(limit,currentList.length);
    if(!deck||next<=shownCount)return render();
    deck.insertAdjacentHTML('beforeend',currentList.slice(shownCount,next).map(card).join(''));
    shownCount=next;
    updateDeckPager(listBox,shownCount,currentList.length);
  }
  function render(resetLimit=false){
    if(resetLimit)limit=DECK_PAGE_SIZE;
    filter.query=search.value;
    filter.favorite=favorites.checked;
    const q=filter.query.trim().toLowerCase();
    const matched=runs.filter(r=>(!single||r.id===id)&&(!filter.favorite||r.favorite)&&matchesHistory(r,q));
    if(single){
      currentList=matched;
      shownCount=matched.length;
      replaceResults(listBox,historyCards(matched,matched.length));
      return;
    }
    const list=matched.filter(r=>historyTab(r)===filter.tab);
    for(const el of $('historyTabs').querySelectorAll('button')){
      el.setAttribute('aria-selected',String(el.dataset.tab===filter.tab));
    }
    const empty=q||filter.favorite?'没有匹配的记录':filter.tab==='robust'?
      '暂无分析报告。在已完成的回测方案中点「•••」，选择「稳健性分析」。':
      '暂无普通回测';
    currentList=list;
    const slice=list.slice(0,limit);
    shownCount=slice.length;
    replaceResults(listBox,list.length?historyCards(slice,list.length):managementEmpty(empty));
    bindPager();
  }
  listBox._refresh=()=>render(false);
  if(!single)$('historyTabs').onclick=e=>{
    const button=e.target.closest('button');
    if(!button)return;
    filter.tab=button.dataset.tab;
    window.history.replaceState(null,'','#history/'+filter.tab);
    notice();
    render(true);
  };
  $('reindex').onclick=async()=>{
    const updated=await api('runs/reindex',{});
    if(!search.isConnected)return;
    setRuns(updated);
    render();
  };
  favorites.onchange=search.oninput=()=>render(true);
  render();
}
