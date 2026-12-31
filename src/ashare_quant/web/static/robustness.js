'use strict';

// Preserve the source configuration (including historical risk settings) as the control.
function studyForm(r,key){
  const o=r.options,saved=r.batch,stress=saved?.stress??{};
  const reuse=saved||isMulti(r);
  const items=key?r.cases.filter(c=>c.key===key&&c.status==='success'):reuse?r.cases:[];
  if(!items.length||!opts.last)throw Error('请选择已完成的回测方案，并确认行情可用');
  const multiple=items.length>1;
  const periods=o.periods??[{start:o.start,end:o.end}];
  const axes=multiple?[]:studyAxes(items[0].config);
  const pool=items[0].config.portfolio.universe;
  const name=r.retryName||runTitle(r)+(reuse?'':' · 稳健性分析');
  const defaults=saved||o.analysis;
  const source=defaults?.source||(r.id&&!saved?[r.id,...(multiple?[]:[items[0].key])].join('/'):'');
  const config={version:1,cases:Object.fromEntries(items.map(c=>[c.key,c.config]))};
  const hasStress=stress.fees||stress.slippage||stress.offsets?.length||stress.pools?.length||stress.capacity;
  const offsetDefault=periods.every(w=>w.trading_days>3||(!w.trading_days&&Date.parse(w.end)-Date.parse(w.start)>10*86400000))?'1, 3':'';
  const checked=v=>v?'checked':'';
  const costs=Object.fromEntries(Object.keys(costNames).map(k=>[k,o[k]??opts.trading[k]]));
  page.innerHTML=`<a class="back" href="#history/${historyTab(r)}">← 返回回测管理</a>
    <section class="hero"><h1>稳健性分析</h1><p>${esc(runTitle(r))} · 每户初始资金 ¥${money(o.cash)}</p>
    ${items.map(({config:c,key})=>`<p>${multiple?esc(key)+' · ':''}${esc(opts.universes[c.portfolio.universe])} ·
      ${c.portfolio.allocation?esc(allocationLabel(c.portfolio.allocation))+' · 基础权重 ':''}${c.strategies.map(s=>esc(opts.models[s.name]?.title||s.name)+' '+shareText(s.weight)).join(' · ')} · 目标仓位 ${num(c.portfolio.exposure*100)}% · 每 ${c.portfolio.interval} 日调仓</p>`).join('')}</section>
    <form id="form" novalidate data-portfolios="${items.length}">
    <section class="runSettings"><h2>分析设置</h2>
    <div class="fields studyNames"><label>报告名称<input id="runName" maxlength="80" required value="${esc(name.slice(0,80))}"></label>
    <label>研究假设（选填）<input id="studyName" maxlength="160" placeholder="相同假设可在实验记录中一起查询" value="${esc(defaults?.study)}"></label></div>
    <details class="list"><summary>原方案与交易设置</summary>
    <p>沿用原方案的资金、仓位、风控和成本，使用当前行情 ${esc(opts.snapshot)} 与当前策略代码。${o.snapshot&&opts.snapshot!==o.snapshot?'原快照为 '+esc(o.snapshot)+'。':''}</p>
    <p>${Object.entries(costs).map(([k,v])=>costNames[k]+' '+esc(v)).join(' · ')}</p>
    <p>基准 ${esc(benchmarkName(o.benchmark))}</p>
    ${items.map(({config:c,key})=>`<p>${multiple?esc(key)+' · ':''}信号风控 ${esc(c.signal_risk?.name||'无')} · 账户风控 ${esc(c.account_risk?.name||'无')}</p>`).join('')}
    </details></section>
    <section>${periodFields(periods)}
    <p>添加区间或按年拆分，逐段空仓起算。${multiple?'':'只做参数或压力测试时，保留一个区间即可。'}</p>
    <div id="reserveRow" hidden><label class="check"><input id="holdout" type="checkbox" ${checked(saved?.holdout)}>最后一段仅作样本外验证</label>
      <small>请预留未参与选参的后续日期，锁定组合后才能查看验证收益。</small></div>
    ${multiple?'<p class="hint">当前复用全部方案。若要做样本外验证、参数或压力测试，请在单个方案的「•••」中发起分析。</p>':''}
    </section>
    <section class="analysisModule" ${multiple?'hidden':''}>
      <h2><label class="check"><input type="checkbox" id="varyParams" aria-controls="paramSettings" ${checked(saved&&Object.keys(saved.grid).length)}>参数敏感性</label></h2>
      <fieldset id="paramSettings"><div class="row"><p>改变回看期、持股数或调仓间隔。</p>
      <div class="tools"><button type="button" id="suggestGrid" class="subtle">填入相邻值</button><button type="button" id="clearGrid" class="subtle">清空</button></div></div>
      <p>多个值用逗号分隔，只测试填写的值。留空沿用原值。若候选中没有原方案，单独增加 1 组对照。</p>
      <div id="gridFields" class="fields">${axes.map(a=>`<label>${esc(a.title)} · 原值 ${esc(a.value)}
        <input type="text" data-axis="${esc(a.id)}" data-base="${esc(a.value)}" placeholder="固定为 ${esc(a.value)}"
          value="${esc(saved?.grid[a.id]?.join(', '))}"></label>`).join('')}</div>
      </fieldset>
    </section>
    <section class="analysisModule" ${multiple?'hidden':''}>
      <h2><label class="check"><input type="checkbox" id="runStress" aria-controls="stressSettings" ${checked(hasStress)}>压力测试</label></h2>
      <fieldset id="stressSettings"><p>每次只改变原方案的一项条件，单独对照，不参与排名和样本外验证。</p>
      <div class="tools list">
        <label class="check"><input id="doubleFees" type="checkbox" ${checked(stress.fees??!saved)}>手续费翻倍（含最低费用）</label>
        <label class="check"><input id="doubleSlip" type="checkbox" ${checked(stress.slippage??!saved)}>滑点翻倍（含最低档数）</label>
      </div><div class="fields studyNames">
        <label>开始日偏移（交易日）<input id="offsets" placeholder="例如 -2, 2, 5" value="${esc(stress.offsets?.join(', ')??(!saved?offsetDefault:''))}"></label>
        <label>占前一交易日成交额上限（%）<input id="capacity" type="number" min="0.0001" step="any" max="100" placeholder="例如 1，留空跳过" value="${stress.capacity?stress.capacity*100:''}"></label>
      </div><small>对比股票池 · 保持原基准</small>
      <div class="tools">${Object.entries(opts.universes).filter(([k])=>k!==pool).map(([k,v])=>
        `<label class="check"><input type="checkbox" name="pool" value="${esc(k)}" ${checked(stress.pools?.includes(k))}>${esc(v)}</label>`).join('')}</div>
      </fieldset>
    </section>
    <p class="error" id="submitError" role="alert"></p>
    <div class="row submit"><small id="batchPreview" aria-live="polite"></small><button class="primary" type="submit">开始分析</button></div></form>`;
  const form=$('form');
  function fill(suggest){
    const count=$('periods').children.length;
    let size=count;
    const extra=stressCount(count);
    [...$('gridFields').querySelectorAll('input')].forEach((el,i)=>{
      const values=axes[i].neighbors;
      const use=suggest&&values.length>1&&size*values.length+extra<=opts.max_batch_accounts;
      el.value=use?values.join(', '):'';
      if(use)size*=values.length;
    });
    previewBatch();
  }
  $('suggestGrid').onclick=()=>fill(true);
  $('clearGrid').onclick=()=>fill(false);
  let suggested=!!saved&&Object.keys(saved.grid).length>0;
  function syncModules(){
    for(const id of ['varyParams','runStress']){
      const toggle=$(id),fields=$(toggle.getAttribute('aria-controls'));
      fields.hidden=fields.disabled=!toggle.checked;
    }
    if($('varyParams').checked&&!suggested){fill(true);suggested=true;}
  }
  syncModules();
  periodPreview();
  form.oninput=e=>{
    $('submitError').textContent='';
    e.target.removeAttribute('aria-invalid');
    e.target.parentElement.querySelector('.fieldError')?.remove();
    if(['varyParams','runStress'].includes(e.target.id))syncModules();
    if(e.target.type==='date')checkPeriod(e.target.closest('.periodRow'),form.dataset.checked==='1');
    previewBatch();
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    const submit=form.querySelector('[type=submit]');
    form.dataset.checked='1';
    if(submit.disabled||!checkPeriods()||!checkFields(form))return;
    form.dataset.submitting='1';
    submit.disabled=true;
    try{
      const batch=readBatch();
      const analysis={source,study:$('studyName').value.trim()};
      await enqueue({name:$('runName').value.trim(),config,snapshot:opts.snapshot,periods:readPeriods(),
        ...(batch?{batch:{...batch,...analysis}}:{analysis}),cash:o.cash,trading:costs,benchmark:o.benchmark??opts.default_benchmark},form);
      if(form.isConnected)location.hash='jobs';
    }catch(err){
      if(!form.isConnected)return;
      delete form.dataset.submitting;
      previewBatch();
      const row=$('periods').children[err.period-1];
      if(row){showPeriodError(row,err.message);row.scrollIntoView({block:'center'});}
      else $('submitError').textContent=err.message;
    }
  };
}

