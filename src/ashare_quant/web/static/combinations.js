// Queue and paper account actions use server-side frozen strategy definitions.
const endpoint='combinations';
const back='<a class="back" href="#combinations">← 策略组合</a>';
const methods={equal:'固定等权',grid:'等权与 10% 步长组合',inverse_volatility:'波动率倒数',minimum_variance:'最小方差'};
const pending=r=>['queued','running','cancelling'].includes(r.status);
const percent=v=>v==null?'—':(v*100).toFixed(2)+'%';
const dateField=(name,label,value,min=opts.first)=>input(name,label,value,`type="date" min="${esc(min)}" max="${esc(opts.last)}"`);
const field=(name,title,value,min,max,step=1)=>input(name,title,value,`type="number" min="${min}" max="${max}" step="${step}"`);
const offset=(day,delta)=>new Date(Date.parse(day)+delta*86400000).toISOString().slice(0,10);
const title=p=>esc(opts.universes[p.universe]||p.universe)+' · 每 '+num(p.interval)+' 日调仓 · 仓位 '+percent(p.exposure);

function templateInfo(t){
  return `<p>${title(t.case.portfolio)} · 初始资金 ¥${money(t.cash)} · 基准 ${esc(opts.benchmarks[t.benchmark])}</p>
    <details class="list"><summary>交易成本与风控</summary>
      <p>${Object.entries(t.trading).map(([k,v])=>esc(costNames[k]||k)+' '+esc(v)).join(' · ')}</p>
      <p>信号风控 ${esc(riskSummaryText(t.case.signal_risk))} · 账户风控 ${esc(riskSummaryText(t.case.account_risk))}</p></details>`;
}

function home(groups,reports){
  const ready=groups.filter(g=>g.members.length>=2);
  return `<div class="row"><h1>策略组合</h1><a class="btn" href="#factor/candidates">候选管理 →</a></div>
    <p>按交易条件匹配已入库且通过筛选的策略。先比较独立账户的每日净收益，再用同一资金账户回测组合。</p>
    ${ready.length&&opts.last?`<form id="comboForm"><section>
      <div class="row"><h2>选择候选池</h2><small>行情快照 ${esc(opts.snapshot)}</small></div>
      <div class="fields comboSetup">${input('name','研究名称','策略组合 · '+opts.last,'type="text" maxlength="60"')}
        <label>交易条件<select name="group">${ready.map((g,i)=>`<option value="${i}">${i+1} · ${title(g.template.case.portfolio)} · ${g.members.length} 个策略</option>`).join('')}</select></label></div>
      <div id="pool"></div>
    </section><section><h2>筛选设置</h2>
      <div class="fields">
        ${field('size','每组策略数',2,2,8)}
        ${field('limit','最多回测方案数',20,1,100)}
        ${field('correlation','相关系数绝对值上限',.8,0,1,.01)}
        ${field('cap','单策略权重上限（%）',100,1,100)}
        <label>分配方式<select name="method">${choices(methods,'equal')}</select></label>
      </div>
      <p id="comboHint"></p>
      <div class="fields">
        ${dateField('trainStart','样本内开始','')}${dateField('trainEnd','样本内结束','')}
        ${dateField('testStart','样本外开始','')}${dateField('testEnd','样本外结束',opts.last)}
      </div>
      <div class="fields comboSetup">
        ${field('min_return','验证最低累计净收益（%）',0,-100,1000,.01)}
        ${field('max_drawdown','验证最大回撤上限（%）',25,0,100,.01)}
      </div>
      <p>样本外必须晚于样本内和所选策略的原筛选结束日。只验证样本内第一名一次，验证结果不参与排名。</p>
      <div class="row submit"><span id="comboIssue" class="error" role="alert"></span><button class="primary">提交组合研究 →</button></div>
    </section></form>`:`<section><h2>暂时无法生成组合</h2>
      <p>${opts.last?'需要至少两个交易条件相同的候选通过自动筛选并确认入库。请检查股票池、调仓间隔、仓位、资金、基准、费用和风控。':'请先准备本地行情。'}</p>
      ${groups.map(g=>`<p>${esc(g.members[0].title)} · ${title(g.template.case.portfolio)} · ${g.members.length} 个</p>`).join('')}
      <a href="#factor/screen">查看自动筛选 →</a></section>`}
    <section><h2>研究记录</h2>${reports.map(r=>`<div class="row list"><div><a href="#combinations/${esc(r.id)}">${esc(r.label)}</a>
      <p>${fmt(r.created*1000)} · 快照 ${esc(r.snapshot)} · ${esc(r.stage)}</p></div>${pill(r.status)}</div>`).join('')||'<p>暂无组合研究。</p>'}</section>`;
}

