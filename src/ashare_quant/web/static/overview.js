// Only the source pages change review, admission and tracking state.
const sections = {
  reviews:['待复核','每日研究','#factor/daily','没有待复核的日报或预警。'],
  candidates:['候选策略','候选管理','#factor/candidates','从因子管理创建候选并提交筛选。'],
  combinations:['组合研究','策略组合','#combinations','两个交易条件一致的候选通过筛选并入库后，可以研究组合。'],
  accounts:['模拟跟踪','模拟盘','#paper','从已入库候选或验证通过的组合确认开户后，跟踪账户会显示在这里。']
};
const stages = {pending:'待筛选',running:'筛选中',passed:'通过待入库',admitted:'已入库',failed:'计算失败',rejected:'未通过'};
const sources = {ai:'AI 生成',demo:'本地演示',rule:'本地规则'};
const metrics = {excess:'超额收益',drawdown:'最大回撤',execution:'成交偏差',fees:'费用偏差'};
const pageSize = 12;
const link = (url,text) => `<a href="${esc(url)}">${esc(text)}</a>`;
const count = (rows,status) => rows.filter(r=>r.status===status).length;

function review(r) {
  if(r.kind==='daily')return {
    title:r.title, status:'研究日报', href:'#factor/daily/'+r.job,
    detail:`行情 ${r.snapshot} · 第 ${r.attempt} 次 · ${labels[r.status]}`,
    extra:r.error||'', action:'复核日报', tone:r.status==='success'?'queued':'failed'
  };
  const format=['fees','execution'].includes(r.metric) ? v=>'¥'+money(v) : pct;
  return {
    title:r.title, status:'模拟预警', href:`#paper/${r.account_id}/alert-${r.id}`,
    detail:`${r.day} · ${metrics[r.metric]} ${format(r.value)} · 阈值 ${format(r.threshold)}${r.replay?' · 历史回放':''}`,
    action:'复核预警', tone:'failed'
  };
}

function account(a,sourceAvailable) {
  const problem=[a.error&&'推进失败 · '+a.error,a.comparison_error&&'核对失败 · '+a.comparison_error]
    .filter(Boolean).join(' · ');
  const status=problem?'异常':a.pending?'待复核':a.days>=a.window?'跟踪中':'观察中';
  const text=`${a.day} · ${a.replay?'历史回放 · ':''}${a.auto?'自动推进':'手动推进'} · 累计净收益 ${pct(a.net_return)}`;
  const measure=`观察 ${a.days||0}/${a.window} 日 · 超额 ${pct(a.excess)} · 回撤 ${pct(a.drawdown)}`;
  return {
    title:a.title, status, href:'#paper/'+a.id, action:'查看账户', tone:problem||a.pending?'failed':'',
    detail:text, extra:measure+(a.pending?` · ${a.pending} 条待复核`:'')+(problem?' · '+problem:''),
    links:!sourceAvailable ? '<small>来源记录已移除，账户保留锁定方案</small>' :
      a.candidate_id ? link('#factor/candidates/'+a.candidate_id,'来源候选') : link('#combinations/'+a.job,'来源组合')
  };
}

function groups(data) {
  const tracked=new Map();
  for(const a of data.accounts){
    const key=a.candidate_id||a.job;
    if(!tracked.has(key))tracked.set(key,[]);
    tracked.get(key).push(link('#paper/'+a.id,'跟踪账户 · '+a.title));
  }
  const candidates=data.candidates.map(c=>{
    const tracking=tracked.get(c.id)||[];
    const links=c.job?[link('#factor/screen/'+c.job,'最近筛选'),...tracking]:tracking;
    return {title:c.title, status:stages[c.lifecycle], href:'#factor/candidates/'+c.id, action:'查看候选',
      detail:`#${c.id} · ${sources[c.source]||c.source} · 筛选 ${c.screen_count} 次 · ${new Date(c.created).toLocaleDateString('zh-CN')} 创建`,
      links:links.join(''),tone:({failed:'failed',running:'running',pending:'queued',rejected:'queued'})[c.lifecycle]||''};
  });
  const combinations=data.combinations.map(c=>{
    const tracking=tracked.get(c.job)||[];
    const status={passed:tracking.length?'已跟踪':'通过待跟踪',rejected:'验证未通过',empty:'无合格组合'}[c.status]||labels[c.status];
    const stage=c.status==='empty'?'本次筛选无符合条件的组合':
      c.status==='running'?`${c.stage} · ${c.progress}%`:c.stage;
    const detail=[`快照 ${c.snapshot}`,`${c.pool_size} 个候选`,c.winners.join(' ＋ '),
      (!c.winners.length||c.status==='running')&&stage].filter(Boolean).join(' · ');
    const metrics=c.net_return==null?'':`样本外净收益 ${pct(c.net_return)} · 最大回撤 ${pct(c.drawdown)}`;
    const extra=[metrics,c.error].filter(Boolean).join(' · ');
    return {title:c.title,status,detail,extra,href:'#combinations/'+c.job,action:'查看研究',
      links:tracking.join(''),tone:({failed:'failed',rejected:'failed',running:'running',passed:''})[c.status]??'queued'};
  });
  const sourcesAvailable=new Set([...data.candidates.map(c=>c.id),...data.combinations.map(c=>c.job)]);
  const accounts=data.accounts.map(a=>account(a,sourcesAvailable.has(a.candidate_id||a.job)));
  return {reviews:data.reviews.map(review), candidates, combinations, accounts};
}