function studyAxes(base){
  const axes=[];
  function add(id,title,value,meta={}){
    const step=meta.type==='number'?Math.abs(value||1)*0.2:Math.max(1,Math.round(value*0.2));
    const values=[+(value-step).toPrecision(10),value,+(value+step).toPrecision(10)];
    const neighbors=values.filter(v=>v>=(meta.minimum??1)&&v<=(meta.maximum??Infinity)&&(!meta.enum||meta.enum.includes(v)));
    axes.push({id,title,value,neighbors});
  }
  base.strategies.forEach((s,i)=>{
    const m=opts.models[s.name];
    if(!m)throw Error('原方案因子已不可用，请先检查策略库');
    const prefix=base.strategies.length>1?`${i+1} · ${m.title} `:'';
    for(const [k,meta] of Object.entries(m.parameters)){
      if(['integer','number'].includes(meta.type)){
        const bounds={...meta};
        if(s.name==='double_ma'){
          const mid=Math.floor((s.params.fast+s.params.slow-1)/2);
          if(k==='fast')bounds.maximum=mid;
          if(k==='slow')bounds.minimum=mid+1;
        }
        if(s.name==='volume_momentum'){
          const mid=Math.floor((s.params.short_window+s.params.lookback)/2);
          if(k==='short_window')bounds.maximum=mid;
          if(k==='lookback')bounds.minimum=mid;
        }
        add(i+'.params.'+k,prefix+(meta.title||k),s.params[k],bounds);
      }
    }
    add(i+'.count',prefix+'持股数',s.count);
  });
  add('interval','调仓间隔（交易日）',base.portfolio.interval);
  return axes;
}

