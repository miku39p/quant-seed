'use strict';

async function paperPage(current, mode, id){
  const live = () => current === version;
  const home = '<a href="#paper">← 模拟盘</a>';
  const amount = value => '¥' + money(value);
  const table = (titles, rows, empty) => rows.length ? `<div class="scroll"><table>
    <thead><tr>${titles.map(t=>`<th>${t}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${v}</td>`).join('')}</tr>`).join('')}</tbody>
    </table></div>` : `<p class="empty">${empty}</p>`;
  const metric = (title, value, extra='') => `<div><small>${title}</small><strong>${value}</strong><small>${extra}</small></div>`;
  const weight = v => v == null ? '—' : (v * 100).toFixed(2) + '%';
  let [desk, riskPresets] = await Promise.all([api('paper'), api('risk')]);
  if(!live()) return;
  const trackById = key => desk.tracks.find(t=>t.id===Number(key));
  const summary = spec => {
    const p = spec.portfolio;
    const models = spec.strategies.map(m=>`${esc(m.name)} · ${m.count} 只 · ${money(m.weight*100)}%`).join(' ＋ ');
    return `${esc(opts.universes[p.universe]||p.universe)} · 仓位 ${money(p.exposure*100)}% · 每 ${p.interval} 个交易日调仓<br>${models}`;
  };
  const trackLabel = t => `${esc(t.name)}的信号 · 开始 ${esc(t.start)} · 每 ${t.interval} 个交易日`;
  const send = (action, values) => api('paper',{action,...values,...(action==='auto'||action==='bind'?{}:{snapshot:desk.snapshot})});
  async function perform(btn, action){
    btn.disabled = true;
    notice();
    try{ await action(); }
    catch(err){ if(live()) notice(err.message); }
    finally{ btn.disabled = false; }
  }
  const reason = {filled:'已成交',limit_up:'涨停',limit_down:'跌停',invalid_open:'开盘价无效',invalid_factor:'缺少复权因子',
    invalid_previous:'前收无效',missing_quote:'缺少行情',cash:'资金不足',capacity:'成交额限制',lot:'不足交易单位',invalid_amount:'成交额缺失'};

  if(!desk.latest) notice('暂无可用行情，只能查看已有的模拟账户。');

  if(!mode){
    const progress = a => a.error ? '<span class="error">需处理</span>' : a.remaining ? `待推进 ${a.remaining} 日` : '已最新';
    page.innerHTML = `<div class="row"><div><h1>模拟盘</h1><p>行情截至 ${esc(desk.latest||"—")} · 仅做本地模拟，无真实资金交易</p></div>
      <div class="tools"><a class="btn primary" href="#paper/new">＋ 新建模拟账户</a></div></div>
      ${desk.tracks.length ? '' : `<section><div class="row"><p>还没有每日选股信号记录。模拟账户需要绑定一条信号记录。</p>
        <a class="btn" href="#signals">去每日选股</a></div></section>`}
      <section><div class="row"><h2>模拟账户</h2><span class="pill">${desk.accounts.length} 个账户</span></div>
      ${desk.accounts.length ? `<div class="paperAccounts">${desk.accounts.map(a=>`<div class="swipe" data-account="${a.id}">
        <button class="removeCase" data-paper-delete="${a.id}" tabindex="-1" aria-hidden="true">删除</button>
        <div class="swipeSurface">
          <a class="caseLink paperAccountLink" href="#paper/${a.id}"><div class="caseTitle"><h3>${esc(a.name)}</h3>
            <small>绑定 <span>${esc(a.track_name)}</span> · <span class="nw">已结算至 ${esc(a.day)}</span></small>
            <small><span class="nw">待执行 ${a.has_pending ? esc(a.pending || '待交易日历更新') : '—'}</span> ·
            <span class="nw">下一信号日 ${esc(a.next_signal || (a.until_signal ? `还需 ${a.until_signal} 个交易日` : '待日历更新'))}</span></small></div>
            <div class="caseReturn"><small>累计收益</small><strong>${colored(a.net_return)}</strong><small>资产 ${money(a.equity)}</small></div>
            <span aria-hidden="true">›</span></a>
          <div class="caseTools"><small>${progress(a)}</small>
            <button class="subtle caseMore" aria-label="${esc(a.name)} 删除账户" data-paper-more="${a.id}">•••</button></div>
        </div></div>`).join('')}</div>`
        : '<p class="empty">还没有模拟账户。点击「新建模拟账户」，选择一条信号记录即可开始。</p>'}</section>`;
    const dialog = $('caseOptions');
    page.onclick = e => {
      const b = e.target.closest('[data-paper-more],[data-paper-delete]');
      if (!b) return;
      const key = Number(b.dataset.paperMore ?? b.dataset.paperDelete);
      const account = desk.accounts.find(a => a.id === key);
      if (!account) return;
      dialog.innerHTML = `<h2 id="optionTitle">删除模拟账户「${esc(account.name)}」？</h2>
        <p>绑定信号记录：${esc(account.track_name)}</p>
        <p class="deleteInfo">该账户的每日账本、净值曲线、操作日志和绑定历史将一并删除，绑定的信号记录会保留。删除后无法恢复。</p>
        <p role="alert" class="error" id="deleteError"></p>
        <div class="row"><button id="dismiss" autofocus>取消</button>
        <button class="confirmDelete" id="removeResult">确认删除</button></div>`;
      $('dismiss').onclick = () => dialog.close();
      $('removeResult').onclick = async ev => {
        const action = ev.currentTarget;
        action.disabled = true;
        try {
          await api('paper', {action:'delete', key});
          dialog.close();
          if (live()) await navigate();
        } catch (error) {
          if (dialog.open) { $('deleteError').textContent = error.message; action.disabled = false; }
          else notice(error.message);
        }
      };
      reveal(b.closest('.swipe'), false);
      dialog.showModal();
    };
    return;
  }

  if(mode === 'new'){
    if(!desk.latest){ page.innerHTML = home; return; }
    if(!desk.tracks.length){
      page.innerHTML = `${home}<section><h1>新建模拟账户</h1><div class="row"><p>还没有每日选股信号记录，请先生成一条信号记录。</p>
        <a class="btn primary" href="#signals">去每日选股</a></div></section>`;
      return;
    }
    page.innerHTML = `${home}<section><h1>新建模拟账户</h1>
      <form id="paperCreate"><div class="fields">
      <label>账户名称<input name="name" maxlength="64" required></label>
      <label>绑定信号记录<select name="track_id" required>${desk.tracks.map(t=>`<option value="${t.id}">${trackLabel(t)}</option>`).join('')}</select></label>
      <label>开始日期<input name="day" type="date" min="${esc(desk.first)}" max="${esc(desk.latest)}" value="${esc(desk.latest)}" required></label>
      <label>初始资金（元）<input name="cash" type="number" step="0.01" min="0.01" value="100000" required></label>
      <label>对比基准<select name="benchmark">${Object.entries(desk.benchmarks).map(([k,v])=>
        option(k,v,desk.default_benchmark)).join('')}</select></label>
      <label>账户风控<select name="account_risk">${riskSelectHtml('account',null,riskPresets,{inheritOption:true})}</select></label></div>
      <div id="paperTrackSummary" class="list"></div>
      <label class="check"><input name="auto" type="checkbox">工作台运行期间，随本地新行情自动推进</label>
      <p>从空仓开始。开始日期若是该信号记录的信号日，当日收盘生成信号，下一交易日开盘模拟成交；否则等到它的下一个信号日。选择过去的日期会回放历史。</p>
      <button type="submit" class="primary submit">创建账户</button></form></section>`;
    const form = $('paperCreate');
    const select = form.elements.track_id;
    const show = () => { const t = trackById(select.value); $('paperTrackSummary').innerHTML = t ? summary({portfolio:t, strategies:t.strategies}) : ''; };
    select.onchange = show;
    show();
    form.onsubmit = e => {
      e.preventDefault();
      const values = Object.fromEntries(new FormData(form));
      perform(form.querySelector('button'), async () => {
        const riskVal = values.account_risk;
        const account_risk = riskVal === '__inherit__' ? 'inherit' : (riskVal ? {preset_id: Number(riskVal)} : null);
        const result = await send('open', {name:values.name, track_id:Number(values.track_id), start:values.day,
          cash:Number(values.cash), benchmark:values.benchmark, auto:!!values.auto, account_risk});
        if(live()) location.hash = 'paper/' + result.id;
      });
    };
    return;
  }

  let account = desk.accounts.find(a=>a.id===Number(mode));
  if(!account) throw Error('找不到模拟账户');
  const key = account.id;
  const base = `paper/accounts/${key}/`;
  let {curve,stats} = await api(base+'history');
  let {logs, bindings: bound} = await api(`paper/accounts/${key}`);
  if(!live()) return;
  if(curve.at(-1).day !== account.day) return navigate();
  const benchmark = esc(desk.benchmarks[account.benchmark]);
  const others = desk.tracks.filter(t=>t.id!==account.track_id);
  const due = account.has_pending ? esc(account.pending || '待交易日历更新') : '无待执行信号';
  const until = account.until_signal == null ? '' : `还需 ${account.until_signal} 个交易日`;
  page.innerHTML = `<div class="row">${home}<button id="paperRefresh">刷新</button></div>
    <section class="hero paper-hero">
      <div class="row"><h2>${esc(account.name)}</h2><span id="paperAsOf" class="pill">截至 ${esc(account.day)}</span></div>
      <p>绑定信号记录：<a href="#signals/${account.track_id}">${esc(account.track_name)}</a>${account.switched?' · 曾切换过信号记录':''}<br>${summary(account.spec)}<br>账户风控：<span id="paperRiskSummary">${esc(account.account_risk_summary || '无')}</span></p>
      <div id="paperMetrics" class="metrics">
      ${metric('账户总资产',amount(account.equity),'现金 '+amount(account.cash))}
      ${metric('累计收益',pct(stats.net_return),'盈亏 '+amount(stats.pnl))}
      ${metric(benchmark,pct(stats.benchmark_return),'超额 '+pct(stats.excess_return))}
      ${metric('最大回撤',pct(stats.max_drawdown),'费用 '+amount(stats.fees))}
      </div>
      <details class="list"><summary>调整账户风控</summary>
        <form id="paperRiskForm" class="row list"><label>账户风控模板<select name="account_risk">
          ${riskSelectHtml('account', account.account_risk, riskPresets)}</select></label>
          <button type="submit">保存风控</button></form>
        <p>切换后固化当前模板参数快照，自下一交易日起生效；修改或删除风控模板不影响已固化设置。</p>
      </details>
      <details class="list"><summary>切换绑定的信号记录</summary>
        ${others.length ? `<form id="paperBind" class="row list"><label>新的信号记录<select name="track_id">
          ${others.map(t=>`<option value="${t.id}">${trackLabel(t)}</option>`).join('')}</select></label>
          <button type="submit">切换</button></form>` : '<p>没有其他可切换的信号记录。</p>'}
        <p>切换不改变当前现金、持仓和历史记录。尚未执行的旧信号会取消，账户等到新信号记录的下一个正常信号日再按新信号差额调仓（先卖后买）。</p>
        ${bound.length>1 ? table(['生效于（结算日之后）','信号记录','切换时间'], bound.map((b,i)=>[
          i ? esc(b.day) : '开户', esc(b.track_name), esc(new Date(b.created).toLocaleString('zh-CN'))]),'') : ''}
      </details>
    </section>
    <section><div class="row"><h2>调仓日历</h2><label class="check">
      <input type="checkbox" id="paperAuto" ${account.auto?'checked':''}>随行情自动推进</label></div>
      <div id="paperCalendar" class="paper-calendar">
      ${metric('开始日期',esc(account.start),'初始资金 '+amount(account.initial))}
      ${metric('待执行开盘',due,account.has_pending?'信号日 '+esc(account.signal_date):account.cancelled_signal?'已取消 '+esc(account.cancelled_signal.signal_date)+' 的旧信号':'')}
      ${metric('下一信号日',esc(account.next_signal||'待日历更新'),until)}
      ${metric('下一调仓日',esc(account.next_execution||'待日历更新'),'按交易日历推算')}</div>
      <div id="paperUpcoming">${account.upcoming.length?`<details class="list"><summary>查看后续信号日期</summary>
        ${table(['收盘信号日','预计执行日'],account.upcoming.map(r=>[esc(r.signal),esc(r.execution||'待日历更新')]),'')}</details>`:''}
      </div>
      <p id="paperAutoError" class="hint" ${account.error?'':'hidden'}>${account.error?`自动推进暂停，${esc(account.error)}。检查行情后手动推进重试。`:''}</p>
      <div id="paperMarketStatus" class="row list"><p>行情截至 ${esc(desk.latest||"—")} · ${!desk.latest?'暂无行情':account.remaining?`待推进 ${account.remaining} 个交易日`:'已同步到最新快照'}<br>
      开户时快照截至 ${esc(account.opened_on)}，此前的模拟成交属于历史回放。</p>
      <div class="tools"><button id="paperStep" ${account.remaining?'':'disabled'}>推进至下一调仓日</button>
      <button id="paperSync" class="primary" ${account.remaining?'':'disabled'}>同步至最新</button></div></div>
      <progress id="paperProgress" hidden></progress><small id="paperState" role="status"></small>
    </section>
    <section><div class="row"><h2>操作日志</h2><div class="tools"><button id="logPrev">上月</button>
      <strong id="logMonth"></strong><button id="logNext">下月</button></div></div>
      <p>只记录有操作的日期：开户、调仓成交或跳过、风控触发、分红送转、切换信号或风控。</p>
      <div class="log-calendar" id="logCalendar"></div><div id="logDetail" class="list"></div>
    </section>
    <section><div class="chart-title"><h2>收益走势</h2><div class="tools"><button id="paperCompare" ${curve.length>1 && !account.switched && curve[0].signal_date?'':'disabled'}>同区间重跑回测</button>
      <div id="tabs"><button data-mode="nav" aria-pressed="true">累计收益</button><button data-mode="dd" aria-pressed="false">回撤</button></div></div></div>
      <div class="benchmarkBar">
        <label>对比基准<select id="benchmark">${choices(desk.benchmarks, account.benchmark)}</select></label>
        <div id="relative" aria-live="polite"></div>
        <p id="benchmarkError" class="error" role="alert" hidden></p>
      </div>
      <p>${account.switched ? '账户切换过信号记录，无法与单一策略的回测对照。' : !curve[0].signal_date ? '账户开始日不是所绑定信号记录的信号日，无法与回测对照。' :
        '以开始日期为 1。对照使用相同信号记录的策略、初始资金和交易费用，按当前快照重新计算。'} 橙色圆点表示当日收盘产生了信号，点击查看信号详情。</p>
      <p id="fallback">正在读取曲线…</p><div id="live" hidden><div id="legend"></div>
      <svg id="graph" role="img" aria-label="累计收益曲线"></svg><input type="range" min="-1" step="1" id="timeline" aria-label="选择期初或交易日">
      <div class="row"><span id="stamp"></span><small>拖动查看 · 虚线为基准 · 圆点为信号</small></div></div>
      <div id="paperSignal" class="list"></div>
      <div id="paperGap"></div></section>
    <section class="daily" id="daily">
    <div class="row"><h2>每日账户</h2><small>快照 <span id="paperSnapshot"></span></small></div>
    <div id="accountDay"><div class="dayNav">
    <button id="prevDay" aria-label="上一交易日">上一日</button>
    <button class="dayChoice" id="date" aria-haspopup="dialog" aria-label="打开交易日历">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 2v6M17 2v6M3 10h18"/></svg>
      <span id="dayLabel"></span></button>
    <button id="nextDay" aria-label="下一交易日">下一日</button></div>
    <div id="balance"></div></div>
    <div id="positions"></div><div id="orders"></div>
    </section>`;

  const bindForm = $('paperBind');
  if(bindForm) bindForm.onsubmit = e => {
    e.preventDefault();
    const track = Number(bindForm.elements.track_id.value);
    const target = trackById(track);
    if(!confirm(`确定把账户切换到「${target ? target.name : track}」的信号记录吗？`)) return;
    perform(bindForm.querySelector('button'), async () => {
      await send('bind', {key, track_id:track});
      if(live()) await navigate();
    });
  };

  // Operation log calendar
  let month = account.day.slice(0,7);
  let selectedDay = null;
  const shift = (ym, delta) => {
    const [y,m] = ym.split('-').map(Number);
    const d = new Date(Date.UTC(y, m-1+delta, 1));
    return d.toISOString().slice(0,7);
  };
  function logEntries(entries){
    if(!entries.length) return '<p class="empty">当天没有操作记录。</p>';
    return entries.map(e => {
      const d = e.detail;
      if(e.kind === '开户') return `<h3 class="title">开户</h3><p>初始资金 ${amount(d.initial)} · 绑定信号记录 ${esc(d.track_name)}${d.signal?' · 当日收盘生成信号':''}</p>`;
      if(e.kind === '切换信号') return `<h3 class="title">切换信号</h3><p>${esc(d.old_track_name)} → ${esc(d.track_name)}，自 ${esc(d.effective_after)} 之后生效，等到新信号记录的下一个正常信号日。${
        d.cancelled_signal ? `已取消 ${esc(d.cancelled_signal.signal_date)} 尚未执行的旧信号。` : ''}</p>`;
      if(e.kind === '风控') return `<h3 class="title">风控触发</h3>${table(['规则','标的','动作','说明'],
        (d.events||[]).map(ev=>[esc(ev.rule_label||ev.rule),esc(ev.instrument||'组合'),esc(ev.action),esc(ev.detail)]),'')}`;
      if(e.kind === '切换风控') return `<h3 class="title">切换风控</h3><p>${esc(d.old_risk)} → ${esc(d.new_risk)}，自 ${esc(d.effective_after)} 之后生效。</p>`;
      if(e.kind === '分红送转') return `<h3 class="title">分红送转</h3>${table(['证券','原持股','现持股','分红','零股折现'],
        d.actions.map(a=>[esc(a.instrument),num(a.shares_before),num(a.shares_after),money(a.dividend_cash),money(a.lieu_cash)]),'')}`;
      return `<h3 class="title">调仓${d.risk_triggered?'（风控触发）':''}</h3><p>信号日 ${esc(d.signal_date||'—')}${d.track_name?' · '+esc(d.track_name):''} · 费用 ${amount(d.fee)} · 收盘现金 ${amount(d.cash)}</p>
        ${table(['证券','方向','委托股数','成交股数','剩余股数','成交价','成交额','费用','结果'], d.orders.map(o=>[esc(o.instrument),
          o.side==='BUY'?'买入':'卖出',num(o.requested_shares),num(o.filled_shares),
          num(o.remaining_shares),money(o.price_cny),money(o.value),money(o.cost),
          (o.status==='reduced'?'部分成交 · ':o.status==='unfilled'?'未成交 · ':'')+esc(reason[o.reason]||o.reason)]),'')}`;
    }).join('');
  }
  function showMonth(){
    const days = logs.filter(d => d.day.startsWith(month));
    $('logMonth').textContent = `${month.slice(0,4)} 年 ${Number(month.slice(5))} 月`;
    const active = Object.fromEntries(days.map(d=>[d.day,d]));
    const [y,m] = month.split('-').map(Number);
    const lead = (new Date(Date.UTC(y, m-1, 1)).getUTCDay() + 6) % 7;
    const count = new Date(Date.UTC(y, m, 0)).getUTCDate();
    let cells = ['一','二','三','四','五','六','日'].map(w=>`<span class="log-week">${w}</span>`).join('');
    cells += '<span></span>'.repeat(lead);
    for(let d=1; d<=count; d++){
      const day = `${month}-${String(d).padStart(2,'0')}`;
      const hit = active[day];
      cells += hit ? `<button type="button" class="log-day active${day===selectedDay?' selected':''}" data-day="${day}"
        title="${esc(hit.kinds.join('、'))}"><b>${d}</b><small>${esc(hit.kinds.join(' '))}</small></button>`
        : `<span class="log-day">${d}</span>`;
    }
    $('logCalendar').innerHTML = cells;
    const pick = selectedDay && selectedDay.startsWith(month) ? selectedDay : days.length ? days.at(-1).day : null;
    selectedDay = pick;
    $('logDetail').innerHTML = pick ? `<h3>${esc(pick)}</h3>` + logEntries(active[pick].entries)
      : '<p class="empty">本月没有操作记录。</p>';
    $('logCalendar').querySelectorAll('[data-day]').forEach(b=>b.classList.toggle('selected', b.dataset.day===pick));
  }
  $('logCalendar').onclick = e => {
    const btn = e.target.closest('[data-day]');
    if(btn){ selectedDay = btn.dataset.day; showMonth(); }
  };
  $('logPrev').onclick = () => { month = shift(month,-1); selectedDay = null; showMonth(); };
  $('logNext').onclick = () => { month = shift(month,1); selectedDay = null; showMonth(); };
  showMonth();

  let dates = curve.map(c=>c.day);
  let signalDays = curve.map((c,i)=>c.signal?i:-1).filter(i=>i>=0);
  let comparison = null, benchCode = account.benchmark, benchNav = curve.map(c=>c.benchmark_nav);
  let removeChart = null, cursor = null, shownSignal = null, closedSignal = null, dayIndex = curve.length-1, bookRequest = 0;
  const previousDispose = dispose;
  dispose = () => { previousDispose?.(); removeChart?.(); };

  function drawChart(){
    const keep = cursor ?? $('timeline')?.value ?? null;
    removeChart?.();
    $('legend').replaceChildren();
    const lines = [{name:'模拟账户', nav:curve.map(c=>c.nav)}, {name:benchmarkName(benchCode), benchmark:true, nav:benchNav}];
    if(comparison) lines.push({name:'同区间回测', nav:[1, ...comparison.points.map(p=>p.nav)]});
    for(const l of lines){ let high = 1; l.dd = l.nav.map(v=>v/(high=Math.max(high,v))-1); }
    const benchReturn = benchNav.at(-1) - 1, pp = (curve.at(-1).nav - benchNav.at(-1)) * 100;
    $('relative').innerHTML = `<div><small>区间基准收益</small>${colored(benchReturn)}</div>
      <div><small>超额收益（百分点）</small><strong class="${pp>0?'up':'down'}">${pp>0?'+':''}${money(pp)}</strong></div>`;
    removeChart = mountChart({dates, lines, signals:signalDays, onSignal:showSignal});
    if(keep !== null){ $('timeline').value = keep; $('timeline').dispatchEvent(new Event('input')); }
    cursor = $('timeline').value;
  }

  function showSignal(i){
    const row = curve[i], sig = row?.signal;
    if(!sig) return;
    shownSignal = i;
    const box = $('paperSignal');
    box.innerHTML = `<section class="panel"><div class="row"><h3>信号详情 · ${esc(sig.signal_date)}</h3><button class="subtle" id="paperSignalClose">收起</button></div>
      <p>${esc(sig.track_name || '')} · 计划执行日 ${esc(sig.execution_date || '待日历更新')}${sig.execution_date_estimated?'（估算）':''}${
        sig.strategies?.length ? ' · ' + sig.strategies.map(m=>`${esc(m.name)} ${m.count} 只`).join(' ＋ ') : ''}${
        row.cancelled ? ' · <span class="error">该信号在切换信号记录后已取消，未执行</span>' : ''}</p>
      ${table(['排名','证券','目标权重','参考价','打分','状态'], (sig.targets||[]).map(t=>[
        t.rank ?? '—', esc(t.instrument), weight(t.target_weight), money(t.reference_price),
        t.score == null ? '—' : Number(t.score).toFixed(2), esc(t.status)]), '本次信号没有入选股票')}
      <button class="subtle" data-daily="${i}">查看 ${esc(sig.signal_date)} 每日账户</button></section>`;
    $('paperSignalClose').onclick = () => { closedSignal = i; shownSignal = null; box.replaceChildren(); };
    box.querySelector('[data-daily]').onclick = () => selectDay(i);
  }

  // Follow the chart cursor: any move onto a signal day shows that day's stored signal at once.
  function followSignal(){
    const i = Number($('timeline').value);
    if(i !== closedSignal) closedSignal = null;
    if(i >= 0 && curve[i]?.signal){
      if(i !== closedSignal && shownSignal !== i) showSignal(i);
    }else if(shownSignal !== null || $('paperSignal').childElementCount){
      shownSignal = null;
      $('paperSignal').replaceChildren();
    }
  }
  $('timeline').addEventListener('input', followSignal);
  // mountChart writes the cursor date into #stamp on every hover, tap, drag and slider move.
  new MutationObserver(followSignal).observe($('stamp'), {childList: true, characterData: true, subtree: true});

  drawChart();
  $('benchmark').onchange = async e => {
    const select = e.target, next = select.value, error = $('benchmarkError');
    error.hidden = true;
    select.disabled = true;
    try{
      const result = next === account.benchmark ? null : await api(base + 'history?benchmark=' + encodeURIComponent(next));
      if(!live()) return;
      benchNav = result ? result.curve.map(c=>c.benchmark_nav) : curve.map(c=>c.benchmark_nav);
      benchCode = next;
      drawChart();
    }catch(err){
      if(!live()) return;
      error.hidden = false;
      error.textContent = err.message + ' 已保留原基准。';
      select.value = benchCode;
    }finally{ select.disabled = false; }
  };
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
      comparison=r;
      drawChart();
      box.innerHTML=`<div class="paper-calendar">${metric('回测收益',pct(r.net_return))}
        ${metric('累计收益差',money(r.gap*100,4)+' 个百分点')}
        ${metric('最大绝对偏差',money(Math.abs(r.worst.gap)*100,4)+' 个百分点',r.first_difference?esc(r.worst.day):'')}
        ${metric('费用差',amount(r.fee_gap))}</div>
        <p>模拟盘减回测，按交易日对齐。${r.first_difference?'首次资产差异出现在 '+esc(r.first_difference)+'，可在下方逐日核对成交和快照。':'每日资产按分核对一致。'}</p>`;
    }catch(err){box.textContent='';throw err;}
  });

  async function refreshAccountView(){
    const [nextDesk, nextHistory, nextDetail] = await Promise.all([
      api('paper'), api(base+'history'), api(`paper/accounts/${key}`)
    ]);
    const updated = nextDesk.accounts.find(item => item.id === key);
    if(!updated || nextHistory.curve.at(-1).day !== updated.day){
      return navigate();
    }
    desk = nextDesk;
    Object.assign(account, updated);
    curve = nextHistory.curve;
    stats = nextHistory.stats;
    logs = nextDetail.logs;
    bound = nextDetail.bindings;
    dates = curve.map(row => row.day);
    signalDays = curve.map((row, i) => row.signal ? i : -1).filter(i => i >= 0);
    benchCode = account.benchmark;
    benchNav = curve.map(row => row.benchmark_nav);
    comparison = null;
    cursor = String(curve.length - 1);
    shownSignal = null;
    closedSignal = null;
    dayIndex = curve.length - 1;
    month = account.day.slice(0, 7);
    selectedDay = null;

    $('paperAsOf').textContent = `截至 ${account.day}`;
    $('paperMetrics').innerHTML = [
      metric('账户总资产', amount(account.equity), '现金 '+amount(account.cash)),
      metric('累计收益', pct(stats.net_return), '盈亏 '+amount(stats.pnl)),
      metric(esc(desk.benchmarks[account.benchmark] || account.benchmark), pct(stats.benchmark_return), '超额 '+pct(stats.excess_return)),
      metric('最大回撤', pct(stats.max_drawdown), '费用 '+amount(stats.fees)),
    ].join('');
    const due = account.has_pending ? esc(account.pending || '待交易日历更新') : '无待执行信号';
    const until = account.until_signal == null ? '' : `还需 ${account.until_signal} 个交易日`;
    $('paperCalendar').innerHTML = [
      metric('开始日期', esc(account.start), '初始资金 '+amount(account.initial)),
      metric('待执行开盘', due, account.has_pending ? '信号日 '+esc(account.signal_date) : account.cancelled_signal ? '已取消 '+esc(account.cancelled_signal.signal_date)+' 的旧信号' : ''),
      metric('下一信号日', esc(account.next_signal || '待日历更新'), until),
      metric('下一调仓日', esc(account.next_execution || '待日历更新'), '按交易日历推算'),
    ].join('');
    $('paperUpcoming').innerHTML = account.upcoming.length ? `<details class="list"><summary>查看后续信号日期</summary>
      ${table(['收盘信号日','预计执行日'], account.upcoming.map(row => [esc(row.signal), esc(row.execution || '待日历更新')]), '')}</details>` : '';
    const autoError = $('paperAutoError');
    autoError.hidden = !account.error;
    autoError.textContent = account.error ? `自动推进暂停，${account.error}。检查行情后手动推进重试。` : '';
    $('paperMarketStatus').innerHTML = `<p>行情截至 ${esc(desk.latest || '—')} · ${!desk.latest ? '暂无行情' : account.remaining ? `待推进 ${account.remaining} 个交易日` : '已同步到最新快照'}<br>
      开户时快照截至 ${esc(account.opened_on)}，此前的模拟成交属于历史回放。</p>
      <div class="tools"><button id="paperStep" ${account.remaining ? '' : 'disabled'}>推进至下一调仓日</button>
      <button id="paperSync" class="primary" ${account.remaining ? '' : 'disabled'}>同步至最新</button></div>`;
    $('paperAuto').checked = account.auto;
    $('paperAuto').disabled = false;
    $('paperCompare').disabled = !(curve.length > 1 && !account.switched && curve[0].signal_date);
    $('paperGap').replaceChildren();
    $('paperSignal').replaceChildren();
    $('paperProgress').hidden = true;
    $('paperState').textContent = '';
    showMonth();
    drawChart();
    selectDay(curve.length - 1);
    $('paperStep').onclick = () => sync(true);
    $('paperSync').onclick = () => sync(false);
  }

  async function sync(rebalance){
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
        const r=await send('advance',{key,...(rebalance?{to_rebalance:true}:{})});
        remaining=r.remaining;
        progress.value=account.remaining-remaining;
        if(!r.advanced)break;
      }
      if(live())await refreshAccountView();
    }catch(err){
      if(live()){notice(err.message);}
    }finally{
      if(live()){
        $('paperStep').disabled = !account.remaining;
        $('paperSync').disabled = !account.remaining;
        $('paperCompare').disabled = !(curve.length > 1 && !account.switched && curve[0].signal_date);
        $('paperAuto').disabled = false;
        $('paperProgress').hidden = true;
        $('paperState').textContent = '';
      }
    }
  }
  $('paperStep').onclick=()=>sync(true);
  $('paperSync').onclick=()=>sync(false);

  const resultText = o => (o.status==='reduced'?'部分成交 · ':o.status==='unfilled'?'未成交 · ':'')+esc(reason[o.reason]||o.reason);
  async function book(i){
    const row = curve[i], seq = ++bookRequest;
    $('paperSnapshot').textContent = row.snapshot;
    $('positions').innerHTML = '<p>正在读取…</p>';
    $('orders').innerHTML = '';
    const s = await api(base+'session?day='+row.day);
    if(!live()||seq!==bookRequest) return;
    const b = s.book, held = Object.entries(b.positions);
    const value = held.reduce((sum,[,p])=>sum+p.value, 0);
    $('balance').innerHTML = [['总资产',b.equity],['持仓市值',value],['现金',b.cash]]
      .map(([label,v])=>`<div><small>${label}（元）</small><b>${money(v)}</b></div>`).join('');
    $('positions').innerHTML = `<div class="row"><h3>收盘持仓 <span class="pill">${held.length} 只</span></h3>
      <button class="subtle" id="jumpOrders">交易记录 ${b.orders.length} 笔 ↓</button></div>
      <div class="records">${held.length ? table(['证券','股数','估值价','市值','占比'], held.map(([code,p])=>[
        esc(code)+(p.stale?'<small> 沿用上次估值</small>':''), num(p.shares), money(p.price), money(p.value), weight(p.value/b.equity)]),'')
        : '<div class="empty">当日收盘空仓</div>'}</div>`;
    $('jumpOrders').onclick = () => $('orders').scrollIntoView({block:'start'});
    $('orders').innerHTML = `<div class="row"><h3>交易记录 <span class="pill">${b.orders.length} 笔</span></h3>${
      s.signal ? `<small>${s.cancelled?'已取消信号 ':'收盘产生信号 '}${esc(s.signal.signal_date)}</small>` : ''}</div><small>${esc(row.day)}</small>
      <div class="records">${b.orders.length ? table(['证券','方向','委托股数','成交股数','成交价','成交金额','费用','执行结果'],
        b.orders.map(o=>[esc(o.instrument), o.side==='BUY'?'<b class="up">买入</b>':'<b class="down">卖出</b>',
        num(o.requested_shares), num(o.filled_shares), money(o.price_cny), money(o.value), money(o.cost),
        `<span class="${o.status==='unfilled'?'error':''}">${resultText(o)}</span>`]),'') : '<div class="empty">当日没有委托</div>'}
      ${b.actions.length ? `<h3 class="title">推算的分红送转</h3>${table(['证券','原持股','现持股','分红','零股折现'],
        b.actions.map(a=>[esc(a.instrument),num(a.shares_before),num(a.shares_after),money(a.dividend_cash),money(a.lieu_cash)]),'')}` : ''}</div>`;
  }

  function selectDay(i, moveChart=true){
    if(i < 0 || i >= curve.length) return;
    dayIndex = i;
    const label = dates[i];
    $('date').setAttribute('aria-label', label+'，打开交易日历');
    $('dayLabel').textContent = label;
    $('prevDay').disabled = i === 0;
    $('nextDay').disabled = i === curve.length-1;
    if(moveChart && $('timeline')){
      $('timeline').value = i;
      $('timeline').dispatchEvent(new Event('input'));
    }
    book(i).catch(err=>{ if(live()) notice(err.message); });
  }
  $('date').onclick = () => showCalendar(dates, curve.map(c=>({positions:0, orders:0})), dayIndex, selectDay,
    '灰色日期不可选');
  $('prevDay').onclick = () => selectDay(dayIndex-1);
  $('nextDay').onclick = () => selectDay(dayIndex+1);
  $('timeline').onchange = () => selectDay(Math.max(0, +$('timeline').value), false);
  $('graph').onpointerup = e => {
    if(e.target.closest?.('[data-signal]')) return;
    selectDay(Math.max(0, +$('timeline').value), false);
  };
  $('logCalendar').addEventListener('click', e => {
    const btn = e.target.closest('[data-day]');
    const i = btn ? dates.indexOf(btn.dataset.day) : -1;
    if(i >= 0) selectDay(i);
  });
  selectDay(curve.length-1);
}
