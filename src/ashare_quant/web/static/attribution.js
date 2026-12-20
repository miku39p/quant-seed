'use strict';

function signalName(s,i){
  return (i+1)+' · '+(opts.models[s.name]?.title||s.name);
}

// Run each signal at full account scale, using the same stock pool, risk controls, and costs.
function independentCases(c){
  const {portfolio,strategies,signal_risk,account_risk}=c.config;
  const risk={...(signal_risk?{signal_risk}:{}),...(account_risk?{account_risk}:{})};
  return [{key:'combined',config:c.config},...strategies.map((s,i)=>({
    key:'solo_'+(i+1),config:{portfolio,strategies:[{...s,weight:1}],...risk}
  }))];
}

function independentGroups(c){
  const [combined,...solos]=independentCases(c), size=opts.max_cases-1;
  const groups=[];
  for(let offset=0;offset<solos.length;offset+=size){
    const items=solos.slice(offset,offset+size);
    const range=items.length===1?offset+1:`${offset+1}～${offset+items.length}`;
    groups.push({cases:[combined,...items],label:solos.length>size?`组合与第 ${range} 个策略`:''});
  }
  return groups;
}

function independentForm(c,number){
  const group=independentGroups(c)[number-1];
  if(!group)return location.replace('#case/'+c.id);
  const o=c.run.options, dates=c.period?c.metrics:o;
  const options={...o,periods:null,start:dates.start,end:dates.end};
  buildForm({retryName:(group.label||'组合与单策略对比')+' · '+c.key,options,cases:group.cases});
  $('form')?.insertAdjacentHTML('afterbegin',
    '<p class="hint">combined 为原组合。solo_1、solo_2 等按原策略顺序各自使用全部初始资金。确认参数后点击「开始回测」。</p>');
}

function independentResults(c,expected){
  const same=(a,b)=>Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>a[k]===b[k]);
  const sameRisk=(a,b)=>canonicalRiskJson(a?.config??null)===canonicalRiskJson(b?.config??null);
  const match=(a,b)=>same(a.portfolio,b.portfolio)&&sameRisk(a.signal_risk,b.signal_risk)&&sameRisk(a.account_risk,b.account_risk)&&
    a.strategies.length===b.strategies.length&&
    a.strategies.every((s,i)=>{
      const t=b.strategies[i];
      return s.name===t.name&&s.weight===t.weight&&s.count===t.count&&same(s.params,t.params);
    });
  const range=c.period?c.metrics:c.run.options;
  const candidates=[c.run,...runs.filter(r=>r!==c.run)];
  for(const r of candidates){
    if(r.batch||r.options.periods||r.status!=='success'||r.cases.length!==expected.length)continue;
    if(['actual_start','actual_end'].some(k=>r.options[k]!==range[k]))continue;
    if(['cash','snapshot','ruleset',...Object.keys(costNames)].some(k=>r.options[k]!==c.run.options[k]))continue;
    const list=accounts(r);
    if(expected.every(({key,config},i)=>list[i]?.key===key&&match(config,list[i].config)))return list;
  }
  return [];
}

function comparisonPanel(c){
  const groups=independentGroups(c);
  function groupPanel({cases,label},index){
    const list=independentResults(c,cases);
    const title=key=>{
      if(key==='combined')return '组合';
      const i=Number(key.slice(5))-1;
      return signalName(c.config.strategies[i],i);
    };
    return `${label?`<h3 class="title">${label}</h3>`:''}
      ${list.length?`<p>同参数对比回测 · ${created(list[0].run.id)} 创建 · ${accountRange(list[0])}</p>
        <div class="soloRow"><small>账户</small><small>累计净收益</small><small>最大回撤</small></div>
        ${list.map(a=>`<div class="soloRow">${link(a,esc(title(a.key)))}${colored(a.metrics.net_return)}<span>${pct(a.metrics.max_drawdown)}</span></div>`).join('')}
        <a href="${reportURL(list[0].run)}">查看净值与回撤对比 ↗</a>`:'<p>暂无对应的独立回测。</p>'}
      <div class="tools"><a class="btn" href="#split/${c.id}/${index+1}">${list.length?'重新配置对比':'生成独立对比方案'} →</a></div>`;
  }
  return `<div class="list"><h3>组合与单策略对比</h3>
    <p>各账户使用相同的初始资金、仓位和交易成本，单策略权重设为 100%。独立收益和组合内的收益贡献口径不同。</p>
    ${groups.length>1?'<p>每组都保留完整原组合，请分组提交回测。</p>':''}
    ${groups.map(groupPanel).join('')}</div>`;
}