function stressCount(count){
  if(!$('runStress').checked)return 0;
  const offsets=$('offsets').value.trim().split(/[,，、\s]+/).filter(Boolean).length;
  const checked=$('form').querySelectorAll('#doubleFees:checked,#doubleSlip:checked,[name=pool]:checked').length;
  return (offsets+checked+Number(!!$('capacity').value))*(count-Number($('holdout').checked));
}

function readBatch(){
  function numbers(el){
    if(!el.value.trim())return [];
    const values=el.value.trim().split(/[,，、\s]+/).map(v=>v===''?NaN:Number(v));
    if(!values.every(Number.isFinite)||new Set(values).size!==values.length)
      throw Error(el.parentElement.textContent.trim()+' 请填写不重复的数字');
    return values;
  }
  const grid={};
  let needsControl=false;
  for(const el of $('gridFields').querySelectorAll('input:enabled')){
    const values=numbers(el);
    if(!values.length)continue;
    if(!values.includes(+el.dataset.base))needsControl=true;
    grid[el.dataset.axis]=values;
  }
  const stress={};
  if($('runStress').checked){
    stress.fees=$('doubleFees').checked;
    stress.slippage=$('doubleSlip').checked;
    stress.offsets=numbers($('offsets'));
    stress.pools=[...$('form').querySelectorAll('[name=pool]:checked')].map(el=>el.value);
    if($('capacity').value)stress.capacity=+$('capacity').value/100;
  }
  const holdout=$('holdout').checked;
  const size=Object.values(grid).reduce((n,v)=>n*v.length,1), count=$('periods').children.length;
  const extra=stressCount(count);
  const portfolios=Number($('form').dataset.portfolios);
  const groups=size+Number(needsControl);
  const total=groups*count*portfolios+extra;
  if($('varyParams').checked&&groups===1)throw Error('请填写至少一个不同于原值的参数，或关闭参数敏感性');
  if($('runStress').checked&&!extra)throw Error('请至少选择一项压力测试，或关闭压力测试');
  if(total>opts.max_batch_accounts)throw Error(`预计 ${total} 次，单次上限 ${opts.max_batch_accounts} 次，请减少参数或区间`);
  if(groups===1&&!extra&&!holdout){
    if(count<2)throw Error(portfolios>1?'请添加区间或按自然年拆分':'请添加区间，或勾选参数敏感性、压力测试');
    $('batchPreview').textContent=`${portfolios} 个方案 × ${count} 段，共 ${total} 次 · 保留各段持仓、成交和收益曲线`;
    return null;
  }
  $('batchPreview').textContent=`${batchCountLabel(groups,needsControl)} × ${count} 段${extra?' + '+extra+' 次压力测试':''}，共 ${total} 次 · 仅保存汇总 · 限时 ${opts.timeout_minutes} 分钟`;
  return {grid,holdout,stress};
}

