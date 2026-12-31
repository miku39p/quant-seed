'use strict';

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
        const difference=result.excess_return==null?null:result.excess_return*100;
        return `<div class="windowResult">
          <div class="row"><a href="#case/${esc(id)}">${esc(c.key)} ›</a>
            <label class="check"><input type="checkbox" data-pick="${esc(id)}" ${selected.has(id)?'checked':''}>对比</label></div>
          <a class="windowStats" href="#case/${esc(id)}">
            <div><small>累计净收益</small>${colored(result.net_return)}</div>
            <div><small>${esc(benchmarkName(code))}</small>${colored(result.benchmark_return)}</div>
            <div><small>超额（百分点）</small><strong class="${difference>0?'up':'down'}">${difference>0?'+':''}${difference==null?"—":money(difference)}</strong></div>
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
    $('benchmarkSource').hidden=true;
    $('benchmarkError').hidden=true;
    $('relative').replaceChildren();
    load(next);
  }
  bindPeriodPicker(change);
  return load(initial);
}
async function plot(list,daily=false,updateTable=null){
  const current=version;
  const targets=list.map(c=>({run:c.run,period:c.period||1}));
  const [data,initial]=await Promise.all([
    Promise.all(list.map(c=>api('runs/'+c.id+'/series'+(daily?'?daily=1':'')))),
    loadBenchmarks(targets)
  ]);
  if(current!==version)return;
  const {dates}=data[0];
  let removeChart;
  const previous=dispose;
  dispose=()=>{previous?.();removeChart?.();};
  await bindBenchmarks(targets.map((t,i)=>({...t,dates:data[i].dates})),(views,codes)=>{
    const metrics=list.map((c,i)=>relativeMetrics(c.metrics,views[i],c.period||1));
    const curves=views.map(view=>view?.nav);
    const bench=curves[0], mixed=new Set(codes).size>1;
    const cursor=removeChart?$('timeline').value:null;
    removeChart?.();
    removeChart=null;
    $('legend').replaceChildren();
    if(updateTable)updateTable(metrics,codes);
    else{
      const c=list[0], m=metrics[0], pp=m.excess_return*100;
      $('relative').innerHTML=!bench?'':`<div><small>区间基准收益</small>${colored(m.benchmark_return)}</div>
        <div><small>超额收益（百分点）</small><strong class="${pp>0?'up':'down'}">${pp>0?'+':''}${money(pp)}</strong></div>`;
      for(const a of page.querySelectorAll('.hero .more'))a.href=reportURL(c.run,c.id.split('/')[1],a.hasAttribute('download'));
      const cardNode=page.querySelector('.experiment[data-run="'+c.run.id+'"]');
      if(cardNode)cardNode.outerHTML=card(c.run);
    }
    if(mixed||data.some((d,i)=>!sameDates(dates,d.dates)||curves[i]?.some((v,j)=>Math.abs(v-bench[j])>1e-8))){
      $('fallback').hidden=false;
      $('fallback').textContent=(mixed?'所选基准不同，请在上方统一基准':'交易日或基准净值不同')+'，暂停叠图。下表按各自的基准和区间显示指标。';
      $('tabs').hidden=true;
      $('live').hidden=true;
      return;
    }
    const lines=data.map((d,i)=>({nav:d.nav,name:(list.length>1?(i+1)+' · ':'')+accountName(list[i])}));
    if(bench)lines.push({name:benchmarkName(codes[0]),benchmark:true,nav:bench});
    for(const l of lines){
      let high=1;
      l.dd=l.nav.map(v=>v/(high=Math.max(high,v))-1);
    }
    removeChart=mountChart({dates,lines});
    if(cursor!==null){
      $('timeline').value=cursor;
      $('timeline').dispatchEvent(new Event('input'));
    }
  },initial);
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