function showAttribution(c,data,box){
  const specs=c.config.strategies;
  const ratio=(a,b)=>b?money(a/b*100)+'%':'—';
  const name=i=>signalName(specs[i],i);
  const overlap=ratio(data.shared_days,data.held_days);
  const stockPanel=s=>{
    const spec=specs[s.index];
    const params=Object.entries(spec.params).map(([k,v])=>(opts.models[spec.name]?.parameters[k]?.title||k)+' '+v);
    const stocks=s.stocks;
    return `<details class="signalPnl"><summary>
      <span>${esc(name(s.index))}<small>配置权重 ${num(spec.weight*100)}%</small></span>
      <span>${pnlAmount(s.total)}<small>贡献 ${pct(s.contribution)}</small></span></summary>
      <p>选 ${num(spec.count)} 只 · ${esc(params.join(' · '))}</p>
      ${pnlMetrics([['分摊手续费',money(s.fees)],['分红及折现',money(s.income)]])}
      <div class="list row"><h3>入选股票 · ${num(stocks.length)} 只</h3>
        <input type="search" aria-label="搜索${esc(name(s.index))}入选股票" placeholder="搜索股票代码"></div>
      <p>按该策略分摊的净盈亏排序。未分到实际持仓的股票也保留选股记录。</p>
      <div class="signalRows"></div><button class="moreSignal">显示更多股票</button></details>`;
  };
  box.innerHTML=`<div class="row"><h2>策略贡献</h2><small>全区间 · 人民币元</small></div>
    <div class="pnlSummary"><small>组合净盈亏</small><div class="stockTotal">${pnlAmount(data.total)}</div>
    ${pnlMetrics([['累计净收益',pct(c.metrics.net_return)],['持仓重合度',overlap]])}</div>
    <p>点击策略查看选股与盈亏。收益贡献等于该策略的净盈亏除以组合初始资金。</p>
    ${data.strategies.map(stockPanel).join('')}
    <div class="list"><h3>累计盈亏走势</h3>
      <div id="attr-fallback">正在绘制…</div><div id="attr-live" hidden>
      <div id="attr-legend"></div><svg id="attr-graph" role="img" aria-label="累计盈亏曲线"></svg>
      <input id="attr-timeline" type="range" min="-1" step="1" aria-label="查看策略累计盈亏日期">
      <div class="row"><b id="attr-stamp"></b><small>拖动查看 · 虚线为组合</small></div></div></div>
    <div class="list"><h3>重合度</h3>
      ${pnlMetrics([['实际持仓重合',overlap],['调仓选股重合',ratio(data.shared_picks,data.selections)]])}
      <p>每天持有一只股票计一次。共 ${num(data.held_days)} 次，其中 ${num(data.shared_days)} 次由多个策略共同持有。</p>
      <p>每次调仓入选同一只股票只计一次。共 ${num(data.selections)} 次，其中 ${num(data.shared_picks)} 次由多个策略共同选中。</p></div>
    <details class="pnlHelp"><summary>重合持仓怎么分摊？</summary>
      <p>每次买入按各策略对该股的目标权重分摊实际成交和手续费。目标权重与策略权重成正比，与该策略选股数成反比。加仓时把新买的份额与原持仓合并。</p>
      <p>卖出、卖出费用、分红送转及零碎股折现按原持仓比例分摊。没有成交时，即使选股变化也不转移持仓。每天按收盘持仓市值和累计净现金流计算盈亏，分摊到分。分红送转沿用归档推算值。</p></details>
    ${comparisonPanel(c)}`;
  box.querySelectorAll('.signalPnl').forEach((panel,i)=>{
    const input=panel.querySelector('input'),more=panel.querySelector('button');
    let limit=20;
    function render(){
      const filter=input.value.trim().toUpperCase();
      const items=data.strategies[i].stocks.filter(s=>s.code.includes(filter));
      panel.querySelector('.signalRows').innerHTML=items.slice(0,limit).map(s=>`
        <details><summary><span>${esc(s.code)}<small>入选 ${s.picks} 次 · ${s.held?'持有 '+s.held+' 天':'未持有'}</small></span>
        ${pnlAmount(s.total)}</summary>
        ${pnlMetrics([['共同选中',s.shared_picks+' 次'],['共同持有',s.shared_days+' 天'],['手续费',money(s.fees)],['分红及折现',money(s.income)]])}</details>`).join('')||'<p>未找到该股票。</p>';
      more.hidden=items.length<=limit;
    }
    panel.ontoggle=()=>{if(panel.open)render();};
    input.oninput=()=>{limit=20;render();};
    more.onclick=()=>{limit+=20;render();};
  });
  const lines=data.strategies.map(s=>({name:name(s.index),nav:s.curve}));
  const total=data.dates.map((_,i)=>lines.reduce((sum,l)=>sum+Math.round(l.nav[i]*100),0)/100);
  lines.push({name:'组合',benchmark:true,nav:total});
  return mountChart({amount:true,dates:data.dates,lines},'attr-');
}
