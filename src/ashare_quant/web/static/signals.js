'use strict';

async function signalsPage(){
  const cat = await api('signals/catalog');
  const modelNames = Object.keys(cat.models || {});
  if (!modelNames.length) {
    page.innerHTML = '<section class="empty">当前没有可用策略，请先检查策略目录。</section>';
    return;
  }

  let stratRows = [{
    name: modelNames.includes('momentum') ? 'momentum' : modelNames[0],
    weight: 100,
    params: defaultParams(cat.models[modelNames.includes('momentum') ? 'momentum' : modelNames[0]]),
  }];
  let lastResult = null;

  function defaultParams(meta){
    const out = {};
    for (const [k, info] of Object.entries(meta?.parameters || {})) {
      if (info.default !== undefined) out[k] = info.default;
      else if (info.type === 'integer') out[k] = info.minimum ?? 20;
      else if (info.type === 'number') out[k] = info.minimum ?? 1;
      else if (info.type === 'boolean') out[k] = false;
      else out[k] = '';
    }
    return out;
  }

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

  function renderStratRows(){
    const multi = stratRows.length > 1;
    const container = $('sigStrategies');
    if (!container) return;
    container.innerHTML = stratRows.map((row, idx) => {
      const meta = cat.models[row.name] || {};
      const options = modelNames.map(n =>
        `<option value="${esc(n)}"${n === row.name ? ' selected' : ''}>${esc(cat.models[n].title || n)}（${esc(n)}）</option>`
      ).join('');
      const paramInputs = Object.entries(meta.parameters || {}).map(([pk, info]) => {
        const val = row.params[pk] ?? info.default ?? '';
        const inputType = (info.type === 'integer' || info.type === 'number') ? 'number' : 'text';
        const step = info.type === 'integer' ? '1' : 'any';
        return `<label>${esc(info.title || pk)}
          <input type="${inputType}" step="${step}" data-sig-idx="${idx}" data-sig-param="${esc(pk)}" data-sig-type="${esc(info.type)}" value="${esc(val)}">
        </label>`;
      }).join('');
      const weightInput = multi ? `<label>权重（%）
        <input type="number" min="1" max="99" step="1" data-sig-idx="${idx}" data-sig-weight="1" value="${esc(row.weight)}">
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

  function buildCopyText(res){
    const lines = [];
    lines.push(`Quant Seed 每日选股 (${res.signal_date} → 执行日 ${res.execution_date})`);
    lines.push(`股票池：${res.universe_label} | 总预算：${fmtMoney(res.summary.total_budget)} | 预计投入：${fmtMoney(res.summary.estimated_invested)} | 剩余现金：${fmtMoney(res.summary.estimated_cash_left)}`);
    if (res.rebalance_orders && res.rebalance_orders.length) {
      lines.push('');
      lines.push('【调仓指令（先卖后买）】');
      for (const o of res.rebalance_orders) {
        const delta = o.delta_shares > 0 ? `+${o.delta_shares}` : String(o.delta_shares);
        const px = o.reference_price != null ? o.reference_price.toFixed(2) : '—';
        lines.push(`${o.action} ${o.instrument}  ${o.current_shares}→${o.target_shares}股 (${delta})  参考价 ${px}  预估 ${fmtMoney(o.estimated_value)}  ${o.note}`);
      }
    }
    lines.push('');
    lines.push('【目标仓位清单】');
    for (const t of res.targets) {
      lines.push(`#${t.rank} ${t.instrument}  参考价 ${t.reference_price.toFixed(2)}  权重 ${fmtWeight(t.target_weight)}  建议 ${t.target_shares}股  预估 ${fmtMoney(t.estimated_value)}  ${t.note}`);
    }
    return lines.join('\n');
  }

  function renderResult(res){
    lastResult = res;
    const out = $('sigResult');
    if (!out) return;
    const cov = res.coverage;
    const sm = res.summary;
    const snapHint = res.date_snapped
      ? `<small>由 ${esc(res.requested_date)} 对齐至最近交易日</small>`
      : `<small>计划执行日：${esc(res.execution_date)}${res.execution_date_estimated ? '（顺延估算）' : ''}</small>`;
    const covPct = cov.universe_count ? ((cov.valid_score_count / cov.universe_count) * 100).toFixed(1) + '%' : '—';

    const unpricedHtml = (res.unpriced_positions && res.unpriced_positions.length)
      ? `<div class="hint">以下持仓在 ${esc(res.signal_date)} 缺少有效价格，未计入总资产并需人工核对：${res.unpriced_positions.map(u => `${esc(u.instrument)}（${u.shares} 股）`).join('、')}</div>`
      : '';

    const rebalHtml = (res.rebalance_orders && res.rebalance_orders.length) ? `
      <section>
        <div class="row">
          <h2>调仓建议（先卖后买）</h2>
          <small>当前持仓市值 ${fmtMoney(sm.positions_market_value)} + 可用现金 ${fmtMoney(sm.input_cash)} = 总资产 ${fmtMoney(sm.total_budget)}</small>
        </div>
        <div class="table-wrap"><table class="sig-table">
          <thead><tr>
            <th>方向</th><th>代码</th><th>当前 → 目标</th><th>变动股数</th><th>参考价</th><th>预估金额</th><th>说明</th>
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
                <td>${o.reference_price != null ? o.reference_price.toFixed(2) : '—'}</td>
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
      ${unpricedHtml}
      <section class="hero">
        <div class="row">
          <div>
            <h2>${esc(res.universe_label)} · 每日选股结果</h2>
            <p>快照 ${esc(res.snapshot)} · ${res.strategies.map(s => res.multi_strategy ? `${esc(s.name)} ${Math.round(s.weight * 100)}%` : esc(s.name)).join(' + ')}</p>
          </div>
          <span class="pill">执行日 ${esc(res.execution_date)}</span>
        </div>
        <div class="metrics">
          <div><small>信号日期</small><strong>${esc(res.signal_date)}</strong>${snapHint}</div>
          <div><small>可交易 / 入选</small><strong>${sm.tradable_count} / ${sm.selected_count} 只</strong><small>预计投入 ${fmtMoney(sm.estimated_invested)} · 费 ${fmtMoney(sm.estimated_fees)}</small></div>
          <div><small>预计剩余现金</small><strong>${fmtMoney(sm.estimated_cash_left)}</strong><small>总预算 ${fmtMoney(sm.total_budget)}</small></div>
          <div><small>样本覆盖率</small><strong>${covPct}</strong><small>有效 ${cov.valid_score_count}/${cov.universe_count} · 缺价 ${cov.missing_price_count} 只</small></div>
        </div>
      </section>
      ${rebalHtml}
      <section>
        <div class="row">
          <h2>目标仓位清单</h2>
          <button type="button" id="sigCopyBtn">复制清单</button>
        </div>
        <div class="table-wrap"><table class="sig-table">
          <thead><tr>
            <th>排名</th><th>代码</th><th>参考价</th><th>日涨跌</th><th>目标权重</th><th>建议股数</th><th>预估金额</th><th>状态提示</th>
          </tr></thead>
          <tbody>${targetRowsHtml}</tbody>
        </table></div>
      </section>
      <details class="panel">
        <summary><b>候选打分榜（前 ${res.candidates.length} 名）</b></summary>
        <div class="table-wrap" style="margin-top:12px"><table class="sig-table">
          <thead><tr>
            <th>排名</th><th>代码</th><th>状态</th><th>打分</th><th>参考价</th><th>日涨跌</th><th>提示</th>
          </tr></thead>
          <tbody>${candRowsHtml}</tbody>
        </table></div>
      </details>
    `;

    $('sigCopyBtn').onclick = async () => {
      const text = buildCopyText(lastResult);
      const btn = $('sigCopyBtn');
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          const ta = document.createElement('textarea');
          ta.value = text;
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          ta.remove();
        }
        btn.textContent = '已复制 ✓';
        setTimeout(() => { if (btn) btn.textContent = '复制清单'; }, 1800);
      } catch {
        notice('浏览器限制了剪贴板访问，请手动选中复制');
      }
    };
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
      <form id="sigForm">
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
          <label>选股数量（Top K）
            <input type="number" id="sigTopk" min="1" max="500" step="1" value="${esc(cat.default_topk || 10)}">
          </label>
          <label>可用资金（元）
            <input type="number" id="sigCash" min="0" step="1000" value="${esc(cat.default_cash || 100000)}">
          </label>
        </div>
        <details class="sig-pos-box">
          <summary>现有持仓（可选，用于生成先卖后买调仓单）</summary>
          <label style="margin-top:10px">每行一只股票与股数（如 <code>SH600519 100</code> 或 <code>SZ000001:500</code>）
            <textarea id="sigPositions" rows="4" placeholder="SH600519 100&#10;SZ000001 500"></textarea>
          </label>
        </details>
        <div id="sigError" class="error" role="alert" style="margin-top:10px"></div>
        <div class="row" style="margin-top:16px">
          <button type="submit" class="primary" id="sigSubmit">生成今日信号</button>
          <small>估算已计入手续费（买 ${(cat.trading.open_cost * 100).toFixed(2)}% / 卖 ${(cat.trading.close_cost * 100).toFixed(2)}%，最低 ¥${cat.trading.min_cost}）与滑点（${cat.trading.slippage_bps} bps）</small>
        </div>
      </form>
    </section>
    <div id="sigResult"></div>
  `;

  renderStratRows();

  $('sigStrategies').addEventListener('change', e => {
    const t = e.target;
    const idx = Number(t.dataset.sigIdx);
    if (!Number.isInteger(idx) || !stratRows[idx]) return;
    if (t.dataset.sigName) {
      stratRows[idx].name = t.value;
      stratRows[idx].params = defaultParams(cat.models[t.value]);
      renderStratRows();
    } else if (t.dataset.sigWeight) {
      stratRows[idx].weight = Number(t.value) || 0;
    } else if (t.dataset.sigParam) {
      const pk = t.dataset.sigParam;
      const typ = t.dataset.sigType;
      stratRows[idx].params[pk] = typ === 'integer' ? parseInt(t.value, 10)
        : (typ === 'number' ? parseFloat(t.value) : t.value);
    }
  });

  $('sigStrategies').addEventListener('click', e => {
    const btn = e.target.closest('button[data-sig-remove]');
    if (!btn || stratRows.length <= 1) return;
    stratRows.splice(Number(btn.dataset.sigRemove), 1);
    if (stratRows.length === 1) stratRows[0].weight = 100;
    renderStratRows();
  });

  $('sigAddStrat').onclick = () => {
    if (stratRows.length >= (cat.max_strategies || 8)) return;
    const used = new Set(stratRows.map(r => r.name));
    const nextName = modelNames.find(n => !used.has(n)) || modelNames[0];
    stratRows.push({
      name: nextName,
      weight: 50,
      params: defaultParams(cat.models[nextName]),
    });
    const even = Math.floor(100 / stratRows.length);
    stratRows.forEach((r, i) => { r.weight = i === 0 ? 100 - even * (stratRows.length - 1) : even; });
    renderStratRows();
  };

  $('sigForm').onsubmit = async e => {
    e.preventDefault();
    const errEl = $('sigError');
    const submitBtn = $('sigSubmit');
    errEl.textContent = '';
    const topk = parseInt($('sigTopk').value, 10);
    const cash = parseFloat($('sigCash').value);
    const universe = $('sigUniverse').value;
    const signal_date = $('sigDate').value || null;
    const posText = $('sigPositions').value.trim();

    const payload = {
      universe,
      signal_date,
      topk,
      cash,
      snapshot: cat.snapshot,
    };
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

    submitBtn.disabled = true;
    submitBtn.textContent = '正在计算信号…';
    try {
      const res = await api('signals/generate', payload);
      renderResult(res);
    } catch (err) {
      errEl.textContent = err.message || '信号生成失败';
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = '生成今日信号';
    }
  };
}
