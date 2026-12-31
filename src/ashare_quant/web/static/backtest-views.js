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
      return `<div class="list"><div class="row"><b>${esc(j.label)}</b>${pill(j.status)}</div>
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
  const more=rows.length>3?`<details data-details-key="periods-${esc(id)}" ${c.periods.slice(3).some(w=>selected.has(id+'~'+w.period))?'open':''}>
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
    const snap=captureUiState($('list'));
    if(single){
      $('list').innerHTML=historyCards(matched);
      restoreUiState($('list'),snap);
      return;
    }
    const list=matched.filter(r=>historyTab(r)===filter.tab);
    for(const el of $('historyTabs').querySelectorAll('button')){
      el.setAttribute('aria-selected',String(el.dataset.tab===filter.tab));
    }
    const empty=q||filter.favorite?'没有匹配的记录':filter.tab==='robust'?
      '暂无分析报告。在已完成的回测方案中点「•••」，选择「稳健性分析」。':
      '暂无普通回测';
    $('list').innerHTML=list.length?historyCards(list):managementEmpty(empty);
    restoreUiState($('list'),snap);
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
function periodLink(r,index){
  const ready=r.cases.filter(c=>c.periods[index].status==='success');
  if(!ready.length)return null;
  if(ready.length===1)return {url:'#case/'+r.id+'/'+ready[0].key+'~'+(index+1),title:'查看明细'};
  return {url:'#periods/'+r.id+'/'+(index+1),title:'对比 '+ready.length+' 个方案'};
}
function periodSummary(r){
  const windows=r.options.periods;
  function cards(view,code){
    return windows.map((w,i)=>{
      const items=r.cases.map(c=>{
        const result=relativeMetrics(c.periods[i],view,i+1), id=r.id+'/'+c.key+'~'+(i+1);
        if(result.status!=='success')return `<div class="windowFailed"><div class="row"><b>${esc(c.key)}</b>${pill(result.status)}</div>
          ${result.error?`<p class="error">${esc(result.error)}</p>`:''}</div>`;
        const difference=result.excess_return*100;
        return `<div class="windowResult">
          <div class="row"><a href="#case/${esc(id)}">${esc(c.key)} ›</a>
            <label class="check"><input type="checkbox" data-pick="${esc(id)}" ${selected.has(id)?'checked':''}>对比</label></div>
          <a class="windowStats" href="#case/${esc(id)}">
            <div><small>累计净收益</small>${colored(result.net_return)}</div>
            <div><small>${esc(benchmarkName(code))}</small>${colored(result.benchmark_return)}</div>
            <div><small>超额（百分点）</small><strong class="${difference>0?'up':'down'}">${difference>0?'+':''}${money(difference)}</strong></div>
            <div><small>最大回撤</small><strong>${pct(result.max_drawdown)}</strong></div></a>
          </div>`;
      }).join('');
      const target=periodLink(r,i);
      const heading=`<div class="row"><h2>第 ${i+1} 段</h2>${target?`<span>${target.title} ›</span>`:''}</div>
        <b>${esc(w.actual_start)} 至 ${esc(w.actual_end)}</b>
        <small>${w.trading_days} 个交易日${w.actual_start!==w.start||w.actual_end!==w.end?` · 所选区间 ${esc(w.start)} 至 ${esc(w.end)}`:''}</small>`;
      return `<section class="windowCard">${target?
        `<a class="runHeader" href="${target.url}">${heading}</a>`:
        `<div class="runHeader">${heading}</div>`}${items}</section>`;
    });
  }
  const overlap=windows.some((a,i)=>windows.slice(0,i).some(b=>a.actual_start<=b.actual_end&&b.actual_start<=a.actual_end));
  page.innerHTML=`<div class="row"><h1>时间区间分析</h1><a href="#history/robust">全部报告</a></div>
    <section class="windowInfo"><div class="row"><h2>${esc(runTitle(r))}</h2>${pill(r.status)}</div>
      <p>${windows.length} 个区间 · ${r.cases.length} 个方案 · 每户初始资金 ${num(r.options.cash)} 元</p>
      ${r.options.analysis?.study?`<p>研究假设　${esc(r.options.analysis.study)}</p>`:''}
      <p>各段独立空仓开始，收益不能拼接。点日期查看该段，点方案名进入账户。</p>
      ${overlap?'<p class="hint">部分区间重叠，同一交易日可能被重复统计。</p>':''}
      ${benchmarkPicker()}<div class="tools"><button class="subtle" data-copy="${esc(r.id)}">复用分析设置</button>
      <a href="${reportURL(r,'',true)}" download>导出汇总</a>
      <a href="#run/${encodeURIComponent(r.id)}">管理报告</a><a href="#trials/${encodeURIComponent(r.id)}">实验记录</a></div></section>
    <div class="windows"></div>`;
  return bindBenchmarks([{run:r}],([view],[code])=>{
    page.querySelector('.windows').innerHTML=cards(view,code).join('');
    page.querySelector('.windowInfo a[download]').href=reportURL(r,'',true);
  });
}

