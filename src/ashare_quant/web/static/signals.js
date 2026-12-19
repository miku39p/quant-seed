'use strict';

async function signalsPage(current){
  const cat = await api('signals/catalog');
  if (current !== version) return;
  if (!cat.signal_date) {
    page.innerHTML = '<section>暂无可用行情，请先到<a href="#data">数据管理</a>更新快照。</section>';
    return;
  }
  const modelNames = Object.keys(cat.models || {});
  if (!modelNames.length) {
    page.innerHTML = '<section class="empty">当前没有可用策略，请先检查策略目录。</section>';
    return;
  }

  let stratRows = [{
    name: modelNames.includes('momentum') ? 'momentum' : modelNames[0],
    weight: 100,
    params: {},
  }];
  function clearResult(){
    $('sigResult').replaceChildren();
    $('sigError').textContent = '';
  }

  function readRows(){
    document.querySelectorAll('.sig-strat-row').forEach((el, i) => {
      const row = stratRows[i];
      row.params = readParams(el, cat.models[row.name]);
      row.weight = Number(el.querySelector('[data-sig-weight]')?.value ?? 100);
    });
  }

  function renderStratRows(){
    const multi = stratRows.length > 1;
    const container = $('sigStrategies');
    if (!container) return;
    container.innerHTML = stratRows.map((row, idx) => {
      const meta = cat.models[row.name] || {};
      const options = modelNames.map(n =>
        `<option value="${esc(n)}"${n === row.name ? ' selected' : ''}>${esc(cat.models[n].title || n)}（${esc(n)}）</option>`
      ).join('');
      const paramInputs = params(row.name, row.params, meta);
      const weightInput = multi ? `<label>权重（%）
        <input type="number" min="1" max="99" step="1" required data-sig-idx="${idx}" data-sig-weight="1" value="${esc(row.weight)}">
      </label>` : '';
      return `<div class="signal sig-strat-row">
        <div class="row">
          <b>${multi ? '子策略 ' + (idx + 1) : '选股策略'}</b>
          ${multi ? `<button type="button" class="subtle danger" data-sig-remove="${idx}">移除</button>` : ''}
        </div>
        <div class="fields">
          <label>策略名称
            <select data-sig-idx="${idx}" data-sig-name="1">${options}</select>
          </label>
          ${weightInput}
          ${paramInputs}
        </div>
        ${meta.description ? `<small>${esc(meta.description)}</small>` : ''}
      </div>`;
    }).join('');
    const addBtn = $('sigAddStrat');
    if (addBtn) addBtn.disabled = stratRows.length >= (cat.max_strategies || 8);
  }

  const universeOptions = Object.entries(cat.universes || {}).map(([k, label]) =>
    `<option value="${esc(k)}"${k === (cat.default_universe || 'csi300') ? ' selected' : ''}>${esc(label)}（${esc(k)}）</option>`
  ).join('');

  page.innerHTML = `
    <div class="row">
      <div>
        <h1>每日选股与信号生成</h1>
        <p>严格按信号日收盘及之前可用行情打分，按板块手数规则与交易成本折算目标股数。</p>
      </div>
      <span class="pill">快照 ${esc(cat.snapshot || '未就绪')}</span>
    </div>
    <section>
      ${cat.warnings?.length ? `<p class="error">${esc(cat.warnings.join(' '))}</p>` : ''}
      <form id="sigForm"><fieldset>
        <div id="sigStrategies"></div>
        <div class="row" style="margin-bottom:14px">
          <button type="button" id="sigAddStrat">＋ 添加组合策略</button>
          <small>支持单策略或多策略加权组合（权重之和须为 100%）</small>
        </div>
        <div class="fields">
          <label>股票池
            <select id="sigUniverse">${universeOptions}</select>
          </label>
          <label>信号日期
            <input type="date" id="sigDate" value="${esc(cat.signal_date || '')}"${cat.calendar_first ? ` min="${esc(cat.calendar_first)}"` : ''}${cat.calendar_last ? ` max="${esc(cat.calendar_last)}"` : ''}>
          </label>
          <label>每个策略选股数量
            <input type="number" id="sigTopk" required min="1" max="500" step="1" value="${esc(cat.default_topk || 10)}">
          </label>
          <label>目标仓位（%）
            <input type="number" id="sigExposure" required min="0.01" max="100" step="0.01" value="100">
          </label>
          <label>调仓间隔（交易日）<input type="number" id="sigInterval" min="1" step="1" value="1" required></label>
          <label>可用资金（元）
            <input type="number" id="sigCash" required min="0" step="0.01" value="${esc(cat.default_cash || 100000)}">
          </label>
        </div>
        <details class="sig-pos-box">
          <summary>现有持仓（可选，用于生成先卖后买调仓单）</summary>
          <label style="margin-top:10px">每行一只股票与股数（如 <code>SH600519 100</code> 或 <code>SZ000001:500</code>）
            <textarea id="sigPositions" rows="4" placeholder="SH600519 100&#10;SZ000001 500"></textarea>
          </label>
        </details>
        <div class="row list">
          <label>保存为策略（选填）<input id="sigSave" maxlength="64" placeholder="如 中证500动量"></label>
          <small>填写名称后，生成时保存策略及本次信号、现金和持仓。留空仅试算。<a href="#paper">使用已有策略</a></small>
        </div>
        <div id="sigError" class="error" role="alert" style="margin-top:10px"></div>
        <div class="row" style="margin-top:16px">
          <button type="submit" class="primary" id="sigSubmit">生成信号</button>
          <small>估算已计入手续费（买 ${(cat.trading.open_cost * 100).toFixed(2)}% / 卖 ${(cat.trading.close_cost * 100).toFixed(2)}%，最低 ¥${cat.trading.min_cost}）与滑点（${cat.trading.slippage_bps} bps）</small>
        </div>
      </fieldset></form>
    </section>
    <div id="sigResult"></div>
  `;

  renderStratRows();

  $('sigForm').addEventListener('input', clearResult);
  $('sigStrategies').addEventListener('change', e => {
    if (!e.target.dataset.sigName) return;
    clearResult();
    readRows();
    const row = stratRows[Number(e.target.dataset.sigIdx)];
    row.name = e.target.value;
    row.params = {};
    renderStratRows();
  });

  $('sigStrategies').addEventListener('click', e => {
    const btn = e.target.closest('button[data-sig-remove]');
    if (!btn || stratRows.length <= 1) return;
    clearResult();
    readRows();
    stratRows.splice(Number(btn.dataset.sigRemove), 1);
    if (stratRows.length === 1) stratRows[0].weight = 100;
    renderStratRows();
  });

  $('sigAddStrat').onclick = () => {
    if (stratRows.length >= (cat.max_strategies || 8)) return;
    clearResult();
    readRows();
    const used = new Set(stratRows.map(r => r.name));
    const nextName = modelNames.find(n => !used.has(n)) || modelNames[0];
    stratRows.push({
      name: nextName,
      weight: 50,
      params: {},
    });
    const even = Math.floor(100 / stratRows.length);
    stratRows.forEach((r, i) => { r.weight = i === 0 ? 100 - even * (stratRows.length - 1) : even; });
    renderStratRows();
  };

  $('sigForm').onsubmit = async e => {
    e.preventDefault();
    const errEl = $('sigError');
    const submitBtn = $('sigSubmit');
    clearResult();
    readRows();
    const fieldset = e.currentTarget.querySelector('fieldset');
    const topk = Number($('sigTopk').value);
    const cash = Number($('sigCash').value);
    const universe = $('sigUniverse').value;
    const signal_date = $('sigDate').value || null;
    const posText = $('sigPositions').value.trim();

    const payload = {
      universe,
      signal_date,
      topk,
      cash,
      exposure: Number($('sigExposure').value) / 100,
      snapshot: cat.snapshot,
    };
    payload.interval = Number($('sigInterval').value);
    const name = $('sigSave').value.trim();
    if (name) payload.save_as = name;
    if (posText) payload.positions = posText;

    if (stratRows.length === 1) {
      payload.strategy = stratRows[0].name;
      payload.params = stratRows[0].params;
    } else {
      const totalW = stratRows.reduce((acc, r) => acc + (Number(r.weight) || 0), 0);
      if (Math.abs(totalW - 100) > 0.01) {
        errEl.textContent = `多策略权重之和必须为 100%（当前为 ${totalW}%）`;
        return;
      }
      payload.strategies = stratRows.map(r => ({
        name: r.name,
        weight: Number(r.weight) / 100,
        count: topk,
        params: r.params,
      }));
    }

    fieldset.disabled = true;
    submitBtn.textContent = '正在计算信号…';
    try {
      const res = await api('signals/generate', payload);
      if (current === version && fieldset.isConnected) renderSignalResult(res);
    } catch (err) {
      errEl.textContent = err.message || '信号生成失败';
    } finally {
      fieldset.disabled = false;
      submitBtn.textContent = '生成信号';
    }
  };
}