function defaultPeriods(days,members){
  if(!members.length||!days.length)return null;
  // The first trade uses the previous session's signal, after all required history.
  const first=1+Math.max(...members.map(m=>m.warmup));
  const cutoff=members.map(m=>m.end).sort().at(-1);
  const earliest=days.findIndex((d,i)=>i>=first+3&&d>cutoff);
  if(earliest<0||earliest>days.length-2)return null;
  const target=offset(days.at(-1),-90);
  const split=Math.max(earliest,Math.min(days.length-2,days.findIndex(d=>d>=target)));
  const yearAgo=offset(days[split],-365);
  const start=Math.max(first,Math.min(split-3,days.findIndex(d=>d>=yearAgo)));
  return {trainStart:days[start],trainEnd:days[split-1],testStart:days[split],testEnd:days.at(-1)};
}

function bindForm(current,groups,days){
  const form=$('comboForm');
  if(!form)return;
  const f=form.elements, ready=groups.filter(g=>g.members.length>=2);
  const group=()=>ready[Number(f.group.value)];
  const selected=()=>group().members.filter((m,i)=>$('member'+i).checked);
  const cutoff=()=>selected().map(m=>m.end).sort().at(-1);
  let suggested,edited=false;
  function draw(){
    const g=group();
    $('pool').innerHTML=templateInfo(g.template)+`<div class="row list"><b id="selectedCount"></b><small>按候选编号从新到旧预选，最多 12 个</small></div>
      <div class="comboMembers">${g.members.map((m,i)=>`<label class="corrChoice">
        <input type="checkbox" id="member${i}" ${i<12?'checked':''}>
        <span><b>${esc(m.title)}</b> · ${m.count} 只<br><small>${m.holdout?'样本外通过':'样本内通过'} · 截至 ${esc(m.end)}</small></span></label>`).join('')}</div>`;
    edited=false;
    dates();
  }
  function dates(){
    suggested=defaultPeriods(days,selected());
    f.trainStart.min=days[1]||opts.first;
    if(!edited){
      for(const key of ['trainStart','trainEnd','testStart','testEnd'])f[key].value=suggested?.[key]||'';
    }
    refresh();
  }
  let submitting=false;
  function refresh(){
    const n=selected().length,k=Number(f.size.value),cap=Number(f.cap.value), end=cutoff();
    $('selectedCount').textContent='已选 '+n+' 个候选';
    const strength=k>=2?Math.min(80,Math.floor((cap*k-100)/(k-1))):0;
    const dynamic=['minimum_variance','inverse_volatility'].includes(f.method.value);
    $('comboHint').textContent=dynamic?'以等权为基础，回看 60 个交易日，按上限将动态占比设为 '+(strength>0?strength:0)+'%。':'先按组内最高绝对相关系数从低到高测试等权组合。步长模式再测试接近等权的其他分配。';
    const error=n<2||n>12?'请选择 2 至 12 个候选':!Number.isInteger(k)||k<2||k>8?'每组策略数须为 2 至 8 的整数':k>n?'每组策略数不能超过候选数':
      cap*k<100||dynamic&&strength<1?'请提高单策略权重上限':
      end>=opts.last?'原筛选截至 '+end+'，暂无后续行情，可取消选择该候选或等待更新':
      !suggested?'行情不足，请为信号预热、样本内 3 个交易日和样本外 2 个交易日预留数据，或调整候选。':
      f.testStart.value&&f.testStart.value<=[end,f.trainEnd.value].sort().at(-1)?'样本外开始日须晚于 '+[end,f.trainEnd.value].sort().at(-1):'';
    $('comboIssue').textContent=error;
    form.querySelector('button').disabled=submitting||!!error;
  }
  f.group.onchange=draw;
  form.oninput=event=>{
    if(event.target.type==='date')edited=true;
    if(event.target!==f.group)refresh();
  };
  $('pool').onchange=dates;
  draw();
  form.onsubmit=async event=>{
    event.preventDefault();
    refresh();
    if(form.querySelector('button').disabled)return;
    const n=k=>Number(f[k].value);
    const body={snapshot:opts.snapshot,name:f.namedItem('name').value,members:selected().map(m=>m.ref),
      periods:[{start:f.trainStart.value,end:f.trainEnd.value},{start:f.testStart.value,end:f.testEnd.value}],
      rules:{method:f.method.value,size:n('size'),limit:n('limit'),cap:n('cap'),correlation:n('correlation'),
        min_return:n('min_return')/100,max_drawdown:n('max_drawdown')/100}};
    const button=form.querySelector('button');
    submitting=true;
    button.disabled=true;
    try{
      const result=await enqueue(body,form,endpoint);
      if(current===version)location.hash=endpoint+'/'+result.id;
    }catch(error){
      if(current===version){submitting=false;refresh();$('comboIssue').textContent=error.message;}
    }
  };
}

