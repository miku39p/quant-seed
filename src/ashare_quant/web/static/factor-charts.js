'use strict';

const CORR_MIN_SIGNALS = 2;
const CORR_MAX_SIGNALS = 10;
const MAX_ARCHIVE_COMPARE = 6;
const factorSession = new Map();
const FACTOR_SESSION_PREFIX = 'quant.factor.last.v1.';
const FACTOR_KIND_LABEL = {single: '单因子检验', corr: '多因子相关性'};
const ARCHIVE_COLORS = ['#0c6855', '#b63d29', '#2f5fa8', '#b7791f', '#7a4ba8', '#3b8c8c'];
const PENCIL_SVG = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">
  <path d="M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zM14 6l4 4M13 21h8"/></svg>`;
const factorFilter = {tab: 'single', favorite: false, query: ''};
const archivePicks = new Set();
const factorDraft = {single: null, corr: null};
let pendingFactorRun = null;

function readFactorSession(key) {
  if (!factorSession.has(key)) {
    let stored = null;
    try {
      stored = JSON.parse(sessionStorage.getItem(FACTOR_SESSION_PREFIX + key));
    } catch {}
    factorSession.set(key, stored);
  }
  return factorSession.get(key);
}

function saveFactorSession(key, value) {
  factorSession.set(key, value);
  try {
    sessionStorage.setItem(FACTOR_SESSION_PREFIX + key, JSON.stringify(value));
  } catch {}
}

function startFactorRun(mode, endpoint, payload) {
  const promise = api(endpoint, payload).then(result => {
    const entry = {payload, result};
    saveFactorSession(mode, entry);
    return entry;
  }).finally(() => { pendingFactorRun = null; });
  pendingFactorRun = {mode, payload, promise};
  return pendingFactorRun;
}

function restoreFactorFields(form, payload, names) {
  if (!payload) return;
  for (const name of names) {
    if (payload[name] != null) form.elements.namedItem(name).value = String(payload[name]);
  }
}

function factorFmt(v, digits = 4, signed = true) {
  if (v == null || !Number.isFinite(v)) return '—';
  const s = Number(v).toFixed(digits);
  return signed && v > 0 ? '+' + s : s;
}

function factorPct(v, signed = true) {
  if (v == null || !Number.isFinite(v)) return '—';
  const s = (v * 100).toFixed(2) + '%';
  return signed && v > 0 ? '+' + s : s;
}

function factorColorClass(v) {
  if (v == null || !Number.isFinite(v) || v === 0) return '';
  return v > 0 ? 'up' : 'down';
}

function archiveTime(value) {
  return String(value || '').replace('T', ' ').slice(0, 16);
}

function archiveFactors(a) {
  return a.factors.map(f => f.label).join('、');
}

function archiveParamText(params) {
  return Object.entries(params || {}).map(([k, v]) => `${k}=${v}`).join('，') || '默认参数';
}

async function factorApi(path, method, body, options) {
  if (!method) return api(path, undefined, undefined, options);
  return requestApi(path, {method, body, ...(options || {})});
}

function renderQuantileChart(hr) {
  const items = [
    ...hr.quantiles.map(q => ({ label: q.label, value: q.mean_return })),
    { label: '多空', value: hr.long_short.mean_return, ls: true },
  ];
  const valid = items.map(x => x.value).filter(v => v != null && Number.isFinite(v));
  if (!valid.length) return '<p class="empty">当前持有期缺少足够分组样本。</p>';

  const W = 640, H = 240, padL = 56, padR = 18, padT = 26, padB = 36;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxAbs = Math.max(0.0005, ...valid.map(v => Math.abs(v))) * 1.18;
  const yMin = Math.min(0, ...valid) < 0 ? -maxAbs : 0;
  const yMax = Math.max(0, ...valid) > 0 ? maxAbs : 0;
  const span = (yMax - yMin) || 0.001;
  const yOf = v => padT + ((yMax - v) / span) * plotH;
  const y0 = yOf(0);

  const step = plotW / items.length;
  const barW = Math.min(54, Math.max(16, step * 0.56));

  const gridVals = yMin < 0 && yMax > 0 ? [yMax, 0, yMin] : [yMax, (yMax + yMin) / 2, yMin];
  const grid = gridVals.map(v => {
    const y = yOf(v);
    const strong = Math.abs(v) < 1e-12;
    return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}"
      stroke="${strong ? '#9db0aa' : '#e6efeb'}" stroke-width="${strong ? 1.4 : 1}" ${strong ? '' : 'stroke-dasharray="3 3"'}/>
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="#617572">${factorPct(v, true)}</text>`;
  }).join('');

  const bars = items.map((item, i) => {
    const cx = padL + step * i + step / 2;
    const x = cx - barW / 2;
    const v = item.value;
    let rect = '';
    let valLabel = '';
    if (v != null && Number.isFinite(v)) {
      const yv = yOf(v);
      const top = Math.min(y0, yv);
      const h = Math.max(2, Math.abs(yv - y0));
      const fill = item.ls ? (v >= 0 ? '#0c6855' : '#4a6b65') : (v >= 0 ? '#b63d29' : '#087658');
      rect = `<rect x="${x.toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="4" fill="${fill}" opacity="${item.ls ? 0.92 : 0.86}"/>`;
      const ly = v >= 0 ? top - 6 : top + h + 13;
      valLabel = `<text x="${cx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" font-size="11" font-weight="600" fill="${fill}">${factorPct(v, true)}</text>`;
    }
    const divider = item.ls ? `<line x1="${(padL + step * i).toFixed(1)}" y1="${padT}" x2="${(padL + step * i).toFixed(1)}" y2="${H - padB}" stroke="#dfe8e4" stroke-dasharray="4 3"/>` : '';
    return `${divider}${rect}${valLabel}
      <text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="12" font-weight="${item.ls ? 650 : 500}" fill="#173632">${esc(item.label)}</text>`;
  }).join('');

  return `<svg class="factorChart" viewBox="0 0 ${W} ${H}" role="img" aria-label="分组平均收益柱状图">${grid}${bars}</svg>`;
}

