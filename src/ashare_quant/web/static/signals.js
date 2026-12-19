// Older stored signals used longer status texts; show the short labels.
const legacyStatus = {'当日涨停提示': '涨停', '当日跌停提示': '跌停',
  '前收缺失，无法判断涨跌停': '缺失', '无法判断涨跌停': '缺失'};
const signalStatus = value => value ? String(value).split(' · ').map(part => legacyStatus[part] ?? part).join(' · ') : '—';

'use strict';

const signalRecordsApi = 'signals/records';
const signalTitle = record => record.name + '的信号';
const signalRecordLink = record => '#signals/' + record.id;
const signalSourceStatus = record =>
  ({deleted:'回测记录已删除', invalid:'来源回测不可用', changed:'来源回测方案已变化'}[record.status]);

function signalRecordCard(record){
  const status = signalSourceStatus(record);
  const name = esc(signalTitle(record));
  return `<article class="signal-record${status ? ' inactive' : ''}">
    <a class="signal-record-link" id="signal-link-${record.id}" href="${signalRecordLink(record)}">
      <div><strong>${name}</strong><small>最近信号 ${esc(record.last.day)}</small></div>
      <span aria-hidden="true">›</span>
    </a>
    <div class="signal-record-actions">
      ${status ? `<small class="pill">${status}</small>` :
        `<small>下个信号日期 <time>${esc(record.next_date || '待更新交易日历')}</time></small>`}
      <label class="signal-auto">
        <input type="checkbox" id="signal-auto-${record.id}" data-signal-auto="${record.id}" aria-label="${name} 自动生成"
          ${record.auto ? 'checked' : ''} ${status ? 'disabled' : ''}> 自动生成
      </label>
      <button type="button" class="subtle caseMore" id="signal-menu-${record.id}" data-signal-delete="${record.id}"
        aria-label="${name} 更多操作" aria-haspopup="dialog">···</button>
    </div>
    ${record.error && !status ? `<p class="error" role="status">${esc(record.error)}</p>` : ''}
  </article>`;
}

function signalSourceSummary(source, universes){
  const {portfolio, strategies, trading} = source.spec;
  const rate = n => Number((n * 100).toFixed(6)) + '%';
  const fields = [
    ['股票池', universes[portfolio.universe] || portfolio.universe],
    [strategies.length === 1 ? '选股数量' : '各策略选股数量', strategies.map(s => s.count + ' 只').join(' / ')],
    ['调仓间隔', portfolio.interval + ' 个交易日'],
    ['目标仓位', rate(portfolio.exposure)],
    ['手续费', `买 ${rate(trading.open_cost)} / 卖 ${rate(trading.close_cost)}，最低 ¥${num(trading.min_cost)}`],
    ['滑点', trading.slippage_bps + ' bps，至少 ' + trading.min_slippage_ticks + ' 个价位'],
    ['成交容量限制', trading.max_participation ? rate(trading.max_participation) : '关闭'],
  ];
  return `<dl class="signal-source">${fields.map(([label, value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`;
}