function trackForm(report){
  const end=report.plan.windows[1].actual_end;
  if(!opts.last||opts.last<end)return '<p>当前行情未覆盖验证结束日，无法开户。</p>';
  return `<details class="panel"><summary>启动模拟跟踪</summary>
    <p>开户行情快照 ${esc(opts.snapshot)}。锁定第一名的因子版本、权重设置、交易成本和风控。首个信号日不得早于验证结束日。默认从最新交易日收盘开始，选择更早日期会回放至开户快照的最后一个交易日。</p>
    <form id="comboTrack"><div class="fields comboSetup">
      ${input('name','账户名称',report.label,'type="text" maxlength="64"')}
      ${dateField('start','首个信号日',opts.last,end)}</div>
      <h3>滚动预警阈值</h3><div class="fields">
      ${field('window','观察期（交易日）',20,1,252)}
      ${field('excess','跑输基准（百分点）',5,.01,100,.01)}
      ${field('drawdown','最大回撤（%）',10,.01,100,.01)}
      ${field('execution','成交偏差（元）',1000,.01,1e12,.01)}
      ${field('fees','费用偏差（元）',100,.01,1e12,.01)}</div>
      <label class="check"><input type="checkbox" name="auto">自动推进模拟盘</label>
      <label class="check"><input type="checkbox" name="confirm" required>已核对组合、验证结果及账户设置，确认创建每日选股和模拟账户</label>
      <div class="row submit"><span id="trackIssue" role="alert" class="error"></span><button class="primary">确认并启动</button></div>
    </form></details>`;
}

function bindTracking(current,id){
  const form=$('comboTrack');
  if(!form)return;
  form.onsubmit=async event=>{
    event.preventDefault();
    const values=new FormData(form), n=k=>Number(values.get(k)), button=form.querySelector('button');
    button.disabled=true;
    try{
      const account=await api(endpoint+'/'+id+'/track',{name:values.get('name'),start:values.get('start'),
        snapshot:opts.snapshot,auto:values.has('auto'),confirm:values.has('confirm'),
        rules:{window:n('window'),excess:n('excess')/100,drawdown:n('drawdown')/100,fees:n('fees'),execution:n('execution')}});
      if(current===version)location.hash='paper/'+account.id;
    }catch(error){
      if(current===version){button.disabled=false;$('trackIssue').textContent=error.message;}
    }
  };
}

