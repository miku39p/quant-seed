'use strict';

function signalName(s,i){
  return (i+1)+' · '+(opts.models[s.name]?.title||s.name);
}

// Run each signal at full account scale, using the same stock pool, risk controls, and costs.
function independentCases(c){
  const {portfolio:{allocation,...portfolio},strategies,signal_risk,account_risk}=c.config;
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
  const match=(a,b)=>canonicalRiskJson(a.portfolio)===canonicalRiskJson(b.portfolio)&&sameRisk(a.signal_risk,b.signal_risk)&&sameRisk(a.account_risk,b.account_risk)&&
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

const allocationMethods={fixed:'固定权重',inverse_volatility:'波动率倒数',minimum_variance:'最小方差'};

function allocationLabel(a){
  return a?`${allocationMethods[a.method]} · 回看 ${a.window} 日 · 动态占比 ${a.strength}%`:'固定权重';
}

function allocationNote(signal){
  const event=signal.allocation_detail;
  return `<p>${esc(allocationLabel(signal.allocation))} · 有效样本 ${num(event.observations)} 日
    ${event.fallback?' · '+esc(event.fallback)+'，沿用基础权重':''}</p>`;
}

function allocationForm(c){
  const {allocation,...portfolio}=c.config.portfolio;
  const cases=Object.keys(allocationMethods).map(key=>{
    const p={...portfolio};
    if(key!=='fixed')p.allocation={method:key,window:allocation?.window??60,strength:allocation?.strength??80};
    return {key,config:{...c.config,portfolio:p}};
  });
  const o=c.run.options, dates=c.period?c.metrics:o;
  buildForm({retryName:'资金分配对比 · '+c.key,cases,options:{...o,periods:null,start:dates.start,end:dates.end}});
}

function allocationMatrix(values,specs){
  const labels=specs.map((s,i)=>esc(signalName(s,i)));
  return `<div class="scroll"><table class="corrTable"><thead><tr><th>策略</th>
    ${labels.map(label=>`<th>${label}</th>`).join('')}</tr></thead><tbody>
    ${values.map((row,i)=>`<tr><th>${labels[i]}</th>${row.map((v,j)=>
      `<td style="${i===j?'':corrColor(v)}">${v==null?'—':v.toFixed(2)}</td>`).join('')}</tr>`).join('')}
    </tbody></table></div>`;
}

function allocationDetail(e,specs){
  const percent=x=>x==null?'—':(x*100).toFixed(2)+'%';
  const rows=specs.map((s,i)=>[esc(signalName(s,i)),percent(s.weight),percent(e.weights[i]),percent(e.volatility?.[i])]);
  return `<p>信号日 ${esc(e.signal_date)} · 目标仓位 ${percent(e.exposure)} · 共同有效 ${num(e.observations)} 日
      ${e.start?'（'+esc(e.start)+' 至 '+esc(e.end)+'）':''}</p>
    ${e.fallback?`<div class="corrWarning">${esc(e.fallback)}，沿用基础权重。</div>`:''}
    ${table(['策略','基础权重','本期权重','估算年化波动率'],rows)}
    ${e.correlation?`<h3 class="title">历史选股收益相关性</h3>${allocationMatrix(e.correlation,specs)}`:''}`;
}

function allocationPanel(events,specs){
  const fallback=events.filter(e=>e.fallback).length;
  return `<div class="row"><label>调仓日<select name="allocationDay">
    ${events.map((e,i)=>option(String(i),e.trade_date+(e.fallback?' · 沿用基础权重':''),String(events.length-1))).reverse().join('')}
    </select></label><small>共 ${events.length} 次调仓 · 回退 ${fallback} 次</small></div>
    <div class="allocationDetail" aria-live="polite">${allocationDetail(events.at(-1),specs)}</div>
    <p>按历史各期入选股票的复权开盘到开盘等权日收益估算，未计费用、滑点和成交限制。本期权重用于合并选股，实际仓位还受风控和成交影响。</p>`;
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
      <span>${esc(name(s.index))}<small>基础权重 ${num(spec.weight*100)}%</small></span>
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
    <div class="list"><div class="row"><h3>策略资金分配</h3>
      <a class="btn" href="#split/${c.id}/allocation">对比三种分配方式 →</a></div>
      <p>${esc(allocationLabel(c.config.portfolio.allocation))}</p>
      ${data.allocations.length?allocationPanel(data.allocations,specs):''}
    </div>
    <p>点击策略查看选股与盈亏。收益贡献等于该策略的净盈亏除以组合初始资金。</p>
    ${data.strategies.map(stockPanel).join('')}
    <div class="list"><h3>累计盈亏走势</h3>
      <div id="attr-fallback">正在绘制…</div><div id="attr-live" hidden>
      <div id="attr-legend"></div><svg id="attr-graph" role="img" aria-label="累计盈亏曲线"></svg>
      <input id="attr-timeline" type="range" min="-1" step="1" aria-label="查看策略累计盈亏日期">
      <div class="row"><b id="attr-stamp"></b><small>拖动查看 · 虚线为组合</small></div></div></div>
    <div class="list"><h3>策略每日净盈亏相关性</h3>
      <p>按实际成交分摊后的每日净盈亏计算 Pearson 相关系数，含费用和分红。共 ${num(data.dates.length)} 个交易日，盈亏无变化时显示「—」。</p>
      ${allocationMatrix(data.pnl_correlation,specs)}</div>
    <div class="list"><h3>重合度</h3>
      ${pnlMetrics([['实际持仓重合',overlap],['调仓选股重合',ratio(data.shared_picks,data.selections)]])}
      <p>每天持有一只股票计一次。共 ${num(data.held_days)} 次，其中 ${num(data.shared_days)} 次由多个策略共同持有。</p>
      <p>每次调仓入选同一只股票只计一次。共 ${num(data.selections)} 次，其中 ${num(data.shared_picks)} 次由多个策略共同选中。</p></div>
    <details class="pnlHelp"><summary>重合持仓怎么分摊？</summary>
      <p>每次买入按各策略对该股的目标权重分摊实际成交和手续费。目标权重与策略权重成正比，与该策略选股数成反比。加仓时把新买的份额与原持仓合并。</p>
      <p>卖出、卖出费用、分红送转及零碎股折现按原持仓比例分摊。没有成交时，即使选股变化也不转移持仓。每天按收盘持仓市值和累计净现金流计算盈亏，分摊到分。分红送转沿用归档推算值。</p></details>
    ${comparisonPanel(c)}`;
  const picker=box.querySelector('[name=allocationDay]');
  if(picker)picker.onchange=()=>{
    box.querySelector('.allocationDetail').innerHTML=allocationDetail(data.allocations[+picker.value],specs);
  };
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