function previewBatch(){
  $('reserveRow').hidden=$('periods').children.length<2||Number($('form').dataset.portfolios)>1;
  if($('reserveRow').hidden)$('holdout').checked=false;
  const box=$('batchPreview');
  const submit=$('form').querySelector('[type=submit]');
  try{readBatch();box.classList.remove('error');submit.disabled=!!$('form').dataset.submitting;}
  catch(err){
    box.textContent=err.message;
    box.classList.toggle('error',$('runStress').checked||$('varyParams').checked||$('periods').children.length>1);
    submit.disabled=true;
  }
}

const shareText=v=>v==null?'—':(v*100).toFixed(1)+'%';
function studyGrade(r){
  const b=r.batch,s=b.summary;
  if(r.status!=='success'||!s?.count)return '结果不完整';
  if(s.count<2)return b.control?'1 组候选':'仅原方案';
  return s.profit<.5?'多数未盈利':s.worst<0?'部分组合亏损':'各组均未亏损';
}
function studyCard(r){
  const s=r.batch.summary;
  if(r.batch.groups===1&&s)return `<small>原方案 ${pct(s.baseline)}${r.batch.stress_count?' · 压力测试 '+r.batch.stress_count+' 次':''}${r.batch.holdout?' · 样本外验证':''}</small>`;
  return s?`<small>${studyGrade(r)} · 盈利占比 ${shareText(s.profit)}</small>
    <small>平均 ${pct(s.average)} · 最差 ${pct(s.worst)}</small>`:'';
}

function studyPeriods(r,groups,base,parameters){
  const benchmark=benchmarkName(activeBenchmark(r));
  const complete=groups.filter(g=>g.stats);
  const n=r.options.periods.length-Number(r.batch.holdout);
  const onlyBase=r.batch.groups===1;
  const rows=r.options.periods.slice(0,n).map((_,i)=>{
    const original=base?.parts[i].metrics;
    const indexReturn=original?.benchmark_return??complete[0]?.parts[i].metrics.benchmark_return;
    const row=[esc(batchPeriod(r,i)),colored(original?.net_return),colored(indexReturn)];
    if(onlyBase)return [...row,benchmarkGap(original?.excess_return,benchmark)];
    if(indexReturn==null)return [...row,'—'];
    const winners=complete.filter(g=>g.parts[i].metrics.excess_return>0)
      .sort((a,b)=>b.parts[i].metrics.net_return-a.parts[i].metrics.net_return);
    const count=complete.length?`${winners.length} 组（共 ${complete.length} 组）`:'—';
    if(!winners.length)return [...row,count];
    return [...row,`<details class="periodWinners"><summary>${count}</summary>
      <ul>${winners.map(g=>`<li><span>${parameters(g)}</span>
        <small>净收益 ${colored(g.parts[i].metrics.net_return)}</small></li>`).join('')}</ul>
      </details>`];
  });
  return `<h2 class="title">各段表现</h2>
    <p>每段净收益超过同期${esc(benchmark)} 的涨跌幅，就算跑赢。${onlyBase?'':'点击跑赢的组数，按该段净收益从高到低查看参数组合。'}</p>
    ${table(['回测区间','原方案净收益',esc(benchmark)+' 收益',onlyBase?'原方案与基准相比':'跑赢基准的候选'],rows)}`;
}