function renderCumIcChart(hr) {
  const pts = hr.ic_series.filter(p => p.cum_rank_ic != null);
  if (pts.length < 2) return '<p class="empty">有效交易日不足 2 日，无法绘制累计 Rank IC 曲线。</p>';

  const W = 640, H = 230, padL = 52, padR = 18, padT = 20, padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const ricVals = pts.map(p => p.cum_rank_ic);
  const icVals = pts.map(p => p.cum_ic).filter(v => v != null);
  const allVals = [...ricVals, ...icVals, 0];
  let yMin = Math.min(...allVals);
  let yMax = Math.max(...allVals);
  const pad = Math.max(0.05, (yMax - yMin) * 0.12);
  yMin -= pad;
  yMax += pad;
  const span = (yMax - yMin) || 1;
  const xOf = i => padL + (i / (pts.length - 1)) * plotW;
  const yOf = v => padT + ((yMax - v) / span) * plotH;

  const ticks = [yMax - pad, 0, yMin + pad];
  const grid = ticks.map(v => {
    const y = yOf(v);
    const strong = Math.abs(v) < 1e-12;
    return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}"
      stroke="${strong ? '#9db0aa' : '#e6efeb'}" stroke-width="${strong ? 1.3 : 1}" ${strong ? '' : 'stroke-dasharray="3 3"'}/>
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="#617572">${v.toFixed(2)}</text>`;
  }).join('');

  const ricLine = pts.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.cum_rank_ic).toFixed(1)}`).join(' ');
  const icLine = pts.every(p => p.cum_ic != null)
    ? pts.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.cum_ic).toFixed(1)}`).join(' ')
    : '';

  const mid = Math.floor((pts.length - 1) / 2);
  const xLabels = [
    { i: 0, anchor: 'start' },
    { i: mid, anchor: 'middle' },
    { i: pts.length - 1, anchor: 'end' },
  ].map(({ i, anchor }) =>
    `<text x="${xOf(i).toFixed(1)}" y="${H - 10}" text-anchor="${anchor}" font-size="11" fill="#617572">${esc(pts[i].date)}</text>`
  ).join('');

  return `<svg class="factorChart" viewBox="0 0 ${W} ${H}" role="img" aria-label="累计 Rank IC 曲线">
    ${grid}
    ${icLine ? `<polyline fill="none" stroke="#9db7b0" stroke-width="1.6" stroke-dasharray="4 3" points="${icLine}"/>` : ''}
    <polyline fill="none" stroke="#0c6855" stroke-width="2.4" stroke-linejoin="round" points="${ricLine}"/>
    ${xLabels}
  </svg>
  <div class="factorLegend">
    <span><i style="background:#0c6855"></i>累计 Rank IC（期末 ${factorFmt(pts[pts.length - 1].cum_rank_ic, 3, true)}）</span>
    ${icLine ? `<span><i style="background:#9db7b0"></i>累计 Pearson IC（期末 ${factorFmt(pts[pts.length - 1].cum_ic, 3, true)}）</span>` : ''}
  </div>`;
}

function renderFactorBody(result, activeHorizon) {
  const hr = result.results[String(activeHorizon)];
  const f = result.factor;
  const cov = result.coverage;
  const monoText = h => {
    if (h.monotonicity == null) return '—';
    const tag = h.is_monotonic ? (h.monotonic_direction === 'ascending' ? ' 递增' : ' 递减') : '';
    return factorFmt(h.monotonicity, 2, true) + tag;
  };

  return `<section>
    <div class="row"><h2>持有期衰减对比</h2><small>点击任意行切换下方图表</small></div>
    <div class="tableWrap"><table class="factorTable">
      <thead><tr><th>持有期</th><th>有效日</th><th>IC 均值</th><th>Rank IC</th><th>Rank ICIR</th><th>Rank IC 胜率</th><th>多空收益</th><th>单调性</th></tr></thead>
      <tbody>
        ${result.horizons.map(h => {
          const item = result.results[String(h)];
          const active = h === activeHorizon;
          return `<tr data-horizon="${h}" class="${active ? 'selected' : ''}" tabindex="0" role="button" aria-pressed="${active}">
            <td><strong>${h} 日</strong></td>
            <td>${item.evaluated_days}</td>
            <td class="${factorColorClass(item.ic_mean)}">${factorFmt(item.ic_mean, 4, true)}</td>
            <td class="${factorColorClass(item.rank_ic_mean)}"><strong>${factorFmt(item.rank_ic_mean, 4, true)}</strong></td>
            <td class="${factorColorClass(item.rank_icir)}">${factorFmt(item.rank_icir, 2, true)}</td>
            <td>${factorPct(item.rank_ic_positive_ratio, false)}</td>
            <td class="${factorColorClass(item.long_short.mean_return)}">${factorPct(item.long_short.mean_return, true)}</td>
            <td>${monoText(item)}</td>
          </tr>`;
        }).join('')}
      </tbody>
    </table></div>
  </section>

  <div class="factorGrid">
    <section>
      <div class="row"><h2>分组平均收益（持有 ${activeHorizon} 日）</h2><small>G1 最低 → G${result.groups} 最高</small></div>
      ${renderQuantileChart(hr)}
      <small>共 ${hr.quantile_days} 个有效分组日。按信号日分组，缺少未来价格的股票不参与组内平均。累计值按持有期折算，仅供比较。</small>
      <div class="tableWrap"><table class="factorTable compact">
        <thead><tr><th>分组</th><th>平均收益</th><th>胜率</th><th>估算累计</th><th>日均股数</th></tr></thead>
        <tbody>
          ${hr.quantiles.map(q => `<tr>
            <td><strong>${esc(q.label)}</strong></td>
            <td class="${factorColorClass(q.mean_return)}">${factorPct(q.mean_return, true)}</td>
            <td>${factorPct(q.win_rate, false)}</td>
            <td class="${factorColorClass(q.cum_return)}">${factorPct(q.cum_return, true)}</td>
            <td>${q.avg_count ?? '—'}</td>
          </tr>`).join('')}
          <tr class="lsRow">
            <td><strong>多空</strong></td>
            <td class="${factorColorClass(hr.long_short.mean_return)}"><strong>${factorPct(hr.long_short.mean_return, true)}</strong></td>
            <td>${factorPct(hr.long_short.win_rate, false)}</td>
            <td class="${factorColorClass(hr.long_short.cum_return)}">${factorPct(hr.long_short.cum_return, true)}</td>
            <td>—</td>
          </tr>
        </tbody>
      </table></div>
    </section>

    <section>
      <div class="row"><h2>累计 Rank IC 曲线（持有 ${activeHorizon} 日）</h2><small>共 ${hr.evaluated_days} 个有效交易日</small></div>
      ${renderCumIcChart(hr)}
      <div class="list factorMeta">
        <p><strong>收益口径：</strong>${esc(result.entry_rule)}</p>
        <p><strong>表达式：</strong><code>${esc(f.expression)}</code></p>
        <p><strong>样本覆盖：</strong>区间共 ${cov.trading_days} 个交易日，历史成分日均 ${cov.avg_constituents} 只（总计 ${num(cov.total_constituent_days)} 股日）；因子有效率 ${factorPct(cov.factor_valid_ratio, false)}（缺失 ${num(cov.factor_missing_days)} 股日）；当前持有期标签有效率 ${factorPct(hr.label_valid_ratio, false)}，双端有效配对 ${factorPct(hr.paired_valid_ratio, false)}（缺失 ${num(hr.missing_count)} 股日，含快照末尾无法计算未来收益的样本）。</p>
      </div>
    </section>
  </div>`;
}

function corrColor(v) {
  if (v == null || !Number.isFinite(v)) return '';
  const a = Math.min(1, Math.abs(v)) * 0.55;
  return v >= 0 ? `background:rgba(182,61,41,${a.toFixed(3)});color:${a > 0.38 ? '#fff' : 'inherit'}`
    : `background:rgba(8,118,88,${a.toFixed(3)});color:${a > 0.38 ? '#fff' : 'inherit'}`;
}

function renderCorrelation(result, kind) {
  const labels = result.items.map(x => x.label);
  const matrix = kind === 'rank' ? result.rank_corr : result.pearson_corr;
  const missing = result.pairs.filter(p => !p.overlap_days).length;
  const banner = result.high_correlation.length
    ? `<div class="corrWarning" role="status"><strong>发现 ${result.high_correlation.length} 组高相关（|Rank 相关| ≥ ${result.threshold}）</strong>
        <ul>${result.high_correlation.map(h => `<li>${esc(h.message)}</li>`).join('')}</ul></div>`
    : missing ? '<div class="corrWarning" role="status">部分组合没有可计算相关性的交易日，矩阵以「—」标记。其余组合未达到高相关阈值。</div>'
    : `<div class="corrOk" role="status">未发现 |Rank 相关| ≥ ${result.threshold} 的高相关组合。</div>`;
  return `<section>
    <div class="row"><h2>相关性矩阵</h2><div id="corrKind" role="group" aria-label="相关系数类型">
      <button type="button" data-kind="rank" aria-pressed="${kind === 'rank'}">Rank 相关</button>
      <button type="button" data-kind="pearson" aria-pressed="${kind === 'pearson'}">Pearson 相关</button></div></div>
    <p>${esc(result.universe_title)} · ${esc(result.actual_start)} 至 ${esc(result.actual_end)} · ${result.trading_days} 个交易日 · 快照 ${esc(result.snapshot)}</p>
    ${banner}
    <div class="tableWrap"><table class="corrTable"><thead><tr><th></th>
      ${labels.map((l, i) => `<th>${i + 1}. ${esc(l)}</th>`).join('')}</tr></thead><tbody>
      ${matrix.map((row, i) => `<tr><th>${i + 1}. ${esc(labels[i])}</th>${row.map((v, j) =>
        `<td style="${i === j ? '' : corrColor(v)}">${v == null ? '—' : v.toFixed(2)}</td>`).join('')}</tr>`).join('')}
    </tbody></table></div>
    <div class="tableWrap"><table class="factorTable compact"><thead><tr><th>组合</th><th>Rank 相关</th><th>Pearson 相关</th><th>重叠交易日</th><th>日均重叠股数</th></tr></thead><tbody>
      ${result.pairs.map(p => `<tr><td>${esc(labels[p.i])} × ${esc(labels[p.j])}</td>
        <td>${factorFmt(p.rank_corr_mean, 2, true)}</td><td>${factorFmt(p.pearson_corr_mean, 2, true)}</td>
        <td>${p.overlap_days}</td><td>${p.avg_overlap_stocks ?? '—'}</td></tr>`).join('')}
    </tbody></table></div>
    <div class="list factorMeta">${result.items.map((x, i) => `<p>${i + 1}. ${esc(x.label)}（${esc(x.key)}，有效率 ${factorPct(x.valid_ratio, false)}）</p>`).join('')}
      <p>每个交易日在当日历史成分股中，对两项都有效的股票计算截面相关系数，再对有效交易日取平均。红色表示正相关，绿色表示负相关，颜色越深相关越强。</p></div>
  </section>`;
}

function renderStrategyDetails(item) {
  const formula = item.formula || item.expression;
  const params = Object.entries(item.parameters || {}).map(([key, spec]) =>
    `<li>${esc(spec.title || key)}${spec.default != null ? ' · 默认 ' + esc(spec.default) : ''}
      ${spec.description ? `<small>${esc(spec.description)}</small>` : ''}</li>`).join('');
  return `<article class="strategyCard">
    ${item.style ? `<span class="pill">${esc(item.style)}</span>` : ''}
    ${item.description ? `<p>${esc(item.description)}</p>` : ''}
    ${formula ? `<p class="strategyFormula"><strong>评分公式</strong><code>${esc(formula)}</code></p>` : ''}
    ${item.logic ? `<p><strong>选股逻辑</strong> ${esc(item.logic)}</p>` : ''}
    ${params ? `<p><strong>参数</strong></p><ul class="strategyParams">${params}</ul>` : ''}
    ${item.risk ? `<p class="strategyRisk"><strong>风险提示</strong> ${esc(item.risk)}</p>` : ''}
  </article>`;
}

// ---------- 跨区间对比页 ----------

function compareTable(cmp) {
  const head = ['项目', ...cmp.records.map((r, i) => '<span class="compareDot" style="background:' + ARCHIVE_COLORS[i % ARCHIVE_COLORS.length] + '"></span>' + (i + 1) + '. <a href="#factor/archive/' + r.id + '">' + esc(r.name) + '</a>')];
  const rows = [];
  for (const s of cmp.settings) {
    rows.push(['<strong>' + esc(s.label) + '</strong>' + (s.differs ? ' <small class="diffTag">不同</small>' : ''),
      ...s.values.map(v => s.differs ? '<span class="diffValue">' + esc(v) + '</span>' : esc(v))]);
  }
  for (const m of cmp.metrics) {
    rows.push(['<strong>' + esc(m.label) + '</strong>', ...m.values.map((v, i) => {
      let text;
      if (m.key === 'horizon') text = v + ' 日';
      else if (['win_rate', 'long_short', 'coverage'].includes(m.key)) text = factorPct(v, m.key === 'long_short');
      else text = factorFmt(v, ['rank_icir', 'icir', 'monotonicity'].includes(m.key) ? 2 : 4, true);
      const cls = m.key === 'horizon' ? '' : factorColorClass(v);
      return m.best?.includes(i) ? '<mark title="此项最佳">' + text + '</mark>' : '<span class="' + cls + '">' + text + '</span>';
    })]);
  }
  rows.push(['<strong>备注</strong>', ...cmp.records.map(r => r.note ? esc(r.note) : '—')]);
  return table(head, rows);
}

function chartFrame(values, W, H, padL, padR, padT, padB, pct) {
  const valid = values.filter(v => v != null && Number.isFinite(v));
  let yMin = Math.min(0, ...valid), yMax = Math.max(0, ...valid);
  const pad = Math.max(pct ? 0.0005 : 0.005, (yMax - yMin) * 0.15);
  if (yMin < 0) yMin -= pad;
  if (yMax > 0) yMax += pad;
  const span = (yMax - yMin) || 1;
  const yOf = v => padT + ((yMax - v) / span) * (H - padT - padB);
  const ticks = [yMax - (yMax > 0 ? pad : 0), 0, yMin + (yMin < 0 ? pad : 0)];
  const grid = [...new Set(ticks)].map(v => {
    const y = yOf(v), strong = Math.abs(v) < 1e-12;
    return '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="' + (strong ? '#9db0aa' : '#e6efeb') + '" stroke-width="' + (strong ? 1.3 : 1) + '" ' + (strong ? '' : 'stroke-dasharray="3 3"') + '/>' +
      '<text x="' + (padL - 8) + '" y="' + (y + 4).toFixed(1) + '" text-anchor="end" font-size="11" fill="#617572">' + (pct ? factorPct(v, true) : v.toFixed(3)) + '</text>';
  }).join('');
  return {yOf, grid, valid};
}

function renderDecayCompareChart(cmp) {
  const labels = cmp.decay.map(d => d.horizon + ' 日');
  const series = cmp.records.map((r, i) => ({color: ARCHIVE_COLORS[i % ARCHIVE_COLORS.length], values: cmp.decay.map(d => d.rank_ic[i])}));
  const W = 640, H = 250, padL = 60, padR = 18, padT = 20, padB = 36;
  const {yOf, grid, valid} = chartFrame(series.flatMap(s => s.values), W, H, padL, padR, padT, padB, false);
  if (!valid.length) return '<p class="empty">所选记录缺少可比较的持有期结果。</p>';
  const step = (W - padL - padR) / labels.length;
  const n = series.length, barW = Math.min(26, Math.max(6, (step * 0.7) / n));
  const y0 = yOf(0);
  const bars = labels.map((label, x) => {
    const left = padL + step * x + (step - barW * n) / 2;
    return series.map((s, i) => {
      const v = s.values[x];
      if (v == null || !Number.isFinite(v)) return '';
      const yv = yOf(v), top = Math.min(y0, yv), h = Math.max(2, Math.abs(yv - y0));
      return '<rect x="' + (left + i * barW).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + Math.max(2, barW - 1.5).toFixed(1) + '" height="' + h.toFixed(1) + '" rx="2" fill="' + s.color + '" opacity="0.88"><title>' + (i + 1) + '. ' + esc(cmp.records[i].name) + '：' + factorFmt(v, 4, true) + '</title></rect>';
    }).join('') + '<text x="' + (padL + step * x + step / 2).toFixed(1) + '" y="' + (H - 12) + '" text-anchor="middle" font-size="12" fill="#173632">' + esc(label) + '</text>';
  }).join('');
  return '<svg class="factorChart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="各持有期 Rank IC 对比">' + grid + bars + '</svg>';
}

function renderQuantileCompareChart(cmp) {
  const series = cmp.quantiles.map((q, i) => ({color: ARCHIVE_COLORS[i % ARCHIVE_COLORS.length], points: q.values.map(v => ({x: v.position, v: v.mean_return, label: 'G' + v.group}))}));
  const W = 640, H = 250, padL = 60, padR = 18, padT = 20, padB = 36;
  const {yOf, grid, valid} = chartFrame(series.flatMap(s => s.points.map(p => p.v)), W, H, padL, padR, padT, padB, true);
  if (!valid.length) return '<p class="empty">所选记录缺少分组收益。</p>';
  const xOf = pos => padL + pos * (W - padL - padR);
  const lines = series.map((s, i) => {
    const pts = s.points.filter(p => p.v != null && Number.isFinite(p.v));
    if (!pts.length) return '';
    return '<polyline fill="none" stroke="' + s.color + '" stroke-width="2.4" stroke-linejoin="round" points="' + pts.map(p => xOf(p.x).toFixed(1) + ',' + yOf(p.v).toFixed(1)).join(' ') + '"/>' +
      pts.map(p => '<circle cx="' + xOf(p.x).toFixed(1) + '" cy="' + yOf(p.v).toFixed(1) + '" r="3.6" fill="' + s.color + '"><title>' + (i + 1) + '. ' + esc(p.label) + ' ' + factorPct(p.v, true) + '</title></circle>').join('');
  }).join('');
  const axis = [[0, '最低组', 'start'], [0.5, '中间组', 'middle'], [1, '最高组', 'end']].map(([x, label, anchor]) =>
    '<text x="' + xOf(x).toFixed(1) + '" y="' + (H - 12) + '" text-anchor="' + anchor + '" font-size="12" fill="#173632">' + label + '</text>').join('');
  return '<svg class="factorChart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="分组平均收益对比">' + grid + lines + axis + '</svg>';
}

function compareLegend(cmp, extra) {
  return '<div class="factorLegend">' + cmp.records.map((r, i) =>
    '<span><i style="background:' + ARCHIVE_COLORS[i % ARCHIVE_COLORS.length] + '"></i>' + (i + 1) + '. ' + esc(r.name) + (extra ? extra(i) : '') + '</span>').join('') + '</div>';
}

