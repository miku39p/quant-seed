'use strict';

const signalRecordsApi = 'signals/records';
const signalTitle = record => record.name + '的信号';
const signalRecordLink = record => '#signals/' + record.id;
const signalSourceStatus = record =>
  ({deleted:'回测记录已删除', invalid:'来源回测不可用', changed:'来源回测方案已变化'}[record.status]);

function signalRecordCard(record){
  const status = signalSourceStatus(record);
  const name = esc(signalTitle(record));
  return `<div class="swipe signal-swipe" data-signal="${record.id}">
    <button type="button" class="removeCase" data-signal-delete="${record.id}" tabindex="-1" aria-hidden="true">删除</button>
    <div class="swipeSurface"><article class="signal-record${status ? ' inactive' : ''}">
    <a class="signal-record-link" id="signal-link-${record.id}" href="${signalRecordLink(record)}">
      <div><strong>${name}</strong><small>最近信号 ${esc(record.last.day)}</small></div>
      <span aria-hidden="true">›</span>
    </a>
    <div class="signal-record-actions">
      ${status ? `<small class="pill">${status}</small>` :
        `<small>下个信号日期 <time>${esc(record.next_date || '待更新交易日历')}</time></small>`}
      <button type="button" class="subtle caseMore" id="signal-menu-${record.id}" data-signal-delete="${record.id}"
        aria-label="${name} 更多操作" aria-haspopup="dialog">···</button>
    </div>
    ${record.error && !status ? `<p class="error" role="status">${esc(record.error)}</p>` : ''}
    </article></div>
  </div>`;
}

// Plan name, which already includes the sub-case; add the backtest time if two plans still share it.
function sourceLabel(source, sources){
  // The plan name already includes the sub-case; add the backtest time only when two plans still share it.
  return sources.filter(s => s.name === source.name).length < 2 ? source.name
    : `${source.name} · ${created(source.run_id)}`;
}

function sourceDetailLink(source){
  if (source.kind === 'batch') return '#batch/' + source.run_id;
  if (source.kind === 'periods') return '#periods/' + source.run_id;
  return '#case/' + source.run_id + '/' + source.case_key;
}