function reportView(report){
  const {plan,result:r}=report, {rules,members,windows,template}=plan;
  const byId=new Map(members.map(m=>[m.id,m]));
  const names=row=>row.ids.map((id,i)=>esc(byId.get(id).title)+(row.weights?' '+percent(row.weights[i]):'')).join(' ＋ ');
  const headers=['净收益','基准收益','最大回撤','夏普','日均换手','成交笔数','费用（元）'];
  const metrics=m=>[colored(m.net_return),pct(m.benchmark_return),pct(m.max_drawdown),num(m.sharpe_ratio),percent(m.average_daily_turnover),num(m.fills),money(m.fees)];
  const dynamic=rules.strength?' · 回看 60 日 · 动态占比 '+rules.strength+'%':'';
  let html=back+`<div class="row"><h1>${esc(report.label)}</h1>${pill(report.status)}</div>
    <p>快照 ${esc(plan.snapshot)} · ${esc(report.stage)} ${pending(report)?report.progress+'%':''}</p>
    ${pending(report)?`<progress max="100" value="${report.progress}"></progress>
      <a href="#jobs">前往队列查看或取消 →</a>`:''}
    ${report.error?`<p class="error">${esc(report.error)}</p>`:''}
    <section><h2>研究设置</h2>${templateInfo(template)}
      <p>${members.length} 个候选 · 每组 ${rules.size} 个 · 最多 ${rules.limit} 个方案 · |相关系数| ≤ ${rules.correlation}</p>
      <p>${methods[rules.method]}${dynamic} · 单策略权重上限 ${rules.cap}%</p>
      ${windows.map((w,i)=>`<p>${i?'样本外':'样本内'} · ${esc(w.actual_start)} 至 ${esc(w.actual_end)} · ${w.trading_days} 日</p>`).join('')}
      <details class="list" data-details-key="combo-members"><summary>候选来源与锁定公式</summary>
        ${members.map(m=>`<p><b>${esc(m.title)}</b> · 选 ${m.count} 只 · <a href="#factor/screen/${esc(m.job)}">原筛选截至 ${esc(m.end)} ↗</a>
        <br><code>${esc(m.expression)}</code></p>`).join('')}</details>
    </section>`;
  if(!r)return html;
  const best=r.ranking[0],v=r.validation;
  if(best){
    html+=`<section><div class="row"><h2>已锁定的第一名</h2>
        <span class="pill ${v?.passed?'success':v?'failed':''}">${v?v.passed?'样本外通过':'样本外未通过':'尚未完成验证'}</span></div>
      <h3 class="title">${names(best)}</h3>
      <p>${methods[rules.method]}${dynamic}${dynamic?' · 上方为基础权重':''}</p>
      ${table(['区间',...headers],[['样本内',...metrics(best.metrics)],...(v?[['样本外',...metrics(v.metrics)]]:[])])}
      <p>验证要求有成交、净收益不低于 ${percent(rules.min_return)}、最大回撤幅度不超过 ${percent(rules.max_drawdown)}。仅第一名参与验证。重复使用同一验证区间选参可能导致过拟合。</p>
      ${v&&dynamic?`<p>沿用基础权重次数 · 样本内 ${best.metrics.fallbacks} 次 · 样本外 ${v.metrics.fallbacks} 次</p>`:''}
      ${v?.passed&&report.status==='success'?trackForm(report):''}</section>
      ${v?.dates?chart('','','样本外收益与回撤'):''}
      <section><h2>样本内排名</h2>
      <p>共 ${r.available} 个合规方案，已尝试 ${r.ranking.length+r.failed.length} 个。净收益、夏普、回撤、日均换手的相对排名各占 25%，回撤幅度和换手越低越好。得分仅用于本次排序。</p>
      ${table(['排名','组合与基础权重','得分','最高 |相关|',...headers],
        r.ranking.map((item,i)=>[i+1,names(item),num(item.score),item.correlation.toFixed(3),...metrics(item.metrics)]))}
      </section>`;
  }else html+='<section><h2>没有可验证的组合</h2><p>请查看独立回测、相关性和排除原因。</p></section>';
  const rejected=[...r.excluded,...r.failed];
  return html+`<section><h2>独立账户与相关性</h2>
    <p>以相同样本内交易日的扣费后日收益计算 Pearson 相关系数。组合中任意一对超过绝对值上限即排除。</p>
    ${r.solo.length?table(['候选',...headers],r.solo.map(item=>[names(item),...metrics(item.metrics)])):''}
    ${r.pairs.length?table(['策略对','相关系数','处理'],r.pairs.map(p=>[names(p),p.correlation.toFixed(4),p.excluded?'<span class="pill failed">排除</span>':'保留'])):''}
    ${rejected.length?`<h3 class="title">未参与排名</h3>${rejected.map(item=>`<p>${names(item)} · ${esc(item.reason)}</p>`).join('')}`:''}
    </section>`;
}

export async function combinationPage(current,id){
  if(!id){
    const signal=typeof navRequests!=='undefined'?navRequests.next('combinations-list'):undefined;
    let res;
    try{
      res=await (signal?api(endpoint,undefined,undefined,{signal}):api(endpoint));
    }catch(error){
      if(typeof isAbortError==='function'&&isAbortError(error))return;
      throw error;
    }
    if(current!==version)return;
    const {groups,reports,days}=res;
    page.innerHTML=home(groups,reports);
    bindForm(current,groups,days);
    return;
  }
  const req=typeof createRequestScope==='function'?createRequestScope():null;
  let timer,removeChart;
  dispose=()=>{clearTimeout(timer);req?.abortAll();removeChart?.();};
  const later=()=>setTimeout(()=>update(true).catch(error=>{
    if(typeof isAbortError==='function'&&isAbortError(error))return;
    if(current===version)notice(error.message);
  }),2000);
  async function update(poll=false){
    if(current!==version)return;
    if(poll&&document.hidden){timer=later();return;}
    let report;
    try{
      const signal=req?.next('report');
      const reqOpts=signal?{signal,...(poll?{priority:'low'}:{})}:undefined;
      report=await (reqOpts?api(endpoint+'/'+encodeURIComponent(id),undefined,undefined,reqOpts):api(endpoint+'/'+encodeURIComponent(id)));
    }catch(error){
      if(typeof isAbortError==='function'&&isAbortError(error))return;
      throw error;
    }
    if(current!==version)return;
    const ui=typeof captureUiState==='function'?captureUiState(page):null;
    page.innerHTML=reportView(report);
    if(typeof restoreUiState==='function')restoreUiState(page,ui);
    if(pending(report))timer=later();
    else{
      bindTracking(current,id);
      const v=report.result?.validation;
      if(v?.dates){
        const lines=[{name:'锁定组合',nav:v.nav},
          {name:opts.benchmarks[report.plan.template.benchmark],benchmark:true,nav:v.benchmark_nav}];
        for(const line of lines){
          let high=1;
          line.dd=line.nav.map(x=>x/(high=Math.max(high,x))-1);
        }
        removeChart=mountChart({dates:v.dates,lines});
      }
    }
  }
  await update();
}