async function signalsPage(current, id, event){
  if (id) {
    const key = encodeURIComponent(id);
    const url = signalRecordsApi + '/' + key + (event ? '/events/' + encodeURIComponent(event) : '');
    const {track, signal, history, result} = await api(url);
    if (current !== version) return;
    const status = signalSourceStatus(track);
    page.innerHTML = `
      <a class="back" href="#signals">← 每日选股</a>
      <div class="row"><h1>${esc(signalTitle(track))}</h1>${status ? `<span class="pill">${status}</span>` : ''}</div>
      ${history.length > 1 ? `<label class="signal-history">信号日期
        <select id="signalEvent">${history.map(item => option(item.id, item.day, signal.id)).join('')}</select>
      </label>` : ''}
      <div id="sigResult"></div>`;
    const historySelect = $('signalEvent');
    if (historySelect) historySelect.onchange = () => { location.hash = signalRecordLink(track) + '/' + historySelect.value; };
    renderSignalResult(result);
    return;
  }

  const data = await api(signalRecordsApi);
  if (current !== version) return;
  let records = data.records;
  let pending = false;
  page.innerHTML = `
    <h1>每日选股</h1>
    <section>
      ${data.sources.length ? `<form id="sigForm"><fieldset ${data.latest ? '' : 'disabled'}>
        <div class="fields signal-fields">
          <label>回测方案<select id="sigSource" required>
            ${data.sources.map((s, i) => `<option value="${i}">${esc(s.name)} · ${esc(s.group)}${s.start && s.end ?
              ` · ${esc(s.start)} 至 ${esc(s.end)}` : ''} · ${created(s.run_id)}</option>`).join('')}
          </select></label>
          <label>信号开始日期
            <input type="date" id="sigDate" required value="${esc(data.latest)}" min="${esc(data.first)}" max="${esc(data.latest)}">
          </label>
        </div>
        <div id="sigSourceSummary"></div>
        <div class="row signal-submit"><button type="submit" class="primary">生成信号</button></div>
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
      $('sigSourceSummary').innerHTML = signalSourceSummary(data.sources[Number(sourceSelect.value)], data.universes);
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
  list.onchange = async e => {
    const control = e.target;
    if (!control.dataset.signalAuto) return;
    const key = Number(control.dataset.signalAuto);
    const enabled = control.checked;
    if (pending) { control.checked = !enabled; return; }
    showError(recordError);
    pending = control.disabled = true;
    try {
      await api(signalRecordsApi, {action:'auto', key, enabled});
      records = records.map(record => record.id === key ? {...record, auto:enabled, error:null} : record);
      if (current === version) {
        renderRecords();
        list.querySelector(`[data-signal-auto="${key}"]`)?.focus();
      }
    } catch (error) {
      control.checked = !enabled;
      showError(recordError, error.message);
    } finally {
      pending = control.disabled = false;
    }
  };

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

  const refreshRecords = async () => {
    if (pending || document.hidden || dialog.open) return;
    const previous = records;
    try {
      const latest = await api(signalRecordsApi + '?records=1');
      if (current === version && !pending && !dialog.open && records === previous &&
          JSON.stringify(records) !== JSON.stringify(latest.records)) {
        records = latest.records;
        renderRecords();
      }
    } catch (error) {
      if (current === version) showError(recordError, error.message);
    }
  };
  const timer = setInterval(refreshRecords, 30000);
  dispose = () => clearInterval(timer);
}

