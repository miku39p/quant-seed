'use strict';

let pendingNavigation;
async function navigate(){
  const current=++version;
  navRequests.abortAll();
  pollRequests.abort('models');
  pendingNavigation=current;
  // Keep the old view visible until replacement, without serializing a potentially huge deck.
  const previous=page.firstChild;
  const oldSections=Array.from(page.children||[]);
  for(const section of oldSections)section.inert=true;
  const finishLoad=beginDelayedLoad(page,()=>pendingNavigation===current,()=>{
    document.body?.classList?.add('navigating');
  });
  try{
    return await renderRoute(current);
  }catch(error){
    if(current===version && !isAbortError(error)){
      dispose?.(); dispose=null;
      if(page.firstChild===previous){
        page.innerHTML=`<section class="empty"><p class="error">${esc(error?.message||'页面加载失败')}</p>
          <p><button type="button" id="retryRoute">重试</button> <a class="btn subtle" href="#home">返回首页</a></p></section>`;
        const retryBtn=$('retryRoute');
        if(retryBtn)retryBtn.onclick=()=>navigate();
      }
      throw error;
    }
  }finally{
    finishLoad();
    if(pendingNavigation===current){
      pendingNavigation=null;
      document.body?.classList?.remove('navigating');
      for(const section of oldSections)if(section.parentNode===page)section.inert=false;
    }
  }
}
function startModelPolling(){
  const timer=setInterval(()=>{
    if(!document.hidden)refreshModels();
  },5000);
  dispose=()=>clearInterval(timer);
}
async function renderRoute(current){
  dispose?.(); dispose=null;
  for(const modal of document.querySelectorAll('dialog[open]'))modal.close();
  notice();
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
  const needsOptions=!initial&&['data','factor','combinations','new','retry','split','study'].includes(route);
  const needsRuns=['home','history','run','case','compare','periods','batch','jobs','data','split','study'].includes(route)
    ||(route==='new'&&Boolean(id));
  if(needsOptions&&!needsRuns&&route!=='combinations'&&route!=='retry'){
    const next=await api('options');
    if(current!==version)return;
    opts=next;
  }
  if(['study','batch','trials'].includes(route)&&typeof studyForm!=='function'){
    window.scrollTo?.(0,0);
    page.innerHTML='<section>稳健性分析模块尚未加载，请在工作台更新并重启后刷新。<a href="#history">返回回测管理</a></section>';
    return;
  }
  if(route==='trials'){
    const result=await trialPage(current,id);
    if(current===version)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='risk'){
    const result=await riskPage(current);
    if(current===version)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='research'){
    const module=await loadModule('/static/overview.js');
    if(current!==version)return;
    const result=await module.researchPage(current,id);
    if(current===version)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='combinations'){
    const [next,module]=await Promise.all([
      needsOptions?api('options'):Promise.resolve(opts),
      loadModule('/static/combinations.js'),
    ]);
    if(current!==version)return;
    if(needsOptions)opts=next;
    const result=await module.combinationPage(current,id);
    if(current===version)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='factor'){
    const result=await factorPage(current);
    if(current===version&&!(id==='candidates'&&key))window.scrollTo?.(0,0);
    return result;
  }
  if(route==='paper'){
    const result=await paperPage(current,id,key);
    if(current===version&&!key)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='signals'){
    const result=await signalsPage(current,id,key);
    if(current===version)window.scrollTo?.(0,0);
    return result;
  }
  if(route==='new'&&!id){
    window.scrollTo?.(0,0);
    startModelPolling();
    return buildForm();
  }
  if(route==='retry'){
    const [next,p]=await Promise.all([
      needsOptions?api('options'):Promise.resolve(opts),
      api('jobs/'+encodeURIComponent(id)+'/options'),
    ]);
    if(current!==version)return;
    if(needsOptions)opts=next;
    window.scrollTo?.(0,0);
    startModelPolling();
    const draft={retryName:p.name,options:{...p,...p.trading},batch:p.batch,
      cases:Object.entries(p.config.cases).map(([key,config])=>({key,config}))};
    return p.batch||isMulti(draft)?studyForm(draft):buildForm(draft);
  }
  let data;
  if(needsOptions){
    const [next,loaded]=await Promise.all([api('options'),api('runs')]);
    if(current!==version)return;
    opts=next;
    data=loaded;
  }else{
    data=await api('runs');
    if(current!==version)return;
  }
  setRuns(data);
  if(route==='batch'){
    const r=runs.find(x=>x.id===id);
    if(!r?.batch){window.scrollTo?.(0,0);page.innerHTML='<section>找不到这次批量测试。<a href="#history">返回历史</a></section>';return;}
    const [groups,analysis]=await Promise.all([api('runs/'+id+'/batch'),api('runs/'+id+'/robustness')]);
    if(current!==version)return;
    window.scrollTo?.(0,0);
    return batchResults(r,groups,analysis);
  }
  if(route==='split'){
    const c=find(id+'/'+key);
    if(!c||c.config.strategies.length<2)throw Error('找不到组合方案，请重新选择');
    window.scrollTo?.(0,0);
    startModelPolling();
    if(group==='allocation')return allocationForm(c);
    return independentForm(c,Number(group||1));
  }
  if(route==='study'||route==='new'){
    const src=runs.find(r=>r.id===id);
    if(!src)throw Error('该实验已清理，无法复用');
    if(route==='study'||(!key&&historyTab(src)==='robust')){
      window.scrollTo?.(0,0);
      if(route==='new')startModelPolling();
      return studyForm(src,key);
    }
    if(key&&src.batch){
      const groups=await api('runs/'+id+'/batch');
      if(current!==version)return;
      const group=groups.find(g=>g.key===key);
      if(!group)throw Error('找不到所选参数组合');
      const options={...src.options};
      if(src.batch.holdout)options.periods=options.periods.slice(0,-1);
      window.scrollTo?.(0,0);
      startModelPolling();
      return buildForm({options,cases:[{key:src.cases[0].key,config:group.config}]});
    }
    if(key&&!src.cases.some(c=>c.key===key))throw Error('原方案已删除');
    window.scrollTo?.(0,0);
    startModelPolling();
    return buildForm(key?{...src,cases:src.cases.filter(c=>c.key===key)}:src);
  }
  window.scrollTo?.(0,0);
  if(route==='data')return qualityPage(id&&key?id+'/'+key:null);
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
    if(!isAbortError(error))throw error;
  }).finally(()=>{
    polling=null;
    schedulePoll();
  });
  return polling;
}
async function refresh(){
  const data=await api('jobs',undefined,undefined,{signal:pollRequests.next('jobs'),priority:'low'});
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
      const updated=await api('runs',undefined,undefined,{priority:'low'});
      if(current!==version)return;
      runs=updated;
    }
    const batchFinished=route==='batch'&&data.jobs.some(j=>j.run_id===location.hash.split('/')[1]&&
      ['success','failed','cancelled'].includes(j.status)&&runs.find(r=>r.id===j.run_id)?.status==='running');
    if(finished&&(['home','periods'].includes(route)||batchFinished)&&!document.querySelector('dialog[open]')&&!hasFocusedEditor(page))return navigate();
    if(finished&&['history','run'].includes(route)){
      const current=version;
      const updated=await api('runs',undefined,undefined,{priority:'low'});
      if(current===version){
        setRuns(updated);
        if($('list')?._refresh)$('list')._refresh();
        else $('search')?.oninput?.();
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
  if(isAbortError(e.reason))e.preventDefault();
  else notice(e.reason?.message||'请求失败');
});
window.addEventListener('hashchange',()=>{
  if(!opts)return;
  for(const group of navGroups)group.open=false;
  return navigate();
});
document.addEventListener('DOMContentLoaded',async()=>{
  // The initial jobs snapshot does not depend on options. Publish opts only when both settle.
  [opts]=await Promise.all([
    api('options',undefined,undefined,{pageRead:false}),
    poll().catch(()=>{ $('health').textContent='任务状态暂不可用，稍后重试'; }),
  ]);
  await navigate();
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){clearTimeout(timer);pollRequests.abortAll();}
    else {poll();if($('form'))refreshModels();}
  });
},{once:true});