function renderSignalResult(res){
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
      <td><span class="${noteCls}">${esc(t.note)}</span></td>
    </tr>`;
  }).join('');

  const candRowsHtml = res.candidates.map(c => `<tr>
    <td>${c.rank}</td>
    <td><b>${esc(c.instrument)}</b></td>
    <td>${c.selected ? '<span class="sig-badge buy">已入选</span>' : '<span class="sig-badge hold">候补</span>'}</td>
    <td>${Number(c.score).toFixed(4)}</td>
    <td>${c.reference_price.toFixed(2)}</td>
    <td>${fmtChg(c.daily_change)}</td>
    <td><small>${esc(c.status)}</small></td>
  </tr>`).join('');

  out.innerHTML = `
    ${res.archive ? `<div class="row list"><b>已归档信号 #${res.archive.signal_id}</b>
      <div class="tools"><a href="#paper/archives">查看档案</a>
      <a class="btn primary" href="#paper/open/${res.archive.plan_id}">创建模拟账户</a></div></div>` : ''}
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
          <th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>目标权重</th><th>预计股数</th><th>收盘市值</th><th>状态提示</th>
        </tr></thead>
        <tbody>${targetRowsHtml}</tbody>
      </table></div>
    </section>
    <details class="panel">
      <summary><b>入选与候补（${res.candidates.length} 只）</b></summary>
      ${res.multi_strategy ? '<p>各策略独立选股，合并权重后按权重降序、代码升序排列。加权标准分仅用于展示和候补排序。</p>' : ''}
      <div class="tableWrap"><table class="sig-table">
        <thead><tr>
          <th>排名</th><th>代码</th><th>状态</th><th>打分</th><th>参考价</th><th>日涨跌</th><th>提示</th>
        </tr></thead>
        <tbody>${candRowsHtml}</tbody>
      </table></div>
    </details>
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
