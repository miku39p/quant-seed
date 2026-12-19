'use strict';

async function paperPage(current, mode, id){
  const live = () => current === version;
  const home = '<a href="#paper">← 模拟盘</a>';
  const archive = '<a href="#paper/archives">信号档案</a>';
  const amount = value => '¥' + money(value);
  const dayLink = n => n ? `<a href="#paper/signal/${n}">信号 #${n}</a>` : '—';
  const table = (titles, rows, empty) => rows.length ? `<div class="scroll"><table>
    <thead><tr>${titles.map(t=>`<th>${t}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${v}</td>`).join('')}</tr>`).join('')}</tbody>
    </table></div>` : `<p class="empty">${empty}</p>`;
  const metric = (title, value, extra='') => `<div><small>${title}</small><strong>${value}</strong><small>${extra}</small></div>`;
  if(mode==='signal'){
    const s=await api('paper/signals/'+Number(id));
    if(!live())return;
    page.innerHTML=`<div class="row">${home}${archive}</div><h1 class="title">信号档案 #${s.id}</h1>
      <p>保存于 ${esc(new Date(s.created).toLocaleString('zh-CN'))} · 调仓间隔 ${s.result.interval} 个交易日 ·
      ${s.account_id?`<a href="#paper/${s.account_id}">查看模拟账户</a>`:`<a href="#paper/run/${s.plan_id}">复用策略</a>`}</p>
      <section><div class="row"><h2>入选股票后续表现</h2><button id="paperReturns">计算后续收益</button></div>
        <p>从次日开盘持有至第 N 个交易日后的开盘，使用当前快照复权价。仅统计报价齐全的入选股票，等权平均，不含费用和成交限制。</p>
        <div id="paperLabels"></div></section><div id="sigResult"></div>`;
    renderSignalResult(s.result);
    $('paperReturns').onclick=async e=>{
      const btn=e.target;
      btn.disabled=true;
      try{
        const data=await api('paper/signals/'+s.id+'/returns');
        if(!live())return;
        const values=data.periods;
        $('paperLabels').innerHTML=`<p>行情截至 ${esc(data.latest)} · 观察期尚未结束或报价缺失时显示横线</p>`+
          table(['证券',...values.map(p=>p.days+' 日')],[
            ['有效样本',...values.map(p=>p.valid+' / '+data.instruments.length)],
            ['等权收益',...values.map(p=>pct(p.mean))],
            ...data.instruments.map((code,i)=>[esc(code),...values.map(p=>pct(p.returns[i]))])
          ],'');
      }catch(err){if(live())notice(err.message);}
      finally{btn.disabled=false;}
    };
    return;
  }
  if(mode==='archives'){
    const list=await api('paper/archives?page='+Number(id||1));
    if(!live())return;
    page.innerHTML=`<div class="row">${home}<a href="#signals">每日选股</a></div>
      <section><h1>信号档案</h1><p>共 ${list.total} 份记录，按保存时间倒序显示。打开可查看当时的估算和调仓清单。</p>
      ${table(['信号日','策略','来源','行情快照','明细'],list.items.map(s=>[
        esc(s.day),esc(s.plan),s.account_id?`<a href="#paper/${s.account_id}">${esc(s.account)}</a>`:'手动试算',
        esc(s.snapshot),dayLink(s.id)]),'暂无记录。到每日选股填写策略名称并生成信号，即可保存。')}
      <div class="row list">${list.page>1?`<a href="#paper/archives/${list.page-1}">上一页</a>`:'<span></span>'}
      ${list.page*25<list.total?`<a href="#paper/archives/${list.page+1}">下一页</a>`:''}</div></section>`;
    return;
  }

  const desk=await api('paper');
  if(!live())return;
  const planById = key => desk.plans.find(p=>p.id===Number(key));
  const summary = plan => {
    const s=plan.spec;
    const models=s.strategies.map(m=>`${esc(m.name)} · ${m.count} 只 · ${money(m.weight*100)}%`).join(' ＋ ');
    return `${esc(opts.universes[s.universe]||s.universe)} · 仓位 ${money(s.exposure*100)}% · 每 ${s.interval} 个交易日调仓<br>${models}`;
  };
  const send = (action, values) => api('paper',{action,...values,...(action==='auto'?{}:{snapshot:desk.snapshot})});
  async function perform(btn, action){
    btn.disabled=true;
    notice();
    try{await action();}
    catch(err){if(live())notice(err.message);}
    finally{btn.disabled=false;}
  }

  if(!desk.latest)notice('暂无可用行情，可查看已保存的账户和信号档案。');
  if(!mode){
    page.innerHTML=`<div class="row"><div><h1>模拟盘</h1><p>行情截至 ${esc(desk.latest||"—")} · 仅做本地模拟，无真实资金交易</p></div>
      <div class="tools">${archive}<a class="btn primary" href="#signals">＋ 保存新策略</a></div></div>
      <section><div class="row"><h2>模拟账户</h2><span class="pill">${desk.accounts.length} 个账户</span></div>
      ${table(['账户','已结算至','资产（元）','累计收益','待执行','下一信号日','进度'],
        desk.accounts.map(a=>[`<a href="#paper/${a.id}">${esc(a.name)}</a>`,esc(a.day),money(a.equity),colored(a.net_return),
          esc(a.pending|| (a.signal_id?'等待交易日':'—')),esc(a.next_signal||`还需 ${a.until_signal} 个交易日`),
          a.error?'<span class="error">需处理</span>':a.remaining?`待推进 ${a.remaining} 日`:'已同步']),
        '还没有账户。选择下方策略，设置初始资金和首个信号日即可开始。')}</section>
      <div class="row title"><h2>已保存策略</h2><small>策略参数和交易费用随方案保存</small></div>
      <div class="deck">${desk.plans.map(p=>`<section><h3>${esc(p.name)}</h3><p>${summary(p)}</p>
        <details class="list"><summary>参数与交易规则</summary><pre class="paper-config">${esc(JSON.stringify({
          strategies:p.spec.strategies,trading:p.spec.trading},null,2))}</pre></details>
        <div class="row list"><a href="#paper/run/${p.id}">按策略选股</a>
          <a class="btn" href="#paper/open/${p.id}">创建模拟账户</a></div></section>`).join('')}</div>
      ${desk.plans.length?'':'<section><h3>从每日选股开始</h3><p>设置策略、股票池和调仓间隔，填写策略名并生成信号，保存后就可以反复使用。</p></section>'}`;
    return;
  }

  if(mode==='open'||mode==='run'){
    const plan=planById(id), opening=mode==='open';
    if(!desk.latest){page.innerHTML=home;return;}
    if(!plan)throw Error('找不到策略');
    page.innerHTML=`<div class="row">${home}${archive}</div><section><h1>${opening?'新建模拟账户':'按策略选股'}</h1>
      <h3 class="title">${esc(plan.name)}</h3><p>${summary(plan)}</p>
      <form id="paperCreate"><div class="fields">
      ${opening?'<label>账户名称<input name="name" maxlength="64" required></label>':''}
      <label>${opening?'首个信号日':'信号日期'}<input name="day" type="date" min="${esc(desk.first)}" max="${esc(desk.latest)}" value="${esc(desk.latest)}" required></label>
      <label>${opening?'初始':'可用'}现金（元）<input name="cash" type="number" step="0.01" min="${opening?'0.01':'0'}" value="100000" required></label>
      ${opening?`<label>对比基准<select name="benchmark">${Object.entries(desk.benchmarks).map(([k,v])=>
        option(k,v,desk.default_benchmark)).join('')}</select></label>`:''}</div>
      ${opening?`<label class="check"><input name="auto" type="checkbox">工作台运行期间，随本地新行情自动推进</label>
        <p>从空仓开始。首日收盘生成信号，下一交易日开盘模拟成交。选择过去的日期会回放历史，开启自动推进也会补齐缺少的交易日。</p>`:
        '<label class="sig-pos-box">现有持仓（可选）<textarea rows="3" name="positions" placeholder="SH600519 100"></textarea></label>'}
      <button type="submit" class="primary submit">${opening?'创建账户':'生成并归档'}</button></form></section>
      <div id="sigResult"></div>`;
    const form=$('paperCreate');
    form.oninput=()=>$('sigResult').replaceChildren();
    form.onsubmit=e=>{
      e.preventDefault();
      const values=Object.fromEntries(new FormData(form));
      const fields={plan_id:plan.id,cash:Number(values.cash)};
      const options=opening?{name:values.name,start:values.day,benchmark:values.benchmark,auto:!!values.auto}
                           :{day:values.day,positions:values.positions};
      perform(form.querySelector('button'),async()=>{
        const result=await send(mode,{...fields,...options});
        if(!live())return;
        if(opening)location.hash='paper/'+result.id;
        else location.hash='paper/signal/'+result.archive.signal_id;
      });
    };
    return;
  }

  const account=desk.accounts.find(a=>a.id===Number(mode));
  if(!account)throw Error('找不到模拟账户');
  const key=account.id, plan=planById(account.plan_id);
  const base=`paper/accounts/${key}/`;
  const {curve,stats}=await api(base+'history');
  if(!live())return;
  if(curve.at(-1).day!==account.day)return navigate();
  const benchmark=esc(desk.benchmarks[account.benchmark]);
  const due=account.pending?esc(account.pending):account.signal_id?'待交易日历更新':'无待执行信号';
  page.innerHTML=`<div class="row">${home}<div class="tools">${archive}<button id="paperRefresh">刷新</button></div></div>
    <section class="hero paper-hero">
      <div class="row"><h2>${esc(account.name)}</h2><span class="pill">截至 ${esc(account.day)}</span></div>
      <p>${esc(plan.name)} · ${summary(plan)}</p>
      <div class="metrics">
      ${metric('账户总资产',amount(account.equity),'现金 '+amount(account.cash))}
      ${metric('累计收益',pct(stats.net_return),'盈亏 '+amount(stats.pnl))}
      ${metric(benchmark,pct(stats.benchmark_return),'超额 '+pct(stats.excess_return))}
      ${metric('最大回撤',pct(stats.max_drawdown),'费用 '+amount(stats.fees))}
      </div>
    </section>
    <section><div class="row"><h2>调仓日历</h2><label class="check">
      <input type="checkbox" id="paperAuto" ${account.auto?'checked':''}>随行情自动推进</label></div>
      <div class="paper-calendar">
      ${metric('首个信号日',esc(account.start),'初始资金 '+amount(account.initial))}
      ${metric('待执行开盘',due,dayLink(account.signal_id))}
      ${metric('下一信号日',esc(account.next_signal||'待日历更新'),`还需 ${account.until_signal} 个交易日`)}
      ${metric('下一调仓日',esc(account.next_execution||'待日历更新'),'按交易日历推算')}</div>
      ${account.upcoming.length?`<details class="list"><summary>查看后续调仓日期</summary>
        ${table(['收盘信号日','预计执行日'],account.upcoming.map(r=>[esc(r.signal),esc(r.execution||'待日历更新')]),'')}</details>`:''}
      ${account.error?`<p class="hint">自动推进暂停，${esc(account.error)}。检查行情后手动推进重试。</p>`:''}
      <div class="row list"><p>行情截至 ${esc(desk.latest||"—")} · ${!desk.latest?'暂无行情':account.remaining?`待推进 ${account.remaining} 个交易日`:'已同步到最新快照'}<br>
      开户时快照截至 ${esc(account.opened_on)}，此前的模拟成交属于历史回放。</p>
      <div class="tools"><button id="paperStep" ${account.remaining?'':'disabled'}>推进一天</button>
      <button id="paperSync" class="primary" ${account.remaining?'':'disabled'}>同步至最新</button></div></div>
      <progress id="paperProgress" hidden></progress><small id="paperState" role="status"></small>
    </section>
    <section><div class="row"><h2>净值与回测偏差</h2><button id="paperCompare" ${curve.length>1?'':'disabled'}>同区间重跑回测</button></div>
      <p>以首个信号日为 1。对照使用相同策略、初始资金和交易费用，按当前快照重新计算。</p>
      <div id="paperPlot"></div><div id="paperGap"></div></section>
    <section><div class="row"><h2>每日账本</h2><div class="tools"><button id="paperPrev">上一日</button>
      <select id="paperDay" aria-label="账本日期">${curve.map(c=>option(c.day,c.day,account.day)).join('')}</select>
      <button id="paperNext">下一日</button></div></div><div id="paperBook"></div></section>
    <details class="panel"><summary>每日净值与信号 · ${curve.length-1} 个交易日</summary><div id="paperDays"></div></details>`;

  function plot(comparison){
    const lines=[['模拟盘','#0c6855',curve.map(c=>c.nav)],[benchmark,'#6475c4',curve.map(c=>c.benchmark_nav)]];
    if(comparison)lines.push(['同区间回测','#c27220',[1,...comparison.points.map(p=>p.nav)]]);
    const all=lines.flatMap(l=>l[2]), low=Math.min(...all), high=Math.max(...all);
    const pad=Math.max((high-low)*0.1,0.002), min=low-pad, max=high+pad;
    const x=i=>64+802*i/Math.max(1,curve.length-1), y=n=>12+200*(max-n)/(max-min);
    const grid=Array.from({length:5},(_,i)=>{
      const v=min+i*(max-min)/4;
      return `<line x1="64" x2="866" y1="${y(v)}" y2="${y(v)}" stroke="#e0e9e5"/>
       <text x="52" y="${y(v)+5}" text-anchor="end">${v.toFixed(3)}</text>`;
    }).join('');
    $('paperPlot').innerHTML=curve.length===1?'<p class="empty">首日信号已保存，下一交易日完成结算后显示净值。</p>':
      `<div class="tools list">${lines.map(([label,color])=>`<span style="color:${color}">● ${label}</span>`).join('')}</div>
       <div class="scroll"><svg class="paper-chart" viewBox="0 0 880 245" role="img" aria-label="模拟盘和基准净值曲线">
       ${grid}${lines.map(([,color,values],i)=>`<polyline fill="none" stroke="${color}" stroke-width="2.5"
       ${i===2?'stroke-dasharray="6 6"':''} points="${values.map((v,n)=>`${x(n)},${y(v)}`).join(' ')}"/>`).join('')}
       <text x="64" y="238">${esc(account.start)}</text><text x="866" text-anchor="end" y="238">${esc(account.day)}</text></svg></div>`;
    $('paperDays').innerHTML=table(['日期','阶段','总资产','日收益','净值','基准净值','回撤','回测偏差','信号'],
      curve.map((r,i)=>[`<button class="subtle" data-book="${i}">${esc(r.day)}</button>`,!i?'初始':r.replay?'回放':'跟踪',
        money(r.equity),pct(r.daily),money(r.nav,4),money(r.benchmark_nav,4),pct(r.drawdown),
        comparison&&i?pct(comparison.points[i-1].gap):'—',dayLink(r.signal_id)]).reverse(),'');
  }
  plot();
  $('paperRefresh').onclick=()=>navigate();
  $('paperAuto').onchange=e=>{
    const input=e.target, enabled=input.checked;
    perform(input,async()=>{
      try{await send('auto',{key,enabled});if(live())await navigate();}
      catch(err){input.checked=!enabled;throw err;}
    });
  };
  $('paperCompare').onclick=e=>perform(e.target,async()=>{
    const box=$('paperGap');
    box.textContent='正在重跑回测…';
    try{
      const r=await send('compare',{key});
      if(!live())return;
      if(r.end!==account.day) return navigate();
      plot(r);
      box.innerHTML=`<div class="paper-calendar">${metric('回测收益',pct(r.net_return))}
        ${metric('累计收益差',money(r.gap*100,4)+' 个百分点')}
        ${metric('最大绝对偏差',money(Math.abs(r.worst.gap)*100,4)+' 个百分点',r.first_difference?esc(r.worst.day):'')}
        ${metric('费用差',amount(r.fee_gap))}</div>
        <p>模拟盘减回测，按交易日对齐。${r.first_difference?'首次资产差异出现在 '+esc(r.first_difference)+'，可在下方逐日核对成交和快照。':'每日资产按分核对一致。'}</p>`;
    }catch(err){box.textContent='';throw err;}
  });

  async function sync(single){
    const progress=$('paperProgress'), state=$('paperState');
    const controls=['paperStep','paperSync','paperCompare','paperAuto'].map($);
    controls.forEach(b=>b.disabled=true);
    progress.hidden=false;
    progress.max=account.remaining;
    progress.value=0;
    try{
      let remaining=account.remaining;
      while(remaining>0&&live()){
        state.textContent=`正在推进，剩余 ${remaining} 个交易日…`;
        const r=await send('advance',{key,...(single?{until:account.tomorrow}:{})});
        remaining=r.remaining;
        progress.value=account.remaining-remaining;
        if(single||!r.advanced)break;
      }
      if(live())await navigate();
    }catch(err){
      if(live()){await navigate();notice(err.message);}
    }
  }
  $('paperStep').onclick=()=>sync(true);
  $('paperSync').onclick=()=>sync(false);

  const reason={filled:'已成交',limit_up:'涨停',limit_down:'跌停',invalid_open:'开盘价无效',invalid_factor:'缺少复权因子',
    invalid_previous:'前收无效',missing_quote:'缺少行情',cash:'资金不足',capacity:'成交额限制',lot:'不足交易单位',invalid_amount:'成交额缺失'};
  let request=0;
  async function book(i){
    const row=curve[i], seq=++request;
    $('paperDay').selectedIndex=i;
    $('paperPrev').disabled=i===0;
    $('paperNext').disabled=i===curve.length-1;
    $('paperBook').textContent='正在读取…';
    const {book:b}=await api(base+'session?day='+row.day);
    if(!live()||seq!==request)return;
    $('paperBook').innerHTML=`<div class="row list"><p>快照 ${esc(row.snapshot)} · 资产 ${amount(row.equity)} · 现金 ${amount(row.cash)} · 当日费用 ${amount(row.fee)}</p>
      ${dayLink(row.signal_id)}</div>
      <h3 class="title">收盘持仓</h3>${table(['证券','股数','估值价','市值','仓位','状态'],
        Object.entries(b.positions).map(([code,p])=>[esc(code),num(p.shares),money(p.price),money(p.value),pct(p.value/b.equity),p.stale?'沿用上次估值':'收盘价']),'空仓')}
      <h3 class="title">开盘委托与成交</h3>${table(['证券','方向','委托股数','成交股数','成交价','成交额','费用','结果'],
        b.orders.map(o=>[esc(o.instrument),o.side==='BUY'?'买入':'卖出',num(o.requested_shares),num(o.filled_shares),
        money(o.price_cny),money(o.value),money(o.cost),(o.status==='reduced'?'部分成交 · ':o.status==='unfilled'?'未成交 · ':'')+esc(reason[o.reason]||o.reason)]),'当日无委托')}
      ${b.actions.length?`<h3 class="title">推算的公司行动</h3>${table(['证券','原持股','现持股','分红','零股折现'],
        b.actions.map(a=>[esc(a.instrument),num(a.shares_before),num(a.shares_after),money(a.dividend_cash),money(a.lieu_cash)]),'')}`:''}`;
  }
  $('paperDay').onchange=e=>book(e.target.selectedIndex);
  $('paperPrev').onclick=()=>book($('paperDay').selectedIndex-1);
  $('paperNext').onclick=()=>book($('paperDay').selectedIndex+1);
  $('paperDays').onclick=e=>{
    const btn=e.target.closest('[data-book]');
    if(btn){book(Number(btn.dataset.book));$('paperDay').scrollIntoView({block:'center'});}
  };
  await book(curve.length-1);
}