function cards(all,tab) {
  const {reviews,candidates,combinations,accounts}=all;
  const note={
    reviews:`${count(reviews,'模拟预警')} 条预警 · ${count(reviews,'研究日报')} 份日报`,
    candidates:`${count(candidates,'通过待入库')} 待入库 · ${count(candidates,'已入库')} 已入库`,
    combinations:`${count(combinations,'通过待跟踪')} 通过待跟踪`,
    accounts:`${count(accounts,'异常')} 异常 · ${count(accounts,'观察中')} 观察中`
  };
  return `<nav class="overviewCards" aria-label="研究分类">${Object.entries(all).map(([key,items])=>
    `<a href="#research/${key}" class="${key===(tab||'reviews')?'highlight':''}" ${key===tab?'aria-current="page"':''}>
      <span>${sections[key][0]} <span aria-hidden="true">↗</span></span>
      <strong>${items.length}</strong><small>${note[key]}</small></a>`).join('')}</nav>`;
}

function row(r) {
  return `<article class="overviewItem list">
    <div><div class="tools"><span class="pill ${r.tone}">${esc(r.status)}</span>${link(r.href,r.title)}</div>
    <p>${esc(r.detail)}</p>${r.extra?`<p>${esc(r.extra)}</p>`:''}
    ${r.links?`<div class="overviewSources">${r.links}</div>`:''}</div>
    ${link(r.href,r.action+' →')}</article>`;
}

function heading(key) {
  const [name,label,url]=sections[key];
  return `<div class="row"><h2>${name}</h2>${link(url,label+' →')}</div>`;
}

function preview(all) {
  return Object.entries(all).map(([key,items])=>{
    const limit=3;
    const rows=items.slice(0,limit);
    if(key==='reviews' && count(items,'研究日报') && !count(rows,'研究日报')){
      rows[limit-1]=items.find(r=>r.status==='研究日报');
    }
    return `<section>${heading(key)}${rows.map(row).join('')||`<p>${sections[key][3]}</p>`}
      ${items.length>limit?`<div class="list">${link('#research/'+key,'查看全部 '+items.length+' 项 →')}</div>`:''}</section>`;
  }).join('');
}

function filtered(items,status,q) {
  const words=q.toLowerCase().split(/\s+/);
  return items.filter(r=>(!status||r.status===status)&&
    words.every(w=>[r.title,r.detail,r.extra,r.status].join(' ').toLowerCase().includes(w)));
}

function list(key,items) {
  const state=new URLSearchParams(location.hash.split('/')[2]);
  const statuses=[...new Set(items.map(r=>r.status))];
  $('overviewBody').innerHTML=`<section>${heading(key)}
    <div class="tools overviewFilters">
      <select id="overviewStatus" aria-label="按状态筛选"><option value="">全部状态</option>
      ${statuses.map(s=>`<option value="${esc(s)}">${esc(s)}（${count(items,s)}）</option>`).join('')}</select>
      <input type="search" id="overviewQuery" maxlength="100" placeholder="搜索名称、日期或指标" aria-label="搜索研究记录">
    </div><div id="overviewRows"></div></section>`;
  const status=$('overviewStatus'),query=$('overviewQuery');
  status.value=statuses.includes(state.get('status'))?state.get('status'):'';
  query.value=(state.get('q')||'').slice(0,100);
  function render(number){
    const rows=filtered(items,status.value,query.value.trim());
    const pages=Math.max(1,Math.ceil(rows.length/pageSize));
    number=Math.min(pages,Math.max(1,Math.trunc(number)||1));
    const start=(number-1)*pageSize;
    $('overviewRows').innerHTML=`<p>共 ${rows.length} 项</p>
      ${rows.slice(start,start+pageSize).map(row).join('')||`<p>${items.length?'没有匹配记录，请更换筛选条件。':sections[key][3]}</p>`}
      ${pages>1?`<div class="row list"><button id="overviewPrev" ${number===1?'disabled':''}>上一页</button>
        <small>${number} / ${pages}</small><button id="overviewNext" ${number===pages?'disabled':''}>下一页</button></div>`:''}`;
    if(pages>1)for(const [id,delta] of [['overviewPrev',-1],['overviewNext',1]]){
      $(id).onclick=()=>{render(number+delta);$('overviewBody').scrollIntoView();};
    }
    const params=new URLSearchParams();
    if(status.value)params.set('status',status.value);
    if(query.value)params.set('q',query.value);
    if(number>1)params.set('page',number);
    history.replaceState(history.state,'','#research/'+key+(params.toString()?'/'+params:''));
  }
  status.onchange=query.oninput=()=>render(1);
  render(Number(state.get('page')));
}

export async function researchPage(current,tab) {
  const signal=typeof navRequests!=='undefined'?navRequests.next('overview'):undefined;
  let data;
  try{
    data=await (signal?api('research/overview',undefined,undefined,{signal}):api('research/overview'));
  }catch(err){
    if(typeof isAbortError==='function'&&isAbortError(err))return;
    throw err;
  }
  if(current!==version)return;
  const all=groups(data);
  if(!Object.hasOwn(all,tab))tab=null;
  page.innerHTML=`<div class="row"><div><h1>研究总览</h1>
    <p>更新于 ${fmt(data.created*1000)}</p></div>
    <div class="tools">${tab?link('#research','← 返回总览'):''}<button id="refreshResearch">刷新</button></div>
    </div>${cards(all,tab)}<div id="overviewBody" class="${tab?'':'overviewSummary'}">${tab?'':preview(all)}</div>`;
  $('refreshResearch').onclick=()=>navigate();
  if(tab)list(tab,all[tab]);
}