function studyOverview(r,groups,analysis,base){
  const b=r.batch, s=b.summary, n=r.options.periods.length-Number(b.holdout);
  const useOriginal=base&&!b.control;
  const returns=groups.filter(g=>g.stats).map(g=>g.stats.mean);
  const warnings=[];
  if(s.overlap)warnings.push('排名区间存在重叠，同一交易日可能被重复统计。');
  if(s.count<groups.length||(b.control&&!base?.stats)||b.stress_failed)warnings.push('部分测试未成功，请检查错误后再判断。');
  if(s.count>1&&s.profit<.5)warnings.push('盈利组合不足一半，选中高收益参数可能高估策略表现。');
  if(!b.holdout)warnings.push('没有预留样本外区间。');
  if(analysis.unknown_source)warnings.push('原回测已清理，无法核对原方案是否用过验证区间。');
  if(analysis.prior)warnings.push(`同一组策略已有 ${analysis.prior} 次实验使用过验证段内的日期，验证可能不独立。`);
  const spread=Object.entries(b.grid).map(([axis,values])=>{
    const rest=Object.keys(b.grid).filter(k=>k!==axis);
    const peers=groups.filter(g=>g.stats&&(!useOriginal||rest.every(k=>batchValue(g.config,k)===batchValue(base.config,k))));
    const rows=values.map(v=>{
      const sample=peers.filter(g=>batchValue(g.config,axis)===v);
      const avg=sample.length?sample.reduce((a,g)=>a+g.stats.mean,0)/sample.length:null;
      return [v,avg];
    });
    const vals=rows.map(x=>x[1]).filter(x=>x!=null);
    const range=vals.length>1?Math.max(...vals)-Math.min(...vals):null;
    if(range>=.05)warnings.push(`${b.labels[axis]}变化时，收益相差 ${money(range*100)} 个百分点。`);
    return `<div class="list"><h3>${esc(b.labels[axis])}</h3><div class="tools">
      ${rows.map(([v,avg])=>`<span>${batchParameter(b,axis,v)}${base&&batchValue(base.config,axis)===v?'（原值）':''}　${colored(avg)}</span>`).join('')}
      </div></div>`;
  }).join('');
  const dist=[['低于 −10%',v=>v<-.1],['−10% 至 0%',v=>v>=-.1&&v<=0],['0% 以上至 10%',v=>v>0&&v<=.1],['高于 10%',v=>v>.1]];
  const stress=analysis.stress.map(t=>{
    const original=base?.parts[t.period-1].metrics, m=t.metrics;
    const gap=m&&original?m.net_return-original.net_return:null;
    const label=`${batchPeriod(r,t.period-1)} · ${t.label}`;
    if(gap<=-.05)warnings.push(`${label}后净收益下降 ${money(-gap*100)} 个百分点。`);
    const name=esc(batchPeriod(r,t.period-1))+`<small>${esc(t.label)}${t.start?' · 实际起点 '+esc(t.start):''}</small>`;
    if(!m)return [name,pct(original?.net_return),esc(t.error||labels[t.status])];
    return [name,pct(original?.net_return),colored(m.net_return),gap==null?'—':money(gap*100),
      pct(original?.max_drawdown),pct(m.max_drawdown),money(m.fees),money(m.slippage_cost),m.capacity_limited??'—',
      esc(t.diagnostics?.top_profit??'—')+' · '+shareText(t.diagnostics?.profit_share)];
  });
  const concentration=r.options.periods.slice(0,n).map((_,i)=>{
    const a=base?.parts[i], c=a?.diagnostics;
    if(c?.profit_share>=.5)warnings.push(`${batchPeriod(r,i)}，单只股票贡献了全部盈利股利润的 ${shareText(c.profit_share)}。`);
    return [esc(batchPeriod(r,i)),pct(a?.metrics?.net_return),pct(a?.metrics?.max_drawdown),
      esc(c?.top_profit??'—'),shareText(c?.profit_share)];
  });
  const checks=s.dsr.map((d,i)=>[esc(batchPeriod(r,i)),d?d.n+' 组':'—',shareText(d?.value),
    !d?'数据不足':d.value<.95?'证据不足':'达到 95% 门槛']);
  const stats=b.groups===1?[['原方案平均净收益',pct(s.baseline)],stress.length?['压力测试',stress.length+' 次']:['排名区间',n+' 段']]:
    [['原方案平均净收益',pct(s.baseline)],['盈利组合占比',shareText(s.profit)],['候选平均净收益',pct(s.average)],['最差组合平均净收益',pct(s.worst)]];
  const better=base?.stats?returns.filter(v=>v>base.stats.mean).length:null;
  return `<div class="row"><h2>综合评价</h2><b>${studyGrade(r)}</b></div>
    ${b.groups>1&&returns.length?`<p class="studySummary">${returns.length} 组候选完成回测，其中 ${returns.filter(v=>v>0).length} 组平均净收益为正${better==null?'':`，${better} 组超过原方案的平均净收益`}。</p>`:''}
    <div class="batchStats studyStats">${stats.map(([k,v])=>`<div><small>${k}</small><b>${v}</b></div>`).join('')}</div>
    <p>${n>1?`每段独立从空仓开始，取 ${n} 段净收益的平均值。`:'只有一个排名区间，平均净收益即该段净收益。'}${b.holdout?'样本外验证段单独查看。':''}${b.control?'原方案仅作对照，单独统计。':''}</p>
    <div id="periodResults"></div>
    ${warnings.length?`<div class="hint">${warnings.map(t=>`<div>${esc(t)}</div>`).join('')}</div>`:''}
    ${b.groups>1?`<h3 class="title">候选组合的平均净收益分布</h3>${dist.map(([label,fn])=>{
      const count=returns.filter(fn).length;
      return `<div class="distRow"><small>${label}</small><progress max="${returns.length||1}" value="${count}"></progress><b>${count} 组</b></div>`;
    }).join('')}`:''}
    ${spread?`<h2 class="title">改变参数后，收益如何变化？</h2><p>${useOriginal?'每次只改变一项参数，其余保持原值，比较各段平均净收益。':'每个数值旁显示采用该参数的所有候选组合的平均净收益。'}</p>${spread}`:''}
    ${stress.length?`<h2 class="title">压力测试</h2><p>与本次重跑的原方案比较。收益差用百分点表示，金额单位为元。</p>
      <div class="studyStress">${table(['区间与情景','原收益','净收益','收益差','原回撤','最大回撤','手续费','滑点','容量限制次数','最大盈利股 · 占比'],stress)}</div>`:''}
    ${base?`<h2 class="title">原方案的利润是否集中在一只股票上？</h2>
      <p>每段找出盈利最多的股票，看它贡献了所有盈利股利润的多少。占比越高，利润越集中。</p>
      ${table(['回测区间','原方案净收益','最大回撤','盈利最多的股票','占全部盈利股利润'],concentration)}`:''}
    ${groups.length>1?`<h2 class="title">候选组合的过拟合检查</h2>
      <p>尝试的参数越多，越容易碰巧选出好成绩。每段只检查夏普比率最高的候选组合，调整后夏普比率（DSR）低于 95% 时，证据不足以排除这种影响。</p>
      ${table(['回测区间','有效候选','最高夏普组合的 DSR','检查结果'],checks)}`:''}
    <details class="list"><summary>统计口径与局限</summary>
    <p>单股占比按原方案中盈利最多的股票净利润除以所有盈利股净利润之和计算，含费用、推算分红和期末市值。</p>
    <p>调整后夏普比率（DSR）按每段日净收益的夏普、偏度和峰度估算。本批有有效夏普的完整组合按独立试验计数，相关组合可能高估尝试数；未计入其他批次。少于 30 个交易日、有效组合不足 2 组、夏普无差异或旧报告缺少统计量时不估算。</p>
    <p>收益差 5 个百分点、单股占比 50% 和 DSR 95% 为提示阈值。结果只描述本批历史样本，不能保证未来收益。</p></details>
    ${b.holdout?'<div class="list" id="validationBox"></div>':''}`;
}

