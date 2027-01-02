'use strict';

async function paperPage(current, mode, id){
  const live = () => current === version;
  const home = '<a href="#paper">← 模拟盘</a>';
  const amount = value => '¥' + money(value);
  const table = (titles, rows, empty) => rows.length ? `<div class="scroll"><table>
    <thead><tr>${titles.map(t=>`<th>${t}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(r=>`<tr>${r.map((v,i)=>`<td data-label="${esc(String(titles[i]).replace(/<[^>]*>/g,''))}">${v}</td>`).join('')}</tr>`).join('')}</tbody>
    </table></div>` : `<p class="empty">${empty}</p>`;
  const metric = (title, value, extra='') => `<div><small>${title}</small><strong>${value}</strong><small>${extra}</small></div>`;
  const weight = v => v == null ? '—' : (v * 100).toFixed(2) + '%';
  const detailMode = mode && mode !== 'new';
  if (detailMode && !/^[1-9]\d*$/.test(mode)) throw Error('找不到模拟账户');
  const accountPath = detailMode ? 'paper/accounts/' + mode : null;
  let [desk, riskPresets, initialHistory, initialDetail] = await Promise.all([
    api('paper'),
    mode ? api('risk') : null,
    accountPath ? api(accountPath + '/history') : null,
    accountPath ? api(accountPath) : null,
  ]);
  if(!live()) return;
  const trackById = key => desk.tracks.find(t=>t.id===Number(key));
  const formatStrategy = (m, multi, definitions) => {
    const model = definitions?.[m.name] ?? opts.models[m.name];
    const title = model?.title || m.name;
    const paramText = Object.entries(m.params || {}).map(([k, v]) => {
      const label = model?.parameters?.[k]?.title || k;
      return `${label} ${v}`;
    }).join(' · ');
    const parts = [
      multi ? `${title}（${money(m.weight * 100)}%）` : title,
      `选 ${m.count} 只`,
      ...(paramText ? [paramText] : []),
    ];
    return parts.map(esc).join(' · ');
  };
  const summary = spec => {
    const p = spec.portfolio;
    const multi = spec.strategies.length > 1;
    const models = spec.strategies.map(m => formatStrategy(m, multi, spec.definitions)).join(' ＋ ');
    return `${esc(opts.universes[p.universe]||p.universe)} · 仓位 ${money(p.exposure*100)}% · 每 ${p.interval} 个交易日调仓${p.allocation?' · '+esc(allocationLabel(p.allocation))+' · 基础权重':''}<br>${models}`;
  };
  const trackLabel = t => esc(t.name);
  const send = (action, values) => api('paper',{action,...values,...(action==='auto'||action==='bind'||action==='risk'?{}:{snapshot:desk.snapshot})});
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
    page.innerHTML = `<section class="hero">
      <div class="row">
        <div>
          <h1>模拟盘</h1>
          <p>行情截至 ${esc(desk.latest||"—")} · 仅做本地模拟，无真实资金交易</p>
        </div>
        <a class="btn primary" href="#paper/new">＋ 新建模拟账户</a>
      </div>
    </section>
      ${desk.tracks.length ? '' : `<section><div class="row"><p>还没有每日选股信号记录。模拟账户需要绑定一条信号记录。</p>
        <a class="btn" href="#signals">去每日选股</a></div></section>`}
      <section><div class="row"><h2>模拟账户</h2><span class="pill">${desk.accounts.length} 个账户</span></div>
      ${desk.accounts.length ? `<div class="paperAccounts">${desk.accounts.map(a=>`<div class="swipe" data-account="${esc(a.id)}">
        <button class="removeCase" data-paper-delete="${esc(a.id)}" tabindex="-1" aria-hidden="true">删除</button>
        <div class="swipeSurface">
          <a class="caseLink paperAccountLink" href="#paper/${encodeURIComponent(a.id)}"><div class="caseTitle"><h3>${esc(a.name)}</h3>
            ${a.monitor?`<small><span class="pill ${a.monitor.pending||a.monitor.error?'failed':''}">策略跟踪 · ${a.monitor.pending} 条待复核${a.monitor.error?' · 核对失败':''}</span></small>`:''}
            <small>绑定 <span>${esc(a.track_name)}</span> · <span class="nw">已结算至 ${esc(a.day)}</span></small>
            <small><span class="nw">待执行 ${a.has_pending ? esc(a.pending || '待交易日历更新') : '—'}</span> ·
            <span class="nw">下一信号日 ${esc(a.next_signal || (a.until_signal ? `还需 ${a.until_signal} 个交易日` : '待日历更新'))}</span></small></div>
            <div class="caseReturn"><small>累计收益</small><strong>${colored(a.net_return)}</strong><small>资产 ${money(a.equity)}</small></div>
            <span aria-hidden="true">›</span></a>
          <div class="caseTools"><small>${progress(a)}</small>
            <button class="subtle caseMore" aria-label="${esc(a.name)} 删除账户" data-paper-more="${esc(a.id)}">•••</button></div>
        </div></div>`).join('')}</div>`
        : '<p class="empty">还没有模拟账户。点击「新建模拟账户」，选择一条信号记录即可开始。</p>'}</section>`;
    const dialog = $('caseOptions');
    dispose = () => { page.onclick = null; };
    page.onclick = e => {
      const b = e.target.closest('[data-paper-more],[data-paper-delete]');
      if (!b) return;
      const key = Number(b.dataset.paperMore ?? b.dataset.paperDelete);
      const account = desk.accounts.find(a => a.id === key);
      if (!account) return;
      dialog.innerHTML = `<h2 id="optionTitle">删除模拟账户「${esc(account.name)}」？</h2>
        <p>绑定信号记录：${esc(account.track_name)}</p>
        <p class="deleteInfo">该账户的每日账本、净值曲线、操作日志和绑定历史、跟踪预警与复核结论将一并删除，绑定的信号记录会保留。删除后无法恢复。</p>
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
      <label>账户风控<select name="account_risk">${riskSelectHtml('account',null,riskPresets,{inheritOption:true})}</select></label></div>
      <div id="paperTrackSummary" class="list"></div>
      <label class="check"><input name="auto" type="checkbox">自动运行（开启后先追平至最新，之后每晚 00:00 检查行情更新，并同步更新绑定信号）</label>
      <p>开户默认从空仓开始；若选择过去的日期，会按历史行情回放至最新。可在账户详情页随时切换收益对比基准。</p>
      <button type="submit" class="primary submit">创建账户</button></form></section>`;
    const form = $('paperCreate');
    const select = form.elements.track_id;
    const dayInput = form.elements.day;
    let previewSeq = 0;
    const renderSummary = (t, preview, loading = false) => {
      if (!t) { $('paperTrackSummary').innerHTML = ''; return; }
      const multi = t.strategies.length > 1;
      const strategiesHtml = t.strategies.map(m => `<div>${formatStrategy(m, multi, t.definitions)}</div>`).join('');
      let firstSignalHtml = '推算中…';
      let firstExecHtml = '推算中…';
      if (!loading) {
        if (!preview) {
          firstSignalHtml = '—';
          firstExecHtml = '—';
        } else if (preview.warning) {
          firstSignalHtml = `<span class="sig-note-warn">${esc(preview.warning)}</span>`;
          firstExecHtml = '—';
        } else {
          const notes = [];
          if (preview.wait_days === 0) notes.push('开户当日收盘出信号');
          else if (preview.before_track_start) notes.push(`早于信号开始日，此前空仓，还需 ${preview.wait_days} 个交易日`);
          else notes.push(`距开户还需 ${preview.wait_days} 个交易日`);
          if (preview.beyond_latest) notes.push(`晚于当前最新行情日（${preview.latest}）`);
          firstSignalHtml = `${esc(preview.first_signal)}${preview.signal_estimated ? '（按工作日估算）' : ''}<small>${esc(notes.join(' · '))}</small>`;
          firstExecHtml = `${esc(preview.first_execution)}${preview.execution_estimated ? '（按工作日估算）' : ''}<small>下一交易日开盘模拟成交</small>`;
        }
      }
      $('paperTrackSummary').innerHTML = `<dl class="signal-source paper-create-summary">
        <div><dt>信号开始日</dt><dd>${esc(t.start)}</dd></div>
        <div><dt>股票池与仓位</dt><dd>${esc(opts.universes[t.universe] || t.universe)} · 仓位 ${money(t.exposure * 100)}%</dd></div>
        <div><dt>调仓周期</dt><dd>每 ${t.interval} 个交易日</dd></div>
        <div><dt>第一个信号日</dt><dd>${firstSignalHtml}</dd></div>
        <div><dt>首个调仓日</dt><dd>${firstExecHtml}</dd></div>
        <div class="paper-summary-full"><dt>策略与参数</dt><dd>${t.allocation ? `<div>${esc(allocationLabel(t.allocation))} · 基础权重</div>` : ''}${strategiesHtml}</dd></div>
        ${t.signal_risk ? `<div class="paper-summary-full"><dt>信号风控</dt><dd>${esc(riskSummaryText(t.signal_risk))}</dd></div>` : ''}
      </dl>`;
    };
    const refreshPreview = async () => {
      const t = trackById(select.value);
      const day = dayInput.value;
      const seq = ++previewSeq;
      if (!t || !/^\d{4}-\d{2}-\d{2}$/.test(day)) {
        renderSummary(t, day ? {warning: '请选择有效的开始日期'} : null, false);
        return;
      }
      renderSummary(t, null, true);
      try {
        const preview = await api(`paper/preview?track_id=${encodeURIComponent(t.id)}&start=${encodeURIComponent(day)}`);
        if (!live() || seq !== previewSeq) return;
        renderSummary(t, preview, false);
      } catch (err) {
        if (!live() || seq !== previewSeq) return;
        renderSummary(t, {warning: err.message}, false);
      }
    };
    select.onchange = refreshPreview;
    dayInput.oninput = refreshPreview;
    dayInput.onchange = refreshPreview;
    refreshPreview();
    form.onsubmit = e => {
      e.preventDefault();
      const values = Object.fromEntries(new FormData(form));
      perform(form.querySelector('button'), async () => {
        const riskVal = values.account_risk;
        const account_risk = riskVal === '__inherit__' ? 'inherit' : (riskVal ? {preset_id: Number(riskVal)} : null);
        const result = await send('open', {name:values.name, track_id:Number(values.track_id), start:values.day,
          cash:Number(values.cash), auto:!!values.auto, account_risk});
        if(live()) location.hash = 'paper/' + result.id;
      });
    };
    return;
  }

  let account = desk.accounts.find(a=>a.id===Number(mode));
  if(!account) throw Error('找不到模拟账户');
  const key = account.id;
  const base = accountPath + '/';
  let {curve,stats,benchmark_error} = initialHistory;
  let {logs, bindings: bound, backtest, monitor} = initialDetail;
  if(curve.at(-1).day !== account.day) return navigate();
  const benchmark = esc(desk.benchmarks[account.benchmark]);
  const others = desk.tracks.filter(t=>t.id!==account.track_id);
  const due = account.has_pending ? esc(account.pending || '待交易日历更新') : '无待执行信号';
  const until = account.until_signal == null ? '' : `还需 ${account.until_signal} 个交易日`;
  const backtestLink = reference => reference?.available
    ? reference.kind === 'batch' ? '#batch/' + encodeURIComponent(reference.run_id)
      : reference.kind === 'periods' ? '#periods/' + encodeURIComponent(reference.run_id)
        : '#case/' + encodeURIComponent(reference.run_id) + '/' + encodeURIComponent(reference.case_key)
    : '';
  const combination=bound[0]?.spec?.source?.kind==='combination';
  const sourceButton = () => combination&&monitor
    ? `<a class="btn" href="#combinations/${esc(monitor.job)}">查看组合研究</a>`
    : monitor
    ? `<a class="btn" href="#factor/screen/${esc(monitor.job)}">查看筛选方案</a>`
    : backtest?.available ? `<a class="btn" href="${backtestLink(backtest)}">查看回测记录</a>`
      : '<button class="btn" disabled>回测记录已删除</button>';
  page.innerHTML = `${home}
    <section class="hero paper-hero">
      <div class="row"><div><h1>${esc(account.name)}</h1>
        <p>绑定信号记录：<a href="#signals/${account.track_id}">${esc(account.track_name)}</a>${account.switched?' · 曾切换过信号记录':''}</p></div>
        <span id="paperAsOf" class="pill">截至 ${esc(account.day)}</span></div>
      <p>${summary(bound.at(-1).spec)}<br>账户风控：<span id="paperRiskSummary">${esc(account.account_risk_summary || '无')}</span></p>
      <div id="paperMetrics" class="metrics">
        ${metric('账户总资产',amount(account.equity),'现金 '+amount(account.cash))}
        ${metric('累计收益',pct(stats.net_return),'盈亏 '+amount(stats.pnl))}
        ${metric(benchmark,pct(stats.benchmark_return),'超额 '+pct(stats.excess_return))}
        ${metric('最大回撤',pct(stats.max_drawdown),'费用 '+amount(stats.fees))}
      </div>
      <div class="paperActions">
        <button id="paperStep" ${account.remaining?'':'disabled'}>推进到下一调仓日</button>
        <button id="paperSync" class="primary" ${account.remaining?'':'disabled'}>同步到最新</button>
        <span id="paperBacktestSlot">${sourceButton()}</span>
        <label class="check"><input type="checkbox" id="paperAuto" ${account.auto?'checked':''}>自动运行</label>
      </div>
      ${monitor ? '<p>候选跟踪已锁定因子、交易参数和风控。</p>' : `<details class="list"><summary>调整账户风控</summary>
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
      </details>`}
    </section>
    ${monitor ? '<section id="strategyMonitor"></section>' : ''}
    <section><div class="row"><h2>运行状态</h2><small>自动运行每晚 00:00 检查行情</small></div>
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
      </div>
      <progress id="paperProgress" hidden></progress><small id="paperState" role="status"></small>
    </section>
    <section><div class="chart-title"><h2>收益走势</h2><div class="tools">
      <div id="tabs"><button data-mode="nav" aria-pressed="true">累计收益</button><button data-mode="dd" aria-pressed="false">回撤</button></div></div></div>
      <div class="benchmarkBar">
        <label>对比基准<select id="benchmark">${choices(desk.benchmarks, account.benchmark)}</select></label>
        <div id="relative" aria-live="polite"></div>
        <p id="benchmarkError" class="error" role="alert" hidden></p>
      </div>
      <p>以开始日期为 1。橙色圆点表示当日收盘产生了信号，移动时间轴查看当日信号列表。</p>
      <p id="fallback">正在读取曲线…</p><div id="live" hidden><div id="legend"></div>
      <svg id="graph" role="img" aria-label="累计收益曲线"></svg><input type="range" min="-1" step="1" id="timeline" aria-label="选择期初或交易日">
      <div class="row"><span id="stamp"></span><small>拖动查看 · 虚线为基准 · 圆点为信号</small></div></div></section>
    <div id="accountTabs" role="group" aria-label="账户分析">
      <button data-view="daily" aria-pressed="true">每日账户</button>
      <button data-view="analysis" aria-pressed="false">个股盈亏</button>
      <button data-view="logs" aria-pressed="false">操作日志</button>
    </div>
    <section id="analysis" hidden></section>
    <section id="logsPanel" hidden></section>
    <dialog id="paperLogDialog" aria-labelledby="paperLogTitle"></dialog>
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
    <details id="paperSignalSection" class="paperSignalDetails">
      <summary id="paperSignalSummary">信号详情</summary>
      <div id="paperSignal" class="list"></div>
    </details>
    </section>`;

  function renderMonitor() {
    const panel = $('strategyMonitor');
    if (!panel || !monitor) return;
    const drafts = new Map(Array.from(panel.querySelectorAll('form[data-review]'),
      form => [form.dataset.review, form.elements.conclusion.value]));
    const sections = new Map(Array.from(panel.querySelectorAll('details[data-section]'),
      section => [section.dataset.section, section.open]));
    const historySelector = '[data-section="history"] .scroll';
    const {scrollLeft, scrollTop} = panel.querySelector(historySelector) ?? {};
    const {rules, alerts, observations, pending} = monitor;
    const last = observations[0];
    const spec = bound[0].spec, source = spec.source;
    const records = spec.strategies.map(s=>spec.definitions[s.name]);
    const labels = {excess:'超额收益', drawdown:'最大回撤', execution:'成交偏差', fees:'费用偏差'};
    const display = (key, value) => value == null ? '—' :
      ['excess', 'drawdown'].includes(key) ? pct(value) : amount(value);
    const ready = last?.days === rules.window;
    const navGap = v => pct(v != null && Math.abs(v) < 1e-12 ? 0 : v);
    const dailyLink = day => `<button class="subtle" data-settlement="${esc(day)}">${esc(day)} ↗</button>`;
    const reviewCard = a => `<article class="monitorAlert list" id="alert-${a.id}">
      <div class="row"><div class="tools">
        <span class="pill ${a.reviewed?'cancelled':'failed'}">${a.category==='performance'?'策略表现':'执行偏差'}</span>
        <b>${labels[a.metric]} ${display(a.metric,a.value)}</b>
        <small>阈值 ${display(a.metric,a.threshold)}</small></div>
        <small>${a.reviewed?'已复核':'待复核'}</small></div>
      <div class="tools"><small>${esc(a.start)} 收盘至</small>${dailyLink(a.day)}
        <small>快照 ${esc(a.snapshot)}${a.day<=account.opened_on?' · 历史回放':''}</small></div>
      ${a.reviewed ? `<p><b>复核结论</b>　${esc(a.conclusion)} · ${esc(new Date(a.reviewed).toLocaleString('zh-CN'))}</p>` :
        `<form class="tools" data-review="${esc(a.id)}"><input name="conclusion" maxlength="500" required
          aria-label="${esc(a.day)} ${labels[a.metric]}复核结论" placeholder="记录原因与复核结论"><button>保存复核</button></form>`}
    </article>`;
    panel.innerHTML = `<div class="row">
      <div class="tools"><h2>策略跟踪</h2><span class="pill ${pending?'failed':''}">${pending ? pending+' 条待复核' : ready?'暂无待复核预警':'观察中'}</span></div>
      <button id="monitorCompare" ${last?'':'disabled'}>同区间重跑核对</button></div>
      <p>${last ? esc(last.start)+' 收盘至 '+esc(last.day) : '尚未推进'} · 已观察 ${last?.days||0} / ${rules.window} 个交易日 · 基准 ${benchmark}
      ${ready?'':' · 满观察期后才触发预警'}</p>
      <div class="monitorMetrics">${Object.entries(labels).map(([k,title]) =>
        metric(title, display(k,last?.[k]), '阈值 '+display(k,['excess','drawdown'].includes(k)?-rules[k]:rules[k]))).join('')}</div>
      ${monitor.error?`<p class="hint" role="alert">核对失败，成交和费用未更新。请重试。 ${esc(monitor.error)}</p>`:''}
      ${last?.comparison_snapshot?`<p>对照快照 ${esc(last.comparison_snapshot)} · 自开户起净值差 ${navGap(last.gap)}
        ${last.comparison_snapshot!==desk.snapshot?' · 行情已更新，可重新核对':''}</p>`:last?'<p>尚未完成成交和费用核对</p>':''}
      <details class="list" data-section="settings"><summary>锁定方案与预警口径</summary>
        <p>${combination?`<a href="#combinations/${esc(monitor.job)}">${esc(source.label)}</a>`:
          `<a href="#factor/candidates/${encodeURIComponent(monitor.candidate_id)}">候选 #${esc(monitor.candidate_id)}</a> ·
          <a href="#factor/screen/${esc(monitor.job)}">${esc(source.label)}</a>`}
          · ${source.holdout?'样本外通过':'仅样本内通过'} · 研究快照 ${esc(source.snapshot)}</p>
        ${records.map(record=>`<p>${esc(record.title)} · ${esc(record.key)} · 版本 ${esc(record.updated)}<br><code>${esc(record.expression)}</code></p>`).join('')}
        <p>信号风控 · ${esc(riskSummaryText(spec.signal_risk))}<br>账户风控 · ${esc(riskSummaryText(spec.account_risk))}</p>
        <p>${Object.entries(spec.trading).map(([k,v])=>esc(costNames[k]||k)+' '+esc(v)).join(' · ')}</p>
        <p>超额收益为观察期内账户收益减基准收益。最大回撤从期初收盘开始计算。成交偏差按日、股票和买卖方向累加成交金额的绝对差，费用偏差累加每日总费用的绝对差。行情修订也可能引起执行偏差。</p>
        <p>预警保留首次触发时的数值和快照。人工复核只记录结论，账户按原配置运行。</p>
      </details>
      <details class="list" data-section="history"><summary>逐日指标 · ${observations.length} 日</summary>
      ${table(['账户明细','期初收盘','观察日数','超额收益','最大回撤','成交偏差','费用偏差','净值差'],
        observations.map(o=>[dailyLink(o.day),esc(o.start),o.days,pct(o.excess),pct(o.drawdown),
          display('execution',o.execution),display('fees',o.fees),navGap(o.gap)]),'推进后将显示每日记录')}</details>
      ${pending?`<details class="list" data-section="pending" open><summary>待复核 · ${pending}</summary>
        ${alerts.filter(a=>!a.reviewed).map(reviewCard).join('')}</details>`:''}
      ${alerts.length>pending?`<details class="list" data-section="reviewed"><summary>已复核 · ${alerts.length-pending}</summary>
        ${alerts.filter(a=>a.reviewed).map(reviewCard).join('')}</details>`:''}`;
    for (const form of panel.querySelectorAll('form[data-review]')) {
      form.elements.conclusion.value = drafts.get(form.dataset.review) ?? '';
    }
    for (const section of panel.querySelectorAll('details[data-section]')) {
      section.open = sections.get(section.dataset.section) ?? section.open;
    }
    if (scrollLeft || scrollTop) panel.querySelector(historySelector)?.scrollTo(scrollLeft, scrollTop);
    $('monitorCompare').onclick = e => perform(e.currentTarget, async () => {
      await send('compare', {key});
      if (live()) await refreshAccountView();
    });
    panel.onclick = e => {
      const b = e.target.closest('[data-settlement]');
      if (!b) return;
      $('accountTabs').querySelector('[data-view="daily"]').click();
      selectDay(dates.indexOf(b.dataset.settlement));
      $('daily').scrollIntoView({block:'start'});
    };
    panel.onsubmit = e => {
      e.preventDefault();
      const form = e.target;
      perform(form.querySelector('button'), async () => {
        await api('paper', {action:'review', key, alert:Number(form.dataset.review),
          conclusion:form.elements.conclusion.value.trim()});
        const detail = await api('paper/accounts/'+key);
        if (live()) {
          monitor = detail.monitor;
          renderMonitor();
        }
      });
    };
  }
  renderMonitor();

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
  const riskForm = $('paperRiskForm');
  if(riskForm) riskForm.onsubmit = e => {
    e.preventDefault();
    const val = riskForm.elements.account_risk.value;
    if (val === '__snapshot__') return;
    const account_risk = val ? {preset_id: Number(val)} : null;
    perform(riskForm.querySelector('button'), async () => {
      await send('risk', {key, account_risk});
      if(live()) await navigate();
    });
  };
  const logText = entry => {
    const detail = entry.detail || {};
    if (entry.kind === '开户') return `初始资金 ${amount(detail.initial)} · 基准 ${esc(desk.benchmarks[detail.benchmark] || detail.benchmark || '—')}`;
    if (entry.kind === '调仓') return `${detail.orders?.length || 0} 笔委托 · 费用 ${amount(detail.fee)} · 收盘资产 ${amount(detail.equity)}`;
    if (entry.kind === '风控') return `${detail.events?.length || 0} 次风控触发 · 收盘资产 ${amount(detail.equity)}`;
    if (entry.kind === '分红送转') return `${detail.actions?.length || 0} 个标的发生分红送转 · 现金 ${amount(detail.cash)}`;
    if (entry.kind === '切换信号') return `${esc(detail.old_track_name || '原信号')} → ${esc(detail.track_name || '新信号')}`;
    if (entry.kind === '切换风控') return `${esc(detail.old_risk || '无')} → ${esc(detail.new_risk || '无')}`;
    return '';
  };
  const logDetail = entry => {
    const detail = entry.detail || {};
    if (entry.kind === '调仓' && detail.orders?.length) {
      return table(['证券','方向','委托股数','成交股数','剩余股数','成交价','成交金额','费用','执行结果'],
        detail.orders.map(order => [
          esc(order.instrument), order.side === 'BUY' ? '<b class="up">买入</b>' : '<b class="down">卖出</b>',
          num(order.requested_shares), num(order.filled_shares), num(order.remaining_shares),
          money(order.price_cny), money(order.value), money(order.cost),
          `<span class="${order.status === 'unfilled' ? 'error' : ''}">${order.status === 'filled' ? '已成交' : order.status === 'reduced' ? '部分成交' : '未成交 · '+esc(reason[order.reason] || order.reason || '未成交')}</span>`
        ]), '本次没有委托');
    }
    if (entry.kind === '风控' && detail.events?.length) {
      return table(['规则','标的','动作','说明'], detail.events.map(event => [
        esc(event.rule_label || event.rule), esc(event.instrument || '组合'), esc(event.action), esc(event.detail)
      ]), '没有风控详情');
    }
    if (entry.kind === '分红送转' && detail.actions?.length) {
      return table(['证券','原持股','现持股','分红','零股折现'], detail.actions.map(action => [
        esc(action.instrument), num(action.shares_before), num(action.shares_after),
        money(action.dividend_cash), money(action.lieu_cash)
      ]), '没有分红送转详情');
    }
    return '';
  };
  const renderLogs = () => {
    $('logsPanel').innerHTML = `<div class="row"><h2>操作日志</h2><small>${logs.length} 个有操作的交易日</small></div>
      ${logs.length ? logs.slice().reverse().map(day => `<div class="paperLogDay">
        <div class="row"><b>${esc(day.day)}</b><span class="pill">${day.kinds.map(esc).join(' · ')}</span></div>
        ${day.entries.map(entry => `<button class="paperLogEntry" data-log="${esc(entry.id)}"><span><strong>${esc(entry.kind)}</strong><small>${esc(new Date(entry.created).toLocaleString('zh-CN'))}</small></span><span aria-hidden="true">查看详情　›</span></button>`).join('')}
      </div>`).join('') : '<p class="empty">还没有操作日志。</p>'}
      <h3 class="title">信号记录变更</h3>
      ${bound.length ? table(['生效于（结算日之后）','信号记录','切换时间'], bound.map((b,i)=>[
        i ? esc(b.day) : '开户', esc(b.track_name), esc(new Date(b.created).toLocaleString('zh-CN'))]),'') : '<p class="empty">没有绑定记录。</p>'}`;
  };
  renderLogs();
  $('logsPanel').onclick = event => {
    const button = event.target.closest('[data-log]');
    if (!button) return;
    const entry = logs.flatMap(day => day.entries).find(item => String(item.id) === button.dataset.log);
    if (!entry) return;
    const dialog = $('paperLogDialog');
    dialog.innerHTML = `<div class="row"><h2 id="paperLogTitle">${esc(entry.kind)} · ${esc(entry.day)}</h2><button class="subtle" id="closePaperLog">关闭</button></div>
      <p>${esc(new Date(entry.created).toLocaleString('zh-CN'))}</p>
      <p class="paperLogSummary">${logText(entry)}</p>
      ${logDetail(entry) || '<p class="empty">这条记录没有可展开的明细。</p>'}`;
    $('closePaperLog').onclick = () => dialog.close();
    dialog.showModal();
  };
  const accountTabs = $('accountTabs').querySelectorAll('button');
  let stockAnalysisLoaded = false;
  for (const tab of accountTabs) tab.onclick = async () => {
    const view = tab.dataset.view;
    const panels = {daily:$('daily'), analysis:$('analysis'), logs:$('logsPanel')};
    for (const panel of Object.values(panels)) panel.hidden = panel !== panels[view];
    for (const button of accountTabs) button.setAttribute('aria-pressed', button === tab);
    if (view !== 'analysis' || stockAnalysisLoaded) return;
    const box = $('analysis');
    box.innerHTML = '<p>正在读取个股盈亏…</p>';
    try {
      const data = await api(base + 'stocks');
      if (!live() || !box.isConnected) return;
      renderStockAnalysis(data, box, async code => {
        const dialog = $('stockDialog'), body = $('stockBody');
        $('stockCode').textContent = code;
        body.textContent = '正在读取个股流水…';
        dialog.showModal();
        dialog.scrollTop = 0;
        try {
          const detail = await api(base + 'stocks/' + encodeURIComponent(code));
          if (dialog.open && body.isConnected && $('stockCode').textContent === code) renderStockDetail(detail, body);
        } catch (error) {
          if (dialog.open) body.textContent = error.message;
        }
      });
      stockAnalysisLoaded = true;
    } catch (error) {
      box.innerHTML = `<p class="error">${esc(error.message)}</p>`;
    }
  };

  let dates = curve.map(c=>c.day);
  let signalDays = curve.map((c,i)=>c.signal?i:-1).filter(i=>i>=0);
  let benchCode = account.benchmark, benchNav = curve.map(c=>c.benchmark_nav);
  let removeChart = null, cursor = null, dayIndex = curve.length-1, bookRequest = 0, shownIndex = null;
  let bookTimer = null, syncingTimeline = false, draggingGraph = false;
  const sessionCache = new Map();
  const req = typeof createRequestScope === 'function' ? createRequestScope() : null;
  const previousDispose = dispose;
  const finishGraphDrag = () => {
    if (!draggingGraph) return;
    draggingGraph = false;
    if (live() && $('timeline')) selectDay(Math.max(0, +$('timeline').value), false);
  };
  window.addEventListener('pointerup', finishGraphDrag);
  window.addEventListener('pointercancel', finishGraphDrag);
  dispose = () => {
    previousDispose?.();
    req?.abortAll();
    observer.disconnect();
    removeChart?.();
    clearTimeout(bookTimer);
    window.removeEventListener('pointerup', finishGraphDrag);
    window.removeEventListener('pointercancel', finishGraphDrag);
  };

  function drawChart(){
    const keep = cursor ?? $('timeline')?.value ?? null;
    removeChart?.();
    $('legend').replaceChildren();
    const lines = [{name:'模拟账户', nav:curve.map(c=>c.nav)}];
    if(benchmark_error){
      $('benchmarkError').hidden = false;
      $('benchmarkError').textContent = benchmark_error;
    }else lines.push({name:benchmarkName(benchCode), benchmark:true, nav:benchNav});
    for(const l of lines){ let high = 1; l.dd = l.nav.map(v=>v/(high=Math.max(high,v))-1); }
    const benchReturn = benchNav.at(-1) - 1, pp = (curve.at(-1).nav - benchNav.at(-1)) * 100;
    $('relative').innerHTML = benchmark_error ? '' : `<div><small>区间基准收益</small>${colored(benchReturn)}</div>
      <div><small>超额收益（百分点）</small><strong class="${pp>0?'up':'down'}">${pp>0?'+':''}${money(pp)}</strong></div>`;
    removeChart = mountChart({dates, lines, signals:signalDays, onInspect(index, event) {
      if (event.type === 'pointerdown') draggingGraph = true;
      if (draggingGraph) selectDay(Math.max(0, index), false, {debounce: true});
    }});
    shownIndex = null; // the curve may have changed, so rebuild the signal section
    followSignal();
    if(keep !== null){
      syncingTimeline = true;
      try { $('timeline').value = keep; $('timeline').dispatchEvent(new Event('input')); }
      finally { syncingTimeline = false; }
    }
    cursor = $('timeline').value;
  }

  function signalBody(i){
    const row = curve[i], sig = row?.signal;
    if(!sig) return '<p class="empty">无</p>';
    return `<div class="panel">
      <p>${esc(sig.track_name || '')} · 计划执行日 ${esc(sig.execution_date || '待日历更新')}${sig.execution_date_estimated?'（估算）':''}${
        sig.strategies?.length ? ' · ' + sig.strategies.map(m=>`${esc(m.name)} ${m.count} 只${sig.allocation?' · '+weight(m.weight):''}`).join(' ＋ ') : ''}${
        row.cancelled ? ' · <span class="error">该信号在切换信号记录后已取消，未执行</span>' : ''}</p>
      ${sig.allocation?allocationNote(sig):''}
      ${table(['排名','证券','目标权重','参考价','打分','状态'], (sig.targets||[]).map(t=>[
        t.rank ?? '—', esc(t.instrument), weight(t.target_weight), money(t.reference_price),
        t.score == null ? '—' : Number(t.score).toFixed(2), esc(t.status)]), '本次信号没有入选股票')}
      <button class="subtle" data-daily="${i}">查看 ${esc(sig.signal_date)} 每日账户</button></div>`;
  }

  function showSignal(i, open=false){
    i = Math.min(curve.length - 1, i);
    // The chart rewrites #stamp on every redraw and resize; skip rebuilding when the day is unchanged.
    if(i === shownIndex) return;
    shownIndex = i;
    const row = i < 0 ? null : curve[i], sig = row?.signal, count = (sig?.targets || []).length;
    $('paperSignalSummary').textContent = row ? `信号详情 · ${row.day}` + (sig ? `（${count} 只）` : '（无）') : '信号详情 · 期初（无）';
    const box = $('paperSignal');
    box.innerHTML = row ? signalBody(i) : '<p class="empty">无</p>';
    const daily = box.querySelector('[data-daily]');
    if(daily) daily.onclick = () => selectDay(i);
  }

  // Follow the chart cursor; the section stays visible and keeps its expanded/collapsed state.
  function followSignal(){
    showSignal(Number($('timeline').value));
  }
  $('timeline').addEventListener('input', followSignal);
  // mountChart writes the cursor date into #stamp on every hover, tap, drag and slider move.
  const observer = new MutationObserver(followSignal);
  observer.observe($('stamp'), {childList: true, characterData: true, subtree: true});

  drawChart();
  $('benchmark').onchange = async e => {
    const select = e.target, next = select.value, error = $('benchmarkError');
    error.hidden = true;
    select.disabled = true;
    try{
      const signal = req?.next('benchmark');
      const result = await (signal
        ? api(base + 'history?benchmark=' + encodeURIComponent(next), undefined, undefined, {signal})
        : api(base + 'history?benchmark=' + encodeURIComponent(next)));
      if(!live()) return;
      if(result.curve.length!==dates.length || result.curve.some((r,i)=>r.day!==dates[i]))throw Error('账户交易日已更新，请刷新');
      benchmark_error = null;
      benchNav = result.curve.map(c=>c.benchmark_nav);
      benchCode = next;
      drawChart();
    }catch(err){
      if(typeof isAbortError === 'function' && isAbortError(err)) return;
      if(!live()) return;
      error.hidden = false;
      error.textContent = err.message + ' 已保留原基准。';
      select.value = benchCode;
    }finally{ select.disabled = false; }
  };
  $('paperAuto').onchange=e=>{
    const input=e.target, enabled=input.checked;
    perform(input,async()=>{
      try{await send('auto',{key,enabled});if(live())await navigate();}
      catch(err){input.checked=!enabled;throw err;}
    });
  };

  async function refreshAccountView({automatic=false}={}){
    const selected = benchCode;
    const reqOpt = channel => {
      const signal = req?.next(channel);
      return signal ? {signal, ...(automatic ? {priority:'low'} : {})} : undefined;
    };
    const get = (path, channel) => {
      const opt = reqOpt(channel);
      return opt ? api(path, undefined, undefined, opt) : api(path);
    };
    let nextDesk, nextHistory, nextDetail, comparison;
    try {
      [nextDesk, nextHistory, nextDetail, comparison] = await Promise.all([
        get('paper', 'refresh-paper'),
        get(base+'history', 'refresh-history'),
        get(`paper/accounts/${key}`, 'refresh-detail'),
        selected === account.benchmark ? null : get(base+'history?benchmark='+encodeURIComponent(selected), 'refresh-bench')
      ]);
    } catch (err) {
      if (typeof isAbortError === 'function' && isAbortError(err)) return;
      throw err;
    }
    if (!live() || selected !== benchCode || $('benchmark').disabled) return;
    if (comparison && comparison.curve.at(-1)?.day !== nextHistory.curve.at(-1)?.day) return;
    // Don't interrupt input method composition or a review submission during catch-up.
    if (automatic && $('strategyMonitor')?.querySelector('[data-review] :focus, [data-review] button:disabled')) return;
    const updated = nextDesk.accounts.find(item => item.id === key);
    if(!updated || nextHistory.curve.at(-1).day !== updated.day){
      if (automatic && updated) return; // Read again next tick if settlement raced the requests.
      return navigate();
    }
    const keepDay = automatic && dayIndex < curve.length - 1;
    desk = nextDesk;
    Object.assign(account, updated);
    curve = nextHistory.curve;
    stats = nextHistory.stats;
    logs = nextDetail.logs;
    bound = nextDetail.bindings;
    backtest = nextDetail.backtest;
    dates = curve.map(row => row.day);
    signalDays = curve.map((row, i) => row.signal ? i : -1).filter(i => i >= 0);
    benchmark_error = (comparison || nextHistory).benchmark_error;
    $('benchmarkError').hidden = !benchmark_error;
    benchNav = (comparison?.curve || curve).map(row => row.benchmark_nav);
    if (!keepDay) dayIndex = curve.length - 1;
    cursor = String(dayIndex);

    $('paperAsOf').textContent = `截至 ${account.day}`;
    $('paperRiskSummary').textContent = account.account_risk_summary || '无';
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
    const upcomingOpen = Boolean($('paperUpcoming').querySelector?.('details')?.open);
    $('paperUpcoming').innerHTML = account.upcoming.length ? `<details class="list" data-details-key="paper-upcoming" ${upcomingOpen ? 'open' : ''}><summary>查看后续信号日期</summary>
      ${table(['收盘信号日','预计执行日'], account.upcoming.map(row => [esc(row.signal), esc(row.execution || '待日历更新')]), '')}</details>` : '';
    const autoError = $('paperAutoError');
    autoError.hidden = !account.error;
    autoError.textContent = account.error ? `自动推进暂停，${account.error}。检查行情后手动推进重试。` : '';
    $('paperMarketStatus').innerHTML = `<p>行情截至 ${esc(desk.latest || '—')} · ${!desk.latest ? '暂无行情' : account.remaining ? `待推进 ${account.remaining} 个交易日` : '已同步到最新快照'}<br>
      开户时快照截至 ${esc(account.opened_on)}，此前的模拟成交属于历史回放。</p>`;
    $('paperAuto').checked = account.auto;
    $('paperAuto').disabled = false;
    $('paperStep').disabled = !account.remaining;
    $('paperSync').disabled = !account.remaining;
    monitor = nextDetail.monitor;
    $('paperBacktestSlot').innerHTML = sourceButton();
    renderMonitor();
    renderLogs();
    stockAnalysisLoaded = false;
    if (!$('analysis').hidden) $('accountTabs').querySelector('[data-view="analysis"]').click();
    $('paperProgress').hidden = true;
    $('paperState').textContent = '';
    clearTimeout(bookTimer);
    sessionCache.clear();
    drawChart();
    selectDay(dayIndex);
    $('paperStep').onclick = () => sync(true);
    $('paperSync').onclick = () => sync(false);
  }

  async function sync(rebalance){
    const progress=$('paperProgress'), state=$('paperState');
    const controls=['paperStep','paperSync','paperAuto'].map($);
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
        $('paperAuto').disabled = false;
        $('paperProgress').hidden = true;
        $('paperState').textContent = '';
      }
    }
  }
  $('paperStep').onclick=()=>sync(true);
  $('paperSync').onclick=()=>sync(false);

  // When auto-run is enabled while behind latest data, the backend catches up immediately; refresh until caught up.
  if (account.auto && account.remaining > 0 && !account.error) {
    $('paperState').textContent = '已开启自动运行，后台正在追平至最新…';
    let polling = false;
    const autoTimer = setInterval(async () => {
      if (!live() || document.hidden || polling || !$('paperProgress').hidden) return;
      polling = true;
      try {
        await refreshAccountView({automatic:true});
        if (!live()) return;
        if (!account.auto || !account.remaining || account.error) clearInterval(autoTimer);
        else $('paperState').textContent = '已开启自动运行，后台正在追平至最新…';
      } catch {
        // Ignore transient poll errors while catching up.
      } finally {
        polling = false;
      }
    }, 3000);
    const prevDispose = dispose;
    dispose = () => { prevDispose?.(); clearInterval(autoTimer); };
  }

  const resultText = o => (o.status==='reduced'?'部分成交 · ':o.status==='unfilled'?'未成交 · ':'')+esc(reason[o.reason]||o.reason);
  function renderBook(row, s){
    $('paperSnapshot').textContent = row.snapshot;
    const b = s.book, held = Object.entries(b.positions);
    const value = held.reduce((sum,[,p])=>sum+p.value, 0);
    $('balance').innerHTML = [['总资产',b.equity],['持仓市值',value],['现金',b.cash]]
      .map(([label,v])=>`<div><small>${label}（元）</small><b>${money(v)}</b></div>`).join('');
    $('positions').innerHTML = `<div class="row"><h3>收盘持仓 <span class="pill">${held.length} 只</span></h3>
      <small>股数为实际持有数量，估值价为收盘估值，市值为股数乘估值价，占比按总资产计算</small></div>
      <div class="records">${held.length ? table(['证券','股数','估值价','市值','占比'], held.map(([code,p])=>[
        esc(code)+(p.stale?'<small> 沿用上次估值</small>':''), num(p.shares), money(p.price), money(p.value), weight(p.value/b.equity)]),'')
        : '<div class="empty">当日收盘空仓</div>'}</div>`;
    $('orders').innerHTML = `<div class="row"><h3>交易记录 <span class="pill">${b.orders.length} 笔</span></h3>${
      s.signal ? `<small>${s.cancelled?'已取消信号 ':'收盘产生信号 '}${esc(s.signal.signal_date)}</small>` : ''}</div><small>${esc(row.day)}</small>
      <div class="records">${b.orders.length ? table(['证券','方向','委托股数','成交股数','剩余股数','成交价','成交金额','费用','执行结果'],
        b.orders.map(o=>[esc(o.instrument), o.side==='BUY'?'<b class="up">买入</b>':'<b class="down">卖出</b>',
        num(o.requested_shares), num(o.filled_shares), num(b.positions[o.instrument]?.shares ?? 0), money(o.price_cny), money(o.value), money(o.cost),
        `<span class="${o.status==='unfilled'?'error':''}">${resultText(o)}</span>`]),'') : '<div class="empty">当日没有委托</div>'}
      ${b.actions.length ? `<h3 class="title">推算的分红送转</h3>${table(['证券','原持股','现持股','分红','零股折现'],
        b.actions.map(a=>[esc(a.instrument),num(a.shares_before),num(a.shares_after),money(a.dividend_cash),money(a.lieu_cash)]),'')}` : ''}
      ${b.risk_events?.length ? `<h3 class="title">风控触发记录</h3>${table(['规则','标的','动作','说明'],
        b.risk_events.map(ev=>[esc(ev.rule_label||ev.rule),esc(ev.instrument||'组合'),esc(ev.action),esc(ev.detail)]),'')}` : ''}</div>`;
  }
  async function book(i){
    const row = curve[i], seq = ++bookRequest;
    const cacheKey = `${row.day}@${row.snapshot}`;
    if(sessionCache.has(cacheKey)){
      req?.abort('book');
      renderBook(row, sessionCache.get(cacheKey));
      return;
    }
    $('paperSnapshot').textContent = row.snapshot;
    $('balance').replaceChildren();
    $('positions').innerHTML = '<p>正在读取…</p>';
    $('orders').replaceChildren();
    const signal = req?.next('book');
    const s = await (signal
      ? api(base+'session?day='+row.day, undefined, undefined, {signal})
      : api(base+'session?day='+row.day));
    if(!live()||seq!==bookRequest) return;
    sessionCache.set(cacheKey, s);
    renderBook(row, s);
  }

  function calendarDays(){
    const byDay = new Map(logs.map(item => [item.day, item]));
    return curve.map(c => {
      const hit = byDay.get(c.day);
      const orders = hit ? hit.entries.filter(e => e.kind === '调仓').reduce((n, e) => n + (e.detail.orders?.length || 0), 0) : 0;
      const events = hit ? hit.kinds.filter(k => k !== '开户') : [];
      const highlight = orders > 0 || events.length > 0;
      const detail = highlight
        ? `${c.day} · ${events.join('、')}${orders ? `（${orders} 笔委托）` : ''}`
        : `${c.day}，无调仓操作`;
      return {positions: 0, orders, highlight, detail};
    });
  }

  function selectDay(i, moveChart=true, {debounce=false}={}){
    if(i < 0 || i >= curve.length) return;
    dayIndex = i;
    const label = dates[i];
    $('date').setAttribute('aria-label', label+'，打开交易日历');
    $('dayLabel').textContent = label;
    $('prevDay').disabled = i === 0;
    $('nextDay').disabled = i === curve.length-1 && (!account.remaining || !account.tomorrow);
    if(moveChart && $('timeline')){
      syncingTimeline = true;
      try { $('timeline').value = i; $('timeline').dispatchEvent(new Event('input')); }
      finally { syncingTimeline = false; }
    }
    clearTimeout(bookTimer);
    const cacheKey = `${curve[i].day}@${curve[i].snapshot}`;
    if(debounce && !sessionCache.has(cacheKey)){
      bookTimer = setTimeout(() => {
        bookTimer = null;
        book(i).catch(err=>{
          if(typeof isAbortError === 'function' && isAbortError(err)) return;
          if(live()) notice(err.message);
        });
      }, 100);
      return;
    }
    book(i).catch(err=>{
      if(typeof isAbortError === 'function' && isAbortError(err)) return;
      if(live()) notice(err.message);
    });
  }
  $('date').onclick = () => showCalendar(dates, calendarDays(), dayIndex, selectDay,
    '高亮带点的日期有调仓或操作，灰色日期不可选');
  $('prevDay').onclick = () => selectDay(dayIndex-1);
  $('nextDay').onclick = async () => {
    if (dayIndex < curve.length - 1) {
      selectDay(dayIndex + 1);
      return;
    }
    if (!account.remaining || !account.tomorrow) return;
    const button = $('nextDay');
    button.disabled = true;
    button.textContent = '推进中…';
    try {
      await send('advance', {key, until: account.tomorrow});
      if (live()) await refreshAccountView();
    } catch (error) {
      if (live()) notice(error.message);
    } finally {
      if (live() && $('nextDay')) {
        $('nextDay').textContent = '下一日';
        $('nextDay').disabled = dayIndex === curve.length - 1 && (!account.remaining || !account.tomorrow);
      }
    }
  };
  $('timeline').addEventListener('input', () => {
    if(syncingTimeline) return;
    selectDay(Math.max(0, +$('timeline').value), false, {debounce: true});
  });
  $('timeline').addEventListener('change', () => {
    selectDay(Math.max(0, +$('timeline').value), false);
  });
  selectDay(curve.length-1);
  if (id && /^alert-\d+$/.test(id)) {
    const alert = $(id);
    if (alert) {
      alert.closest('details').open = true;
      alert.classList.add('focusedAlert');
      alert.scrollIntoView({block:'center'});
    } else notice('这条预警已不存在，请返回研究总览刷新。');
  }
}