function renderPureSignalResult(res){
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
  const copyText = () => [
    `Quant Seed 每日选股 (${res.signal_date} → 执行日 ${res.execution_date}${res.execution_date_estimated ? "（估算）" : ""})`,
    ...res.targets.map(t => `#${t.rank} ${t.instrument}  参考价 ${t.reference_price.toFixed(2)}  目标权重 ${fmtWeight(t.target_weight)}  ${t.status}`),
  ].join('\\n');
  out.innerHTML = `
    <section class="hero">
      <div class="row">
        <div>
          <h2>${esc(res.universe_label)} · 每日选股结果</h2>
          <p>快照 ${esc(res.snapshot)} · ${res.strategies.map(s => res.multi_strategy ? `${esc(s.name)} ${Math.round(s.weight * 100)}%` : esc(s.name)).join(' + ')}</p>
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
    <p>信号只给出入选股票和目标权重。具体买卖股数由绑定该信号记录的模拟账户按自身资金和持仓计算。</p>
    <section>
      <div class="row"><h2>目标仓位清单</h2><button type="button" id="sigCopyBtn">复制清单</button></div>
      <div class="tableWrap"><table class="sig-table">
        <thead><tr><th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>分数</th><th>目标权重</th><th>状态</th></tr></thead>
        <tbody>${res.targets.map(t => `<tr>
          <td>${t.rank}</td><td><b>${esc(t.instrument)}</b></td><td>${t.reference_price.toFixed(2)}</td>
          <td>${fmtChg(t.daily_change)}</td><td>${Number(t.score).toFixed(4)}</td><td>${fmtWeight(t.target_weight)}</td>
          <td><small class="${signalStatus(t.status) !== '正常' ? 'sig-note-warn' : ''}">${esc(signalStatus(t.status))}</small></td></tr>`).join('')}</tbody>
      </table></div>
    </section>
    ${runnersUp.length ? `<details class="panel">
      <summary><b>候补（${runnersUp.length} 只）</b></summary>
      ${res.multi_strategy ? '<p>各策略独立选股，合并权重后按权重降序、代码升序排列。加权标准分仅用于展示和候补排序。</p>' : ''}
      <div class="tableWrap"><table class="sig-table">
        <thead><tr><th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>分数</th><th>状态</th></tr></thead>
        <tbody>${runnersUp.map(c => `<tr>
          <td>${c.rank}</td><td><b>${esc(c.instrument)}</b></td><td>${c.reference_price.toFixed(2)}</td>
          <td>${fmtChg(c.daily_change)}</td><td>${Number(c.score).toFixed(4)}</td>
          <td><small class="${signalStatus(c.status) !== '正常' ? 'sig-note-warn' : ''}">${esc(signalStatus(c.status))}</small></td></tr>`).join('')}</tbody>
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

function renderSignalResult(res){
  if (res.pure) return renderPureSignalResult(res);
  const assumption = '按信号日收盘价试算。次日开盘价、停牌、涨跌停和除权可能改变成交结果，买单依赖卖单成交。';

  function fmtMoney(v){
    return v == null ? '—' : '¥' + Number(v).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  }

  function fmtChg(v){
    if (v == null) return '—';
    const cls = v > 0 ? 'up' : (v < 0 ? 'down' : '');
    return `<span class="${cls}">${(v > 0 ? '+' : '') + (v * 100).toFixed(2)}%</span>`;
  }

  function fmtWeight(v){
    return v == null ? '—' : (v * 100).toFixed(2) + '%';
  }

  function buildCopyText(res){
    const lines = [];
    lines.push(`Quant Seed 每日选股 (${res.signal_date} → 执行日 ${res.execution_date}${res.execution_date_estimated ? "（估算）" : ""})`);
    lines.push(assumption);
    if (res.unpriced_positions.length) lines.push('缺价持仓保持不变，未计入预算，请人工核对。');
    lines.push(`手续费 ${fmtMoney(res.summary.estimated_fees)} | 滑点 ${fmtMoney(res.summary.estimated_slippage)}`);
    lines.push(`股票池：${res.universe_label} | 总预算：${fmtMoney(res.summary.total_budget)} | 预计市值：${fmtMoney(res.summary.estimated_invested)} | 剩余现金：${fmtMoney(res.summary.estimated_cash_left)}`);
    if (res.rebalance_orders && res.rebalance_orders.length) {
      lines.push('');
      lines.push('【调仓试算（先卖后买）】');
      for (const o of res.rebalance_orders) {
        const delta = o.delta_shares > 0 ? `+${o.delta_shares}` : String(o.delta_shares);
        const px = o.estimated_price != null ? o.estimated_price.toFixed(2) : '—';
        lines.push(`${o.action} ${o.instrument}  ${o.current_shares}→${o.target_shares}股 (${delta})  估算成交价 ${px}  预估 ${fmtMoney(o.estimated_value)}  ${o.note}`);
      }
    }
    lines.push('');
    lines.push('【目标仓位清单】');
    for (const t of res.targets) {
      lines.push(`#${t.rank} ${t.instrument}  参考价 ${t.reference_price.toFixed(2)}  权重 ${fmtWeight(t.target_weight)}  预计持有 ${t.target_shares}股  收盘市值 ${fmtMoney(t.estimated_value)}  ${t.note}`);
    }
    return lines.join('\n');
  }

  const out = $('sigResult');
  if (!out) return;
  const cov = res.coverage;
  const sm = res.summary;
  const snapHint = res.date_snapped
    ? `<small>由 ${esc(res.requested_date)} 对齐至最近交易日</small>`
    : `<small>计划执行日：${esc(res.execution_date)}${res.execution_date_estimated ? '（顺延估算）' : ''}</small>`;
  const covPct = cov.universe_count ? ((cov.valid_score_count / cov.universe_count) * 100).toFixed(1) + '%' : '—';

  const unpricedHtml = (res.unpriced_positions && res.unpriced_positions.length)
    ? `<div class="hint">以下持仓在 ${esc(res.signal_date)} 缺少有效价格，未计入已估值资产并需人工核对：${res.unpriced_positions.map(u => `${esc(u.instrument)}（${u.shares} 股）`).join('、')}</div>`
    : '';

  const rebalHtml = (res.rebalance_orders && res.rebalance_orders.length) ? `
    <section>
      <div class="row">
        <h2>调仓试算（先卖后买）</h2>
        <small>已估值持仓 ${fmtMoney(sm.positions_market_value)} + 可用现金 ${fmtMoney(sm.input_cash)} = 已估值资产 ${fmtMoney(sm.total_budget)}</small>
      </div>
      <div class="tableWrap"><table class="sig-table">
        <thead><tr>
          <th>方向</th><th>代码</th><th>当前 → 预计</th><th>变动股数</th><th>估算成交价</th><th>交易额</th><th>说明</th>
        </tr></thead>
        <tbody>
          ${res.rebalance_orders.map(o => {
            const cls = o.action === '卖出' ? 'sell' : (o.action === '买入' ? 'buy' : (o.action === '警告' ? 'warn' : 'hold'));
            const delta = o.delta_shares > 0 ? `+${o.delta_shares}` : String(o.delta_shares);
            return `<tr>
              <td><span class="sig-badge ${cls}">${esc(o.action)}</span></td>
              <td><b>${esc(o.instrument)}</b></td>
              <td>${o.current_shares} → ${o.target_shares}</td>
              <td class="${o.delta_shares > 0 ? 'up' : (o.delta_shares < 0 ? 'down' : '')}">${esc(delta)}</td>
              <td>${o.estimated_price != null ? o.estimated_price.toFixed(2) : '—'}</td>
              <td>${fmtMoney(o.estimated_value)}</td>
              <td><small>${esc(o.note)}</small></td>
            </tr>`;
          }).join('')}
        </tbody>
      </table></div>
    </section>` : '';

  const targetRowsHtml = res.targets.map(t => {
    const noteCls = t.note && t.note !== '正常' ? 'sig-note-warn' : '';
    return `<tr>
      <td>${t.rank}</td>
      <td><b>${esc(t.instrument)}</b></td>
      <td>${t.reference_price.toFixed(2)}</td>
      <td>${fmtChg(t.daily_change)}</td>
      <td>${fmtWeight(t.target_weight)}</td>
      <td><b>${t.target_shares}</b></td>
      <td>${fmtMoney(t.estimated_value)}</td>
      <td><span class="${noteCls}">${esc(signalStatus(t.note))}</span></td>
    </tr>`;
  }).join('');

  const runnersUp = (res.candidates || []).filter(c => !c.selected);
  const candRowsHtml = runnersUp.map(c => `<tr>
    <td>${c.rank}</td>
    <td><b>${esc(c.instrument)}</b></td>
    <td>${c.reference_price.toFixed(2)}</td>
    <td>${fmtChg(c.daily_change)}</td>
    <td>${Number(c.score).toFixed(4)}</td>
    <td><small class="${signalStatus(c.status) !== '正常' ? 'sig-note-warn' : ''}">${esc(signalStatus(c.status))}</small></td>
  </tr>`).join('');

  out.innerHTML = `
    ${unpricedHtml}
    <section class="hero">
      <div class="row">
        <div>
          <h2>${esc(res.universe_label)} · 每日选股结果</h2>
          <p>快照 ${esc(res.snapshot)} · ${res.strategies.map(s => res.multi_strategy ? `${esc(s.name)} ${Math.round(s.weight * 100)}%` : esc(s.name)).join(' + ')}</p>
        </div>
        <span class="pill">执行日 ${esc(res.execution_date)}${res.execution_date_estimated ? "（估算）" : ""}</span>
      </div>
      <div class="metrics">
        <div><small>信号日期</small><strong>${esc(res.signal_date)}</strong>${snapHint}</div>
        <div><small>预计持有 / 入选</small><strong>${sm.tradable_count} / ${sm.selected_count} 只</strong><small>预计市值 ${fmtMoney(sm.estimated_invested)} · 费 ${fmtMoney(sm.estimated_fees)}</small></div>
        <div><small>预计剩余现金</small><strong>${fmtMoney(sm.estimated_cash_left)}</strong><small>预算 ${fmtMoney(sm.total_budget)} · 滑点 ${fmtMoney(sm.estimated_slippage)}</small></div>
        <div><small>样本覆盖率</small><strong>${covPct}</strong><small>有效 ${cov.valid_score_count}/${cov.universe_count} · 缺价 ${cov.missing_price_count} 只</small></div>
      </div>
    </section>
    <p>${assumption}</p>
    ${rebalHtml}
    <section>
      <div class="row">
        <h2>目标仓位清单</h2>
        <button type="button" id="sigCopyBtn">复制清单</button>
      </div>
      <div class="tableWrap"><table class="sig-table">
        <thead><tr>
          <th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>目标权重</th><th>预计股数</th><th>收盘市值</th><th>状态</th>
        </tr></thead>
        <tbody>${targetRowsHtml}</tbody>
      </table></div>
    </section>
    ${runnersUp.length ? `<details class="panel">
      <summary><b>候补（${runnersUp.length} 只）</b></summary>
      ${res.multi_strategy ? '<p>各策略独立选股，合并权重后按权重降序、代码升序排列。加权标准分仅用于展示和候补排序。</p>' : ''}
      <div class="tableWrap"><table class="sig-table">
        <thead><tr>
          <th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>分数</th><th>状态</th>
        </tr></thead>
        <tbody>${candRowsHtml}</tbody>
      </table></div>
    </details>` : ''}
  `;

  $('sigCopyBtn').onclick = async () => {
    const text = buildCopyText(res);
    const btn = $('sigCopyBtn');
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        const copied = document.execCommand('copy');
        ta.remove();
        if (!copied) throw Error();
      }
      btn.textContent = '已复制 ✓';
      setTimeout(() => { if (btn) btn.textContent = '复制清单'; }, 1800);
    } catch {
      notice('浏览器限制了剪贴板访问，请手动选中复制');
    }
  };
}