function bindValidation(r,groups,analysis,title){
  const box=$('validationBox');
  if(!box)return;
  const eligible=groups.filter(g=>g.stats&&g.parts.at(-1)?.status==='success');
  const validationPeriod=batchPeriod(r,r.options.periods.length-1);
  function draw(){
    const frozen=analysis.selection;
    const selected=eligible.find(g=>g.key===frozen?.variant);
    const row=analysis.validation?.metrics;
    box.innerHTML=`<h2>样本外验证</h2><p>${esc(validationPeriod)} · 不参与参数排名</p>
      ${!eligible.length||r.status==='running'?'<p>暂无可验证的完整组合。</p>':frozen?
        `<h3>${selected?title(selected):esc(frozen.variant)}</h3><p>选定依据　${esc(frozen.reason)} · 已查看 ${frozen.views} 次</p>`:
        `<p>请先按排名区间的表现选定一组。查看后本报告不能更换组合。</p>
        <label>验证组合<select id="validationPick"><option value="">请选择</option>${eligible.map(g=>`<option value="${g.key}">${title(g)} · 样本内 ${pct(g.stats.mean)}</option>`).join('')}</select></label>
        <label>选定依据<input maxlength="200" id="selectionReason" placeholder="记录选择理由，查看后锁定"></label>`}
      ${row?`<div class="batchStats studyStats"><div><small>样本内平均</small>${colored(selected?.stats?.mean ?? null)}</div>
        <div><small>样本外净收益</small>${colored(row.net_return)}</div><div><small>样本外回撤</small>${pct(row.max_drawdown)}</div>
        <div><small>样本外夏普</small>${num(row.sharpe_ratio)}</div></div>`:
        eligible.length&&r.status!=='running'?`<button id="revealValidation" class="primary">${frozen?'再次查看验证结果':'锁定参数并查看验证结果'}</button>`:''}
      <p class="error" role="alert" id="validationError"></p>`;
    if($('revealValidation'))$('revealValidation').onclick=async e=>{
      const btn=e.target;
      btn.disabled=true;
      try{
        const key=frozen?.variant||$('validationPick').value,reason=frozen?.reason||$('selectionReason').value.trim();
        if(!key||!reason)throw Error('请先选择组合并填写依据');
        const result=await api('runs/'+r.id+'/validation',{key,reason});
        Object.assign(analysis,result);
        if(box.isConnected)draw();
      }catch(error){if(box.isConnected){$('validationError').textContent=error.message;btn.disabled=false;}}
    };
  }
  draw();
}