function hero(c){
  const m=c.metrics;
  const dateLink=route==='home'&&c.period?`<a href="#case/${esc(c.id)}">${accountRange(c)} ›</a>`:accountRange(c);
  return `<section class="hero"><div class="row"><small>${route==='home'?'最近完成 · ':''}${dateLink}</small>
    <span class="pill">股票池 ${esc(opts.universes[c.config.portfolio.universe])}</span></div>
    <p class="heroName">${esc(runTitle(c.run))}</p>
    <div class="row"><h2>${esc(accountName(c))}</h2><div class="tools">${c.period?`<a href="#periods/${c.run.id}">区间汇总</a>`:''}<a class="more" href="${reportURL(c.run,c.id.split('/')[1])}">完整报告 ↗</a>
    <a class="more" href="${reportURL(c.run,c.id.split('/')[1],true)}" download>导出</a></div></div>
    <div class="metrics">${[['累计净收益',pct(m.net_return)],['最大回撤',pct(m.max_drawdown)],
    ['年化收益',pct(m.annualized_return)],['夏普比率',num(m.sharpe_ratio)]].map(([k,v])=>`<div><small>${k}</small><strong>${v}</strong></div>`).join('')}</div></section>`;
}
function periodPicker(c){
  if(!c?.period)return '';
  const compact=c.periods.length<=4;
  const items=c.periods.map(w=>{
    const disabled=w.status==='success'?'':'disabled';
    const label='第 '+w.period+' 段';
    const title=`${label} · ${esc(w.actual_start)} 至 ${esc(w.actual_end)}${disabled?'（未完成）':''}`;
    const active=w.period===c.period;
    return compact?
      `<button type="button" value="${w.period}" aria-pressed="${active}" aria-label="${title}" ${disabled}>${label}</button>`:
      `<option value="${w.period}" ${active?'selected':''} ${disabled}>${title}</option>`;
  }).join('');
  return compact?`<div id="homePeriod" role="group" aria-label="切换回测区间">${items}</div>`:
    `<select id="homePeriod" aria-label="切换回测区间">${items}</select>`;
}
function chart(picker='',benchmarkControl=benchmarkPicker(),title='收益走势'){
  return `<section><div class="chart-title"><h2>${esc(title)}</h2><div id="tabs">
  <button data-mode="nav" aria-pressed="true">累计收益</button><button data-mode="dd" aria-pressed="false">回撤</button></div></div>
  ${picker}
  ${benchmarkControl}
  <p id="fallback">正在读取曲线…</p><div id="live" hidden><div id="legend"></div>
  <svg id="graph" role="img" aria-label="累计收益曲线"></svg><input type="range" min="-1" step="1" id="timeline" aria-label="选择期初或交易日">
  <div class="row"><span id="stamp"></span><small>拖动查看 · 虚线为基准</small></div></div></section>`;
}
function bindPeriodPicker(change){
  const picker=$('homePeriod');
  if(!picker)return;
  if(picker.tagName==='SELECT')picker.onchange=()=>change(+picker.value);
  else picker.onclick=e=>{
    const button=e.target.closest('button');
    if(button)change(+button.value);
  };
}
function homeChart(initial,list){
  const picker=$('homePeriod');
  if(!picker)return plot([initial]);
  let current=initial;
  async function load(c){
    const request=version;
    try{
      await plot([c]);
    }catch(e){
      if(isAbortError(e))return;
      if(request===version)$('fallback').textContent='曲线加载失败，'+e.message;
    }
  }
  function change(period){
    const next=list.find(c=>c.key===current.key&&c.period===period);
    if(!next||next===current)return;
    current=next;
    try{sessionStorage.setItem('homeAccount',next.id);}catch{}
    for(const button of picker.querySelectorAll('button'))button.setAttribute('aria-pressed',+button.value===period);
    // Invalidate pending series requests before replacing the chart.
    ++version;
    navRequests.abortAll();
    dispose?.();dispose=null;
    page.querySelector('.hero').outerHTML=hero(next);
    $('fallback').textContent='正在读取曲线…';
    $('fallback').hidden=false;
    $('live').hidden=true;
    $('legend').replaceChildren();
    $('benchmark').disabled=true;
    $('relative').replaceChildren();
    load(next);
  }
  bindPeriodPicker(change);
  return load(initial);
}
async function plot(list,daily=false,updateTable=null){
  const current=version;
  let data;
  try{
    data=await Promise.all(list.map((c,i)=>api('runs/'+c.id+'/series'+(daily?'?daily=1':''),undefined,undefined,{signal:navRequests.next('series-'+i)})));
  }catch(err){
    if(isAbortError(err))return;
    throw err;
  }
  if(current!==version)return;
  const {dates}=data[0];
  let removeChart;
  const previous=dispose;
  dispose=()=>{previous?.();removeChart?.();};
  await bindBenchmarks(list.map((c,i)=>({run:c.run,period:c.period,dates:data[i].dates})),(views,codes)=>{
    const metrics=list.map((c,i)=>relativeMetrics(c.metrics,views[i],c.period||1));
    const curves=data.map((d,i)=>views[i]?.nav??d.bench);
    const bench=curves[0], mixed=new Set(codes).size>1;
    const cursor=removeChart?$('timeline').value:null;
    removeChart?.();
    removeChart=null;
    $('legend').replaceChildren();
    if(updateTable)updateTable(metrics,codes);
    else{
      const c=list[0], m=metrics[0], pp=m.excess_return*100;
      $('relative').innerHTML=`<div><small>区间基准收益</small>${colored(m.benchmark_return)}</div>
        <div><small>超额收益（百分点）</small><strong class="${pp>0?'up':'down'}">${pp>0?'+':''}${money(pp)}</strong></div>`;
      for(const a of page.querySelectorAll('.hero .more'))a.href=reportURL(c.run,c.id.split('/')[1],a.hasAttribute('download'));
      const cardNode=page.querySelector('.experiment[data-run="'+c.run.id+'"]');
      if(cardNode)cardNode.outerHTML=card(c.run);
    }
    if(mixed||data.some((d,i)=>!sameDates(dates,d.dates)||curves[i].some((v,j)=>Math.abs(v-bench[j])>1e-8))){
      $('fallback').hidden=false;
      $('fallback').textContent=(mixed?'所选基准不同，请在上方统一基准':'交易日或基准净值不同')+'，暂停叠图。下表按各自的基准和区间显示指标。';
      $('tabs').hidden=true;
      $('live').hidden=true;
      return;
    }
    const lines=[...data.map((d,i)=>({nav:d.nav,name:(list.length>1?(i+1)+' · ':'')+accountName(list[i])})),
      {name:benchmarkName(codes[0]),benchmark:true,nav:bench}];
    for(const l of lines){
      let high=1;
      l.dd=l.nav.map(v=>v/(high=Math.max(high,v))-1);
    }
    removeChart=mountChart({dates,lines});
    if(cursor!==null){
      $('timeline').value=cursor;
      $('timeline').dispatchEvent(new Event('input'));
    }
  });
  return data[0];
}
function table(head,rows,labels=false){
  const captions=head.map(v=>String(v).replace(/<[^>]*>/g,""));
  return `<div class="scroll"><table class="${labels?'':'compareGrid'}"><thead><tr>${head.map(v=>`<th>${v}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(row=>'<tr>'+row.map((v,i)=>`<td data-label="${esc(captions[i])}">${v}</td>`).join('')+'</tr>').join('')}</tbody></table></div>`;
}
function periodComparison(r,period){
  const list=accounts(r).filter(c=>c.period===period);
  if(!list.length){
    page.innerHTML=`<section>该区间暂无已完成的方案。<a href="#periods/${encodeURIComponent(r.id)}">返回区间汇总</a></section>`;
    return;
  }
  if(list.length===1){
    location.replace('#case/'+list[0].id);
    return;
  }
  page.innerHTML=`<div class="row"><h1>第 ${period} 段 · 方案对比</h1><a href="#periods/${encodeURIComponent(r.id)}">区间汇总</a></div>
    <p>${esc(runTitle(r))} · ${accountRange(list[0])}</p>
    <section class="periodAccounts"><div class="row"><h2>已完成的方案</h2><small>累计净收益</small></div>
      ${list.map((c,i)=>`<a href="#case/${esc(c.id)}"><span>${i+1} · ${esc(c.key)}</span>${colored(c.metrics.net_return)} ›</a>`).join('')}
    </section>`;
  const periods=r.options.periods.map((w,i)=>({...w,period:i+1,status:periodLink(r,i)?'success':'failed'}));
  const result=comparisonResults(list,periodPicker({period,periods}));
  bindPeriodPicker(next=>{
    const target=periodLink(r,next-1);
    if(target)location.hash=target.url;
  });
  return result;
}
function compare(){
  if(selected.size<2)return location.replace('#history');
  const list=[...selected].map(find);
  page.innerHTML=`<div class="row"><h1>方案对比</h1><a href="#history">选择历史方案 →</a></div>
    <p>仅叠加交易日和基准行情一致的曲线。移出对比不会删除回测。</p>
    <section>${list.map((c,i)=>`<div class="row"><div>${link(c,(i+1)+' · '+esc(accountName(c)))}
      <p>${accountRange(c)} · ${created(c.run.id)} 创建</p></div>
      <button class="subtle" data-remove="${c.id}">移出对比</button></div>`).join('')}</section>`;
  return comparisonResults(list);
}
function comparisonResults(list,picker=''){
  const fields=[['初始资金','cash'],['行情快照','snapshot'],['交易规则','ruleset'],['版本','quant_seed'],
    ...Object.entries(costNames).map(([k,v])=>[v,k])];
  const different=fields.filter(([,k])=>new Set(list.map(c=>c.run.options[k])).size>1);
  const parameters=list.map(c=>{
    const {portfolio,strategies,signal_risk,account_risk}=c.config;
    const data={'股票池':opts.universes[portfolio.universe],'目标仓位':portfolio.exposure*100+'%','调仓间隔':portfolio.interval,
      '资金分配':allocationLabel(portfolio.allocation),'信号风控':riskSummaryText(signal_risk),'账户风控':riskSummaryText(account_risk)};
    strategies.forEach((item,i)=>{
      const label=`策略 ${i+1} · `;
      data[label+'类型']=opts.models[item.name]?.title||item.name;
      data[label+'基础权重']=num(item.weight*100)+'%';
      data[label+'持股数']=item.count;
      for(const [k,v] of Object.entries(item.params))data[label+(opts.models[item.name]?.parameters[k]?.title||k)]=v;
    });
    return data;
  });
  const parameterRows=[...new Set(parameters.flatMap(d=>Object.keys(d)))].map(k=>[k,...parameters.map(d=>d[k])]);
  for(const [name,k] of different)parameterRows.push([name,...list.map(c=>c.run.options[k])]);
  const differences=parameterRows.filter(([, ...values])=>new Set(values).size>1);
  const rows=[['净收益','net_return',colored],['年化收益','annualized_return',pct],['基准收益','benchmark_return',pct],
    ['超额（百分点）','excess_return',v=>v==null?'—':money(v*100)],
    ['最大回撤','max_drawdown',pct],['年化波动率','annualized_volatility',pct],['夏普比率','sharpe_ratio',num],
    ['卡玛比率','calmar_ratio',num],['月度胜率','monthly_win_rate',pct],['日均双边换手','average_daily_turnover',pct],
    ['费用（元）','fees',num],['成交笔数','fills',num]];
  page.insertAdjacentHTML('beforeend',(differences.length?`<p class="hint">有 ${differences.length} 项参数不同，已在下表标出。</p>`:'')+
    chart(picker)+'<section><h2>全区间指标</h2><div id="comparison"></div><p>— 表示未定义或不适用。</p></section>');
  return plot(list,false,(metrics,codes)=>{
    $('comparison').innerHTML=table(['方案',...list.map((c,i)=>link(c,(i+1)+' · '+esc(accountName(c))))],[
      ['对比基准',...codes.map(code=>esc(benchmarkName(code)))],
      ...rows.map(([name,k,f])=>[name,...metrics.map(m=>f(m[k]))]),
      ...parameterRows.map(row=>row.map(v=>differences.includes(row)?`<mark>${esc(v??'—')}</mark>`:esc(v??'—')))
    ]);
  });
}

function accountTable(name,rows,all){
  const positions=name==='positions';
  const headings=positions?['证券','股数','含费成本/股','市值','占比']:
    ['证券','方向','委托参考价/股','委托股数','成交价/股','成交股数','成交金额','费用','执行结果'];
  const cells=rows.map(r=>{
    const stock=esc(r.instrument)+(r.stale==='True'?'<small>缺收盘价</small>':'');
    if(positions)return [stock,shares(r.shares),money(r.cost_per_share,4),money(r.value),
      r.weight?(100*r.weight).toFixed(2)+'%':'—'];
    const side=r.side==='BUY'?'<b class="up">买入</b>':'<b class="down">卖出</b>';
    const values=[stock,side,money(r.reference_cny),shares(r.requested_shares),
      money(r.price_cny),shares(r.filled_shares),money(r.value),money(r.cost),
      `<span class="${r.status==='unfilled'?'error':''}">${esc(r.execution)}</span>`];
    if(all)values.unshift(esc(r.trade_date));
    return values;
  });
  if(all)headings.unshift('日期');
  return table(headings,cells,true);
}

function showCalendar(dates,account,index,selectDay,tip='带点的日期有委托，灰色日期不可选'){
  const dialog=$('calendar'), lookup=new Map(dates.map((d,i)=>[d,i]));
  const pad=n=>String(n).padStart(2,'0');
  const monthNumber=d=>Number(d.slice(0,4))*12+Number(d.slice(5,7))-1;
  const first=monthNumber(dates[0]), last=monthNumber(dates.at(-1));
  let month=monthNumber(dates[index]);
  dialog.innerHTML=`<div class="row"><h2 id="calTitle">选择交易日</h2>
    <button class="subtle" id="calClose" aria-label="关闭日历">✕</button></div>
    <div class="calNav">
      <button data-step="-12" aria-label="上一年">«</button><button data-step="-1" aria-label="上个月">‹</button>
      <strong id="month" aria-live="polite"></strong>
      <button data-step="1" aria-label="下个月">›</button><button data-step="12" aria-label="下一年">»</button>
    </div>
    <div class="week">${[...'一二三四五六日'].map(d=>'<span>'+d+'</span>').join('')}</div>
    <div class="monthDays"></div>
    <p class="calTip">${tip}</p>
    <div class="row"><button class="subtle" data-day="0">首个交易日</button>
      <button class="subtle" data-day="${dates.length-1}">最后交易日</button></div>`;
  function draw(){
    const y=Math.floor(month/12),m=month%12;
    $('month').textContent=y+' 年 '+(m+1)+' 月';
    for(const b of dialog.querySelectorAll('[data-step]')){
      const step=Number(b.dataset.step);
      b.disabled=Math.abs(step)===12?
        (step<0?y===Math.floor(first/12):y===Math.floor(last/12)):
        (month+step<first||month+step>last);
    }
    const offset=(new Date(y,m,1).getDay()+6)%7, count=new Date(y,m+1,0).getDate();
    let html='<span></span>'.repeat(offset);
    for(let n=1;n<=count;n++){
      const date=y+'-'+pad(m+1)+'-'+pad(n), i=lookup.get(date);
      if(i===undefined){html+='<button disabled>'+n+'</button>';continue;}
      const item=account[i];
      const details=item.detail ?? (date+'，持仓 '+item.positions+' 只，委托 '+item.orders+' 笔');
      html+=`<button data-day="${i}" aria-pressed="${i===index}" aria-label="${esc(details)}" title="${esc(details)}"
          class="${item.orders||item.highlight?'hasOrders':''}">${n}</button>`;
    }
    dialog.querySelector('.monthDays').innerHTML=html;
  }
  dialog.onclick=e=>{
    const b=e.target.closest('button');
    if(!b||b.disabled)return;
    if(b.dataset.step){
      month=Math.min(last,Math.max(first,month+Number(b.dataset.step)));
      draw();
    }else{
      dialog.close();
      if(b.dataset.day!==undefined)selectDay(Number(b.dataset.day));
    }
  };
  draw();
  dialog.showModal();
  dialog.querySelector('[aria-pressed=true]').focus({preventScroll:true});
}

function pnlAmount(value){
  const cls=value>0?'up':value<0?'down':'';
  return `<strong class="${cls}">${value>0?'+':''}${money(value)}</strong>`;
}
function pnlMetrics(items){
  return `<div class="pnlMetrics">${items.map(([label,value])=>
    `<div><small>${label}</small><b>${value}</b></div>`).join('')}</div>`;
}
function stockEvent(e){
  const action=e.side==='ACTION', buy=e.side==='BUY';
  const label=action?'分红送转':buy?'买入':'卖出';
  const line=action?`${num(e.before)} → ${num(e.remaining)} 股`:`${num(e.shares)} 股 × ${money(e.price)} 元`;
  const note=action?`分红 ${money(e.dividend)} · 零碎股折现 ${money(e.lieu)}`:
    `费用 ${money(e.fee)} · 剩余 ${num(e.remaining)} 股`;
  return `<li><div class="row"><b>${esc(e.date)}</b><span class="pill ${buy?'buy':''}">${label}</span></div>
    <div class="row"><span>${line}</span><b>${money(e.value)} 元</b></div>
    <small>${note}</small>
    ${buy?'':`<div class="row"><small>本次已实现</small>${pnlAmount(e.realized)}</div>`}
    ${e.profit==null?'':`<div class="row cycle"><span>清仓 · 持有 ${e.days} 个交易日</span>${pnlAmount(e.profit)}</div>`}
    </li>`;
}
function renderStockDetail(s, body){
  body.innerHTML=`<small>全区间总盈亏（元）</small><div class="stockTotal">${pnlAmount(s.total)}</div>
    ${pnlMetrics([['已实现',pnlAmount(s.realized)],['期末浮动',pnlAmount(s.unrealized)],
      ['累计买入',money(s.bought)],['累计卖出',money(s.sold)],['手续费',money(s.fees)],['分红及折现',money(s.income)],
      ['期末持股',num(s.shares)+' 股'],['期末市值',money(s.value)]])}
    ${s.stale?'<p class="hint">期末缺收盘价，使用账户最后可用估值。</p>':''}
    <h3>个股流水</h3><p>${s.fills} 笔成交 · ${s.closed} 次清仓 · 金额单位为元</p>
    <ol>${s.events.map(stockEvent).join('')}</ol>
    <p>成交价已含滑点，成交金额不含费用。分红和送转按复权因子推算。</p>`;
}
async function showStock(c,code){
  const dialog=$('stockDialog'), body=$('stockBody');
  $('stockCode').textContent=code;
  body.textContent='正在读取个股流水…';
  dialog.showModal();
  dialog.scrollTop=0;
  try{
    const s=await api('runs/'+c.id+'/stocks/'+encodeURIComponent(code),undefined,undefined,{signal:navRequests.next('stock')});
    if(!dialog.open||!body.isConnected||$('stockCode').textContent!==code)return;
    renderStockDetail(s, body);
  }catch(error){
    if(isAbortError(error))return;
    body.textContent=error.message;
  }
}
function renderStockAnalysis(data, box, loadStock){
  const stocks=data.stocks;
  if(!stocks.length){box.innerHTML='<h2>个股盈亏</h2><p>本账户还没有成交。</p>';return;}
  const positive=stocks.filter(s=>s.total>0), negative=stocks.filter(s=>s.total<0).reverse();
  const peak=Math.max(positive[0]?.total||0,-(negative[0]?.total||0),1);
  const entry=s=>`<button class="stockRow" data-stock="${esc(s.instrument)}">
    <span>${esc(s.instrument)}<small>${s.shares?'持有 '+num(s.shares)+' 股':'已清仓'}${s.stale?' · 缺价':''}</small></span>
    <span class="stockBar" aria-hidden="true"><i class="${s.total>0?'gain':s.total<0?'loss':''}" style="width:${100*Math.abs(s.total)/peak}%"></i></span>
    ${pnlAmount(s.total)}<span aria-hidden="true">›</span></button>`;
  const rank=(label,items)=>`<div><div class="row"><h3>${label}</h3><small>共 ${items.length} 只</small></div>
    ${items.slice(0,5).map(entry).join('')||'<p>暂无</p>'}</div>`;
  box.innerHTML=`<div class="row"><h2>个股盈亏</h2><small>全区间 · ${stocks.length} 只 · 元</small></div>
    <div class="pnlSummary"><small>总盈亏</small><div class="stockTotal">${pnlAmount(data.total)}</div>
      ${pnlMetrics([['已实现',pnlAmount(data.realized)],['期末浮动',pnlAmount(data.unrealized)]])}</div>
    ${pnlMetrics([['完整交易',num(data.closed)+' 次'],['胜率',data.win_rate==null?'—':money(data.win_rate*100)+'%'],
      ['盈亏比',money(data.payoff)],['平均持有',data.average_days==null?'—':money(data.average_days,1)+' 个交易日']])}
    <p>共 ${num(data.fills)} 笔成交。完整交易中盈利 ${data.wins} 次 · 亏损 ${data.losses} 次 · 持平 ${data.flat} 次</p>
    ${data.closed?'':'<p>尚无清仓记录，暂不计算胜率、盈亏比和平均持有时间。</p>'}
    ${stocks.some(s=>s.stale)?'<p class="hint">部分期末持仓缺收盘价，浮动盈亏使用回测估值。</p>':''}
    <details class="pnlHelp"><summary>这些数字怎么算？</summary>
    <p>从首次买入到全部卖出算一次完整交易，加仓和部分卖出不单独计次。持有时间按交易日计算，含开仓日，不含清仓日。胜率为盈利次数除以完整交易次数，含持平。盈亏比为平均盈利额除以平均亏损额的绝对值，缺少任一类时显示 —。</p>
    <p>总盈亏为累计卖出金额加期末市值和分红折现，再减累计买入金额与手续费。买入费用计入持仓成本，卖出按平均成本核算。浮动盈亏按期末市值减剩余成本计算。分红送转按复权因子推算，未核对公告。</p></details>
    <div class="row rankTitle"><h3>按总盈亏排名</h3><button class="subtle" id="allStocks">全部个股 →</button></div>
    <p>点击股票查看买卖、费用和每次清仓盈亏。</p>
    <div id="leaders">${rank('盈利最多',positive)}${rank('亏损最多',negative)}</div>
    <div id="stockList" hidden><div class="row">
      <input type="search" id="stockSearch" placeholder="搜索证券代码" aria-label="搜索证券代码">
      <select id="stockOrder" aria-label="排序"><option value="high">盈利优先</option><option value="low">亏损优先</option></select></div>
      <div id="stockRows"></div><button id="moreStocks">加载更多</button></div>
    <dialog id="stockDialog" aria-labelledby="stockCode">
      <div class="row"><h2 id="stockCode"></h2><button class="subtle" id="closeStock">关闭</button></div>
      <div id="stockBody"></div></dialog>`;
  let limit=20;
  function render(){
    const query=$('stockSearch').value.trim().toUpperCase();
    const items=stocks.filter(s=>s.instrument.toUpperCase().includes(query));
    if($('stockOrder').value==='low')items.reverse();
    $('stockRows').innerHTML=items.slice(0,limit).map(entry).join('')||'<div class="empty">未找到该证券</div>';
    $('moreStocks').hidden=items.length<=limit;
  }
  $('allStocks').onclick=()=>{
    const all=$('stockList').hidden;
    $('stockList').hidden=!all;
    $('leaders').hidden=all;
    $('allStocks').textContent=all?'返回排行':'全部个股 →';
    if(all)render();
  };
  $('stockSearch').oninput=$('stockOrder').onchange=()=>{limit=20;render();};
  $('moreStocks').onclick=()=>{limit+=20;render();};
  $('closeStock').onclick=()=>$('stockDialog').close();
  box.onclick=e=>{
    const button=e.target.closest('[data-stock]');
    if(button)loadStock(button.dataset.stock);
  };
}
function showAnalysis(c,data,box){
  renderStockAnalysis(data, box, code => showStock(c, code));
}
function analysisTabs(c){
  const tabs=$('accountTabs').querySelectorAll('button');
  const panels={daily:$('daily'),analysis:$('analysis'),attribution:$('attribution')};
  const loaded=new Set(['daily']);
  let contributionChart;
  for(const tab of tabs)tab.onclick=async()=>{
    const view=tab.dataset.view,box=panels[view];
    for(const panel of Object.values(panels))panel.hidden=panel!==box;
    for(const b of tabs)b.setAttribute('aria-pressed',b===tab);
    if(loaded.has(view)){
      if(view==='attribution')contributionChart?.redraw();
      return;
    }
    loaded.add(view);
    box.textContent='正在核对成交与持仓…';
    try{
      const data=await api('runs/'+c.id+'/'+(view==='analysis'?'stocks':'attribution'),undefined,undefined,{signal:navRequests.next('tab-'+view)});
      if(!box.isConnected)return;
      if(view==='analysis')showAnalysis(c,data,box);
      else{
        contributionChart=showAttribution(c,data,box);
        const previous=dispose;
        dispose=()=>{previous?.();contributionChart();};
      }
    }catch(error){
      loaded.delete(view);
      if(isAbortError(error))return;
      box.textContent=error.message;
    }
  };
}

async function detail(c){
  const current=version;
  const shareNote='委托股数按板块规则取整，成交和持仓均为整数股。费用四舍五入到分。';
  const hasRisk=Boolean(c.config.signal_risk||c.config.account_risk||c.metrics.risk_events_count);
  page.innerHTML=hero(c)+chart(periodPicker(c))+`${hasRisk?`<section id="caseRiskSection">
    <h2>风控设置与触发记录</h2>
    <p><strong>信号风控：</strong>${esc(riskSummaryText(c.config.signal_risk))} · <strong>账户风控：</strong>${esc(riskSummaryText(c.config.account_risk))}</p>
    <div id="caseRiskEvents"><p>正在读取…</p></div></section>`:''}<div id="accountTabs" role="group" aria-label="账户分析">
    <button data-view="daily" aria-pressed="true">每日账户</button>
    <button data-view="analysis" aria-pressed="false">个股盈亏</button>
    ${c.config.strategies.length>1?'<button data-view="attribution" aria-pressed="false">策略贡献</button>':''}</div>
    <section id="attribution" hidden></section>
    <section id="analysis" hidden></section><section class="daily" id="daily">
    <div class="row"><h2>每日账户</h2><a href="#data/${c.id}">核对本次回测</a><button class="subtle" data-copy="${c.run.id}">${c.period?'复用分析设置':'复用本次参数'}</button></div>
    <p>分红和送转按复权因子推算，未核对公告，可能影响收益。共推算 ${num(c.metrics.corporate_actions)} 次，含零碎股折现的现金合计 ${money(c.metrics.corporate_action_cash)} 元。</p>
    <div id="accountDay">正在读取交易日…</div>
    <div id="positions"></div><div id="orders"></div>
    <details class="accountHelp"><summary>股数、成本和成交价怎么算？</summary>
    <p>${shareNote}成本按买入金额加买入手续费计算，加仓时加权平均，部分卖出时剩余持仓沿用原单位成本。占比按收盘市值除以含现金的总资产计算。</p>
    <p>策略按前收定量。开盘撮合没有指定限价，委托参考价取滑点前的开盘价。成交价含滑点，成交金额与手续费分列。价格和金额单位均为元，缺失数据用“—”表示。</p>
    </details></section>`;
  bindPeriodPicker(period=>{
    if(period!==c.period&&c.periods[period-1]?.status==='success')
      location.hash='case/'+c.run.id+'/'+c.key+'~'+period;
  });
  analysisTabs(c);
  const data=await plot([c],true);
  if(current!==version || !data)return;
  const {dates,account}=data;
  const latest=dates.length-1;
  const opening={total:c.metrics.initial_cash,cash:c.metrics.initial_cash,value:0,positions:0,orders:0};
  let index=latest, all=false;
  const currentDay=()=>index<0?opening:account[index];
  const pending={positions:0,orders:0};
  $('accountDay').innerHTML=`<div class="dayNav">
    <button id="prevDay" aria-label="上一交易日">上一日</button>
    <button class="dayChoice" id="date" aria-haspopup="dialog" aria-label="打开交易日历">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 2v6M17 2v6M3 10h18"/></svg>
      <span id="dayLabel"></span></button>
    <button id="nextDay" aria-label="下一交易日">下一日</button></div>
    <div id="balance"></div>`;

  async function load(name,n=1){
    const seq=++pending[name], container=$(name);
    const positions=name==='positions';
    const full=!positions && all;
    const date=full?'':dates[index]??'期初';
    const total=full?c.metrics.orders:currentDay()[name];
    const heading=positions?(index<0?'期初持仓':'收盘持仓'):'交易记录';
    const tools=positions?`<button class="subtle" id="jumpOrders">交易记录 ${currentDay().orders} 笔 ↓</button>`:
      `<button class="subtle" id="allDays">${full?'返回当日':'全部日期'}</button>`;
    container.innerHTML=`<div class="row"><h3>${heading} <span class="pill">${total} ${positions?'只':'笔'}</span></h3>${tools}</div>
      ${!positions && !full?`<small>${esc(date)}</small>`:''}
      <div class="records"><p>正在读取…</p></div>`;
    if(positions)$('jumpOrders').onclick=()=>{
      if(all){all=false;load('orders');}
      $('orders').scrollIntoView({block:'start'});
    };
    else $('allDays').onclick=()=>{all=!all;load('orders');};
    const records=container.querySelector('.records');
    if(!total){
      navRequests.abort('detail-'+name);
      records.innerHTML=`<div class="empty">${index<0?'尚未开始交易':positions?'当日收盘空仓':'当日没有委托'}</div>`;
      return;
    }
    try{
      const response=await api(`runs/${c.id}/${name}?date=${encodeURIComponent(date)}&page=${n}`,undefined,undefined,{signal:navRequests.next('detail-'+name)});
      if(current!==version || pending[name]!==seq)return;
      const pages=Math.ceil(response.total/30);
      records.innerHTML=accountTable(name,response.rows,full);
      if(pages>1){
        records.insertAdjacentHTML('beforeend',`<div class="row pager">
          <button ${n===1?'disabled':''}>上一页</button><small>第 ${n} / ${pages} 页</small>
          <button ${n===pages?'disabled':''}>下一页</button></div>`);
        const [prev,next]=records.querySelectorAll('button');
        const go=page=>{load(name,page);container.scrollIntoView({block:'start'});};
        prev.onclick=()=>go(n-1);
        next.onclick=()=>go(n+1);
      }
    }catch(e){
      if(isAbortError(e))return;
      if(current===version && pending[name]===seq)records.textContent=e.message;
    }
  }

  function selectDay(i){
    if(i< -1 || i>latest)return;
    index=i;
    all=false;
    const label=dates[i]??'期初';
    $('date').setAttribute('aria-label',label+'，打开交易日历');
    $('dayLabel').textContent=label;
    $('prevDay').disabled=i<0;
    $('nextDay').disabled=i===latest;
    $('timeline').value=i;
    $('timeline').dispatchEvent(new Event('input'));
    const day=currentDay();
    $('balance').innerHTML=[['总资产',day.total],['持仓市值',day.value],['现金',day.cash]]
      .map(([label,value])=>`<div><small>${label}（元）</small><b>${money(value)}</b></div>`).join('');
    load('positions');
    load('orders');
  }
  if(hasRisk){
    api(`runs/${c.id}/risk_events`,undefined,undefined,{signal:navRequests.next('risk-events')}).then(ev=>{
      if(current!==version||!$('caseRiskEvents'))return;
      const parts=[];
      const maHits=(ev.signal_risk_events||[]).filter(x=>x.benchmark_ma?.triggered);
      if(ev.signal_risk_events?.length && maHits.length){
        parts.push(`<p class="risk-banner"><strong>基准均线择时：</strong>在 ${maHits.length}/${ev.signal_risk_events.length} 个信号日触发降仓。</p>`);
      }
      const accEv=ev.account_risk_events||[];
      if(accEv.length){
        parts.push(`<h3 class="title">账户风控触发记录（共 ${accEv.length} 次）</h3>`+table(
          ['触发日期','规则','标的','动作','说明'],
          accEv.slice(-50).reverse().map(x=>[esc(x.date),esc(x.rule_label||x.rule),esc(x.instrument||'组合'),esc(x.action),esc(x.detail)])
        ));
      }else if(c.config.account_risk){
        parts.push('<p>本区间内未触发账户风控规则。</p>');
      }
      $('caseRiskEvents').innerHTML=parts.join('')||'<p>已按快照规则执行。</p>';
    }).catch(err=>{
      if(isAbortError(err))return;
      if($('caseRiskEvents')) $('caseRiskEvents').innerHTML='';
    });
  }
  $('date').onclick=()=>showCalendar(dates,account,Math.max(0,index),selectDay);
  $('prevDay').onclick=()=>selectDay(index-1);
  $('nextDay').onclick=()=>selectDay(index+1);
  $('timeline').onchange=()=>selectDay(+$('timeline').value);
  $('graph').onpointerup=()=>selectDay(+$('timeline').value);
  selectDay(latest);
}