async function signalsPage(current, id, event){
  if (id) {
    const key = encodeURIComponent(id);
    const url = signalRecordsApi + '/' + key + (event ? '/events/' + encodeURIComponent(event) : '');
    const {track, signal, history, result, snapshot, latest, next_due: nextDue} = await api(url);
    if (current !== version) return;
    const status = signalSourceStatus(track);
    const canSync = !status && Boolean(latest) && track.pending_count > 0;
    // history is newest first: the next (later) signal is the previous entry, the previous (earlier) one the next entry.
    const at = history.findIndex(item => item.id === signal.id);
    const later = at > 0 ? history[at - 1] : null, earlier = at >= 0 && at < history.length - 1 ? history[at + 1] : null;
    const nextAttr = nextDue ? `data-generate="${esc(nextDue)}"` : later ? `data-event="${esc(later.id)}"` : 'disabled';
    page.innerHTML = `
      <a class="back" href="#signals">← 每日选股</a>
      <div class="row"><h1>${esc(signalTitle(track))}</h1>${status ? `<span class="pill">${status}</span>` : ''}</div>
      <div class="dayNav signalDayNav">
        <button type="button" id="signalPrev" ${earlier ? `data-event="${esc(earlier.id)}"` : 'disabled'}>上一个信号日</button>
        <button type="button" class="signalDayChoice" id="signalDateButton" aria-expanded="false"
          aria-controls="signalCalendarPanel" aria-label="${esc(signal.day)}，打开信号日历">${esc(signal.day)}<span class="signalDayCaret" aria-hidden="true">▾</span></button>
        <button type="button" id="signalNext" ${nextAttr}>下一个信号日</button>
        <button type="button" class="primary" id="signalSync" ${canSync ? '' : 'disabled'}>补齐到最新</button>
      </div>
      <progress id="signalProgress" hidden></progress><small id="signalState" role="status"></small>
      <p id="signalActionError" class="error" role="alert" ${track.error && !status ? '' : 'hidden'}>${track.error && !status ? esc(track.error) : ''}</p>
      <section class="signalCalendar" id="signalCalendarPanel" hidden><div class="row"><h2>信号日历</h2><div class="tools"><button type="button" id="signalMonthPrev">上月</button>
        <strong id="signalMonth"></strong><button type="button" id="signalMonthNext">下月</button></div></div>
        <div class="log-calendar" id="signalCalendar"></div></section>
      <div id="sigResult"></div>`;
    let busy = false;
    const actionError = $('signalActionError');
    const showActionError = (msg = '') => { actionError.textContent = msg; actionError.hidden = !msg; };
    const prevBtn = $('signalPrev'), nextBtn = $('signalNext'), syncBtn = $('signalSync');
    const setBusy = locked => {
      busy = locked;
      prevBtn.disabled = locked || !earlier;
      nextBtn.disabled = locked || (!nextDue && !later);
      syncBtn.disabled = locked || !canSync;
    };
    const runAdvance = async (single, targetDay = null) => {
      if (busy) return;
      const progress = $('signalProgress'), state = $('signalState');
      const total = single ? 1 : track.pending_count;
      let remaining = single ? 1 : track.pending_count, done = 0, lastEvent = null;
      showActionError();
      setBusy(true);
      progress.hidden = false;
      progress.max = Math.max(1, total);
      progress.value = 0;
      try {
        while (remaining > 0 && current === version) {
          state.textContent = single ? `正在生成 ${targetDay || '下一个'} 信号…` : `正在补齐信号，剩余 ${remaining} 个信号日…`;
          const payload = {action: 'advance', key: track.id, single, snapshot};
          if (targetDay) payload.day = targetDay;
          const res = await api(signalRecordsApi, payload);
          if (current !== version) return;
          done += res.generated || 0;
          remaining = res.remaining || 0;
          if (res.latest_event) lastEvent = res.latest_event;
          progress.value = single ? 1 : Math.min(total, total - remaining);
          if (single || !res.generated) break;
        }
        if (current !== version) return;
        const target = single && lastEvent ? signalRecordLink(track) + '/' + lastEvent.id : signalRecordLink(track);
        if (location.hash === target) await navigate();
        else location.hash = target;
      } catch (err) {
        if (current !== version) return;
        if (done > 0) {
          await navigate();
          notice(err.message);
        } else {
          showActionError(err.message);
          progress.hidden = true;
          state.textContent = '';
          setBusy(false);
        }
      }
    };
    prevBtn.onclick = () => { if (!busy && prevBtn.dataset.event) location.hash = signalRecordLink(track) + '/' + prevBtn.dataset.event; };
    nextBtn.onclick = () => {
      if (busy) return;
      if (nextBtn.dataset.generate) runAdvance(true, nextBtn.dataset.generate);
      else if (nextBtn.dataset.event) location.hash = signalRecordLink(track) + '/' + nextBtn.dataset.event;
    };
    syncBtn.onclick = () => { if (canSync) runAdvance(false); };
    const signalDays = new Map(history.map(item => [item.day, item.id]));
    let signalMonth = signal.day.slice(0, 7);
    const drawSignalMonth = () => {
      $('signalMonth').textContent = monthLabel(signalMonth);
      $('signalCalendar').innerHTML = monthCalendarCells(signalMonth, signalDays, signal.day,
        (d, day, eventId, isSelected) => `<button type="button" class="log-day active signal-day${isSelected ? ' selected' : ''}"
          data-event="${esc(eventId)}" data-day="${esc(day)}" aria-pressed="${isSelected}" aria-label="${esc(day)} 信号"><b>${d}</b><i class="signal-dot" aria-hidden="true"></i></button>`);
    };
    const panel = $('signalCalendarPanel'), dateButton = $('signalDateButton');
    const setCalendar = open => {
      panel.hidden = !open;
      dateButton.setAttribute('aria-expanded', String(open));
      if (open) { signalMonth = signal.day.slice(0, 7); drawSignalMonth(); }
    };
    dateButton.onclick = () => setCalendar(panel.hidden);
    const closeOnOutside = e => {
      if (!panel.hidden && !panel.contains(e.target) && !dateButton.contains(e.target)) setCalendar(false);
    };
    const closeOnEscape = e => {
      if (e.key === 'Escape' && !panel.hidden) { setCalendar(false); dateButton.focus(); }
    };
    document.addEventListener('pointerdown', closeOnOutside);
    document.addEventListener('keydown', closeOnEscape);
    // navigate() runs dispose before every route change, which also covers moving between signal days.
    const previousDispose = dispose;
    dispose = () => {
      previousDispose?.();
      document.removeEventListener('pointerdown', closeOnOutside);
      document.removeEventListener('keydown', closeOnEscape);
    };
    $('signalCalendar').onclick = e => {
      const btn = e.target.closest('[data-event]');
      if (!btn) return;
      // Close first: picking the day that is already shown does not navigate.
      setCalendar(false);
      if (Number(btn.dataset.event) !== signal.id) location.hash = signalRecordLink(track) + '/' + btn.dataset.event;
    };
    $('signalMonthPrev').onclick = () => { signalMonth = shiftMonth(signalMonth, -1); drawSignalMonth(); };
    $('signalMonthNext').onclick = () => { signalMonth = shiftMonth(signalMonth, 1); drawSignalMonth(); };
    drawSignalMonth();
    renderPureSignalResult(result, track.name);
    return;
  }

  const data = await api(signalRecordsApi);
  if (current !== version) return;
  let records = data.records;
  let pending = false;
  page.innerHTML = `
    <section class="hero">
      <div class="row">
        <div>
          <h1>每日选股</h1>
          <p>基于已完成回测的策略与信号风控定期生成选股信号，支持历史补齐与模拟盘绑定。</p>
        </div>
      </div>
    </section>
    <section>
      ${data.sources.length ? `<form id="sigForm"><fieldset ${data.latest ? '' : 'disabled'}>
        <div class="fields signal-fields">
          <label>回测方案<select id="sigSource" required>
            ${data.sources.map((s, i) => `<option value="${i}">${esc(sourceLabel(s, data.sources))}</option>`).join('')}
          </select></label>
          <label>信号开始日期
            <input type="date" id="sigDate" required value="${esc(data.latest)}" min="${esc(data.first)}" max="${esc(data.latest)}">
          </label>
        </div>
        <div class="row signal-submit"><button type="submit" class="primary">生成信号</button>
          <a class="btn" id="sigSourceDetail" href="#">查看回测详情</a></div>
      </fieldset></form>` : '<div class="row"><p>没有已完成的回测方案，请先新建并完成一次回测。</p><a class="btn primary" href="#new">新建回测</a></div>'}
      ${data.sources.length && !data.latest ? '<p>暂无可用行情，请先到<a href="#data">数据管理</a>更新。</p>' : ''}
      <p id="sigError" class="error" role="alert" hidden></p>
    </section>
    <section>
      <h2>信号记录</h2>
      <div id="signalRecords"></div>
      <p id="signalRecordError" class="error" role="alert" hidden></p>
    </section>`;

  const list = $('signalRecords');
  const dialog = $('caseOptions');
  const showError = (el, message = '') => {
    el.textContent = message;
    el.hidden = !message;
  };
  const renderRecords = () => {
    const focused = list.contains(document.activeElement) ? document.activeElement.id : null;
    list.innerHTML = records.map(signalRecordCard).join('') || '<p>生成信号后，记录会显示在这里。</p>';
    if (focused) $(focused)?.focus({preventScroll:true});
  };
  renderRecords();

  const sourceSelect = $('sigSource');
  if (sourceSelect) {
    sourceSelect.onchange = () => {
      $('sigSourceDetail').href = sourceDetailLink(data.sources[Number(sourceSelect.value)]);
    };
    sourceSelect.onchange();
    $('sigForm').onsubmit = async e => {
      e.preventDefault();
      if (pending) return;
      const fieldset = e.currentTarget.querySelector('fieldset');
      const submit = fieldset.querySelector('button[type="submit"]');
      const err = $('sigError');
      const {run_id, case_key} = data.sources[Number(sourceSelect.value)];
      showError(err);
      pending = fieldset.disabled = true;
      submit.textContent = '正在生成…';
      try {
        const record = await api(signalRecordsApi, {action:'create', run_id, case_key, start:$('sigDate').value,
          snapshot:data.snapshot});
        if (current !== version) return;
        records = [record, ...records.filter(item => item.id !== record.id)].sort((a,b) => b.id - a.id);
        renderRecords();
        list.querySelector(`a[href="${signalRecordLink(record)}"]`)?.focus();
      } catch (error) {
        showError(err, error.message);
      } finally {
        pending = fieldset.disabled = false;
        submit.textContent = '生成信号';
      }
    };
  }

  const recordError = $('signalRecordError');

  list.onclick = e => {
    const button = e.target.closest('[data-signal-delete]');
    if (!button || pending) return;
    const record = records.find(item => item.id === Number(button.dataset.signalDelete));
    dialog.innerHTML = `<h2 id="optionTitle">删除信号记录？</h2>
      <p>${esc(signalTitle(record))}</p><p>这条记录下的历史信号将一并删除。</p>
      <p class="error" id="signalDeleteError" role="alert" hidden></p>
      <div class="row"><button id="cancelSignalDelete" autofocus>取消</button>
      <button class="confirmDelete" id="confirmSignalDelete">确认删除</button></div>`;
    $('cancelSignalDelete').onclick = () => dialog.close();
    $('confirmSignalDelete').onclick = async e => {
      const confirm = e.currentTarget;
      const err = $('signalDeleteError');
      pending = confirm.disabled = true;
      showError(err);
      try {
        await api(signalRecordsApi, {action:'delete', key:record.id});
        if (current !== version) return;
        dialog.close();
        records = records.filter(item => item.id !== record.id);
        renderRecords();
      } catch (error) {
        showError(err, error.message);
      } finally {
        pending = confirm.disabled = false;
      }
    };
    dialog.showModal();
  };

  const req = typeof createRequestScope === 'function' ? createRequestScope() : null;
  const refreshRecords = async () => {
    if (pending || document.hidden || dialog.open) return;
    const previous = records;
    try {
      const signal = req?.next('records');
      const reqOpts = signal ? {signal, priority: 'low'} : undefined;
      const latest = await (reqOpts ? api(signalRecordsApi + '?records=1', undefined, undefined, reqOpts) : api(signalRecordsApi + '?records=1'));
      if (current === version && !pending && !dialog.open && records === previous &&
          JSON.stringify(records) !== JSON.stringify(latest.records)) {
        records = latest.records;
        renderRecords();
      }
    } catch (error) {
      if (typeof isAbortError === 'function' && isAbortError(error)) return;
      if (current === version) showError(recordError, error.message);
    }
  };
  const timer = setInterval(refreshRecords, 30000);
  dispose = () => { clearInterval(timer); req?.abortAll(); };
}