async function trialPage(current,run){
  page.innerHTML=`<a href="#history" class="back">← 回测管理</a>
    <section class="hero"><h1>实验记录</h1><p>记录升级后的网页和命令行回测，清理回测明细后仍保留摘要。</p></section>
    <section><form class="row" id="trialSearch"><div class="tools">
      <select id="trialStudy" aria-label="按研究假设筛选" hidden></select><input class="search" type="search" id="trialText" placeholder="研究假设、策略代码或回测编号" aria-label="搜索实验">
      <button>搜索</button>${run?'<a href="#trials">查看全部实验</a>':''}</div><small id="trialCount"></small></form>
      <p>按策略配置、公式和成本去重。相同配置在同一快照、代码、资金、基准及区间再次执行计为重复。</p>
      <div id="trialList"></div><div class="row batchPager"><button id="trialPrev">上一页</button><small id="trialNumber"></small><button id="trialNext">下一页</button></div></section>`;
  let number=1,query='',request=0;
  const roles={ranking:'参数测试',control:'原方案对照',validation:'样本外',stress:'压力测试',period:'时间区间分析',backtest:'回测'};
  async function loadTrials(next){
    const req=++request,params=new URLSearchParams({page:next,q:query});
    if(run)params.set('run',run);
    const select=$('trialStudy'),study=select.value;
    if(study)params.set('study',study);
    let data;
    try{data=await api('trials?'+params);}
    catch(err){if(current===version&&req===request)notice(err.message);return;}
    if(current!==version||req!==request)return;
    notice();
    number=next;
    select.hidden=data.groups.length<2&&!study;
    select.innerHTML=option('',data.groups.length===100?'全部假设（下列为最近 100 项）':'全部研究假设',study)+
      data.groups.map(g=>option(g.study,g.study+' · '+g.variants+' 种配置 · '+g.total+' 次'+
        (g.failed?' · 失败 '+g.failed+' 次':'')+(g.interrupted?' · 中断 '+g.interrupted+' 次':''),study)).join('');
    $('trialCount').textContent=`${num(data.studies)} 项假设 · ${num(data.distinct)} 种配置 · ${num(data.total)} 次实验 · 重复 ${num(data.repeats)} 次`;
    $('trialNumber').textContent=`第 ${number} / ${Math.max(1,Math.ceil(data.total/25))} 页`;
    $('trialPrev').disabled=number===1;
    $('trialNext').disabled=number*25>=data.total;
    $('trialList').innerHTML=data.items.map(t=>{
      const m=t.result,c=t.context,locked=t.role==='validation'&&t.chosen!==t.variant;
      const desc=t.parameters.strategies.map(s=>{
        const f=c.formulas[s.name];
        return `<p><b>${esc(f.title)} · ${shareText(s.weight)} · ${s.count} 只</b>　${esc(Object.entries(s.params).map(([k,v])=>(opts.models[s.name]?.parameters[k]?.title||k)+' '+v).join(' · '))}</p>
          <p>${esc(f.formula||'未提供公式')}</p>`;
      }).join('');
      return `<details class="list trialRow"><summary>${esc(t.study)} · ${esc(c.scenario||roles[t.role])}　
        ${m?colored(m.net_return):locked&&t.status==='success'?'未选定':esc(labels[t.status]||'中断')}
        <small>${esc(t.start)} 至 ${esc(t.end)} · ${esc(c.name||t.family)} · ${esc(t.variant)}${t.chosen?(t.variant===t.chosen?' · 入选':' · 未入选'):''}</small></summary>
        <p>${esc(t.run)} · ${esc(t.variant)} · 第 ${t.period} 段 · ${esc(labels[t.status]||'中断')}</p>
        <p>${esc(opts.universes[t.parameters.portfolio.universe])} · ¥${money(c.cash)} · 每 ${t.parameters.portfolio.interval} 日调仓 · ${shareText(t.parameters.portfolio.exposure)} 仓位</p>
        ${desc}<p>${Object.entries(c.trading).map(([k,v])=>esc(costNames[k])+' '+esc(v)).join(' · ')}</p>
        ${m?`<p>期末 ¥${money(m.final_account)} · 最大回撤 ${pct(m.max_drawdown)} · 夏普 ${num(m.sharpe_ratio)} · 手续费 ¥${money(m.fees)} · 滑点 ¥${money(m.slippage_cost)}</p>`:''}
        ${t.chosen?`<p>锁定 ${esc(t.chosen)} · ${esc(t.reason)} · 验证结果已在报告中查看 ${t.views} 次 · 最近 ${esc(t.last_view)} UTC</p>`:''}
        ${t.error?`<p class="error">${esc(t.error)}</p>`:''}
        <p>行情 ${esc(c.snapshot)} · ${esc(benchmarkName(c.benchmark))} · ${esc(c.ruleset)} · v${esc(c.quant_seed)} · 源码 ${esc(c.source_sha256?.slice(0,12))}</p>
        <details><summary>完整配置</summary><pre>${esc(JSON.stringify({parameters:t.parameters,context:c},null,2))}</pre></details></details>`;
    }).join('')||'<p class="empty">没有匹配的实验</p>';
  }
  $('trialStudy').onchange=()=>loadTrials(1);
  $('trialSearch').onsubmit=e=>{e.preventDefault();query=$('trialText').value.trim();$('trialStudy').value='';loadTrials(1);};
  $('trialPrev').onclick=()=>loadTrials(number-1);
  $('trialNext').onclick=()=>loadTrials(number+1);
  await loadTrials(1);
}
