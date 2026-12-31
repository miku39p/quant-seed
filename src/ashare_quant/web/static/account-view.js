'use strict';

function money(value, digits=2){
  if(value==null || value==='' || !Number.isFinite(+value))return '—';
  return Number(value).toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits});
}
function shares(value){
  if(value==null || value==='')return '—';
  return +value>0 && +value<0.01 ? '&lt;0.01' : num(value);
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
    const s=await requestJSON('runs/'+c.id+'/stocks/'+encodeURIComponent(code),'GET',undefined,{key:'stock'});
    if(!dialog.open||!body.isConnected||$('stockCode').textContent!==code)return;
    renderStockDetail(s, body);
  }catch(error){
    if(error.name!=='AbortError'&&dialog.open&&$('stockCode').textContent===code)body.textContent=error.message;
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
      const data=await api('runs/'+c.id+'/'+(view==='analysis'?'stocks':'attribution'));
      if(!box.isConnected)return;
      if(view==='analysis')showAnalysis(c,data,box);
      else{
        contributionChart=showAttribution(c,data,box);
        const previous=dispose;
        dispose=()=>{previous?.();contributionChart();};
      }
    }catch(error){loaded.delete(view);box.textContent=error.message;}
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
      cancelPageRead(name);
      records.innerHTML=`<div class="empty">${index<0?'尚未开始交易':positions?'当日收盘空仓':'当日没有委托'}</div>`;
      return;
    }
    try{
      const response=await requestJSON(`runs/${c.id}/${name}?date=${encodeURIComponent(date)}&page=${n}`,
        'GET',undefined,{key:name});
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
    api(`runs/${c.id}/risk_events`).then(ev=>{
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
    }).catch(()=>{ if(current===version && $('caseRiskEvents')) $('caseRiskEvents').innerHTML=''; });
  }
  $('date').onclick=()=>showCalendar(dates,account,Math.max(0,index),selectDay);
  $('prevDay').onclick=()=>selectDay(index-1);
  $('nextDay').onclick=()=>selectDay(index+1);
  $('timeline').onchange=()=>selectDay(+$('timeline').value);
  $('graph').onpointerup=()=>selectDay(+$('timeline').value);
  selectDay(latest);
}