function renderPureSignalResult(res, name){
  const runnersUp = (res.candidates || []).filter(c => !c.selected);
  const out = $('sigResult');
  if (!out) return;
  const cov = res.coverage;
  const snapHint = res.date_snapped
    ? `<small>由 ${esc(res.requested_date)} 对齐至最近交易日</small>`
    : `<small>计划执行日：${esc(res.execution_date)}${res.execution_date_estimated ? '（顺延估算）' : ''}</small>`;
  const covPct = cov.universe_count ? ((cov.valid_score_count / cov.universe_count) * 100).toFixed(1) + '%' : '—';
  const fmtChg = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : (v < 0 ? 'down' : '')}">${(v > 0 ? '+' : '') + (v * 100).toFixed(2)}%</span>`;
  const fmtWeight = v => v == null ? '—' : (v * 100).toFixed(2) + '%';
  const price = v => Number.isFinite(v) ? v.toFixed(2) : '—';
  const copyText = () => [
    `Quant Seed 每日选股 (${res.signal_date} → 执行日 ${res.execution_date}${res.execution_date_estimated ? "（估算）" : ""})`,
    ...res.targets.map(t => `#${t.rank} ${t.instrument}  参考价 ${price(t.reference_price)}  目标权重 ${fmtWeight(t.target_weight)}  ${t.status}`),
  ].join('\n');
  out.innerHTML = `
    <section class="hero">
      <div class="row">
        <div>
          <h2>${esc(name || res.universe_label)}</h2>
          <p>快照 ${esc(res.snapshot)} · ${res.strategies.map(s => res.multi_strategy ? `${esc(s.name)} ${num(s.weight * 100)}%` : esc(s.name)).join(' + ')}</p>
        </div>
        <span class="pill">执行日 ${esc(res.execution_date)}${res.execution_date_estimated ? "（估算）" : ""}</span>
      </div>
      <div class="metrics">
        <div><small>信号日期</small><strong>${esc(res.signal_date)}</strong>${snapHint}</div>
        <div><small>入选</small><strong>${res.summary.selected_count} 只</strong><small>每 ${res.interval} 个交易日调仓</small></div>
        <div><small>目标仓位</small><strong>${(res.exposure * 100).toFixed(0)}%</strong><small>目标权重与资金无关</small></div>
        <div><small>样本覆盖率</small><strong>${covPct}</strong><small>有效 ${cov.valid_score_count}/${cov.universe_count} · 缺价 ${cov.missing_price_count} 只</small></div>
      </div>
    </section>
    ${res.allocation?allocationNote(res):''}
    ${res.signal_risk ? (() => {
      const d = res.signal_risk_detail || {};
      const notes = [];
      if (d.benchmark_ma?.triggered) {
        notes.push(`${d.benchmark_ma.benchmark_label} 收盘 ${d.benchmark_ma.close} < MA${d.benchmark_ma.window} (${d.benchmark_ma.ma})，目标仓位乘数降至 ${Math.round(d.benchmark_ma.exposure_scale * 100)}%`);
      }
      if (d.min_amount) {
        notes.push(`流动性过滤剔除 ${d.min_amount.filtered_out} 只（剩余 ${d.min_amount.after} 只）`);
      }
      if (d.max_weight?.capped_count) {
        notes.push(`单票上限限制 ${d.max_weight.capped_count} 只（${d.max_weight.mode_label}）`);
      }
      return `<div class="risk-banner"><strong>信号风控：</strong>${esc(riskSummaryText(res.signal_risk))}${notes.length ? '<br>' + esc(notes.join('；')) : ''}</div>`;
    })() : ''}
    <p>信号只给出入选股票和目标权重。具体买卖股数由绑定该信号记录的模拟账户按自身资金和持仓计算。</p>
    <section>
      <div class="row"><h2>目标仓位清单</h2><button type="button" id="sigCopyBtn">复制清单</button></div>
      <div class="tableWrap"><table class="sig-table signal-list signal-targets">
        <colgroup><col><col><col><col><col><col><col></colgroup>
        <thead><tr><th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>分数</th><th>目标权重</th><th>状态</th></tr></thead>
        <tbody>${res.targets.map(t => `<tr>
          <td>${t.rank}</td><td><b>${esc(t.instrument)}</b></td><td>${price(t.reference_price)}</td>
          <td>${fmtChg(t.daily_change)}</td><td>${Number(t.score).toFixed(2)}</td><td>${fmtWeight(t.target_weight)}</td>
          <td><small class="${t.status !== '正常' ? 'sig-note-warn' : ''}">${esc(t.status)}</small></td></tr>`).join('')}</tbody>
      </table></div>
    </section>
    ${runnersUp.length ? `<details class="panel">
      <summary><b>候补（${runnersUp.length} 只）</b></summary>
      ${res.multi_strategy ? '<p>各策略独立选股，合并权重后按权重降序、代码升序排列。加权标准分仅用于展示和候补排序。</p>' : ''}
      <div class="tableWrap"><table class="sig-table signal-list signal-runners">
        <colgroup><col><col><col><col><col><col></colgroup>
        <thead><tr><th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>分数</th><th>状态</th></tr></thead>
        <tbody>${runnersUp.map(c => `<tr>
          <td>${c.rank}</td><td><b>${esc(c.instrument)}</b></td><td>${price(c.reference_price)}</td>
          <td>${fmtChg(c.daily_change)}</td><td>${Number(c.score).toFixed(2)}</td>
          <td><small class="${c.status !== '正常' ? 'sig-note-warn' : ''}">${esc(c.status)}</small></td></tr>`).join('')}</tbody>
      </table></div>
    </details>` : ''}`;
  $('sigCopyBtn').onclick = async () => {
    const btn = $('sigCopyBtn');
    try {
      await navigator.clipboard.writeText(copyText());
      btn.textContent = '已复制 ✓';
      setTimeout(() => { if (btn) btn.textContent = '复制清单'; }, 1800);
    } catch {
      notice('浏览器限制了剪贴板访问，请手动选中复制');
    }
  };
}
