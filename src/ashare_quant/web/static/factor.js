'use strict';

const CORR_MIN_SIGNALS = 2;
const CORR_MAX_SIGNALS = 10;
const MAX_ARCHIVE_COMPARE = 6;
const factorSession = new Map();
const FACTOR_SESSION_PREFIX = 'quant.factor.last.v1.';
const FACTOR_KIND_LABEL = {single: '单因子检验', corr: '多因子相关性'};
const ARCHIVE_COLORS = ['#0c6855', '#b63d29', '#2f5fa8', '#b7791f', '#7a4ba8', '#3b8c8c'];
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

async function factorApi(path, method, body) {
  if (!method) return api(path);
  const response = await fetch('/api/' + path, {
    method, headers: {'Content-Type': 'application/json', 'X-Quant-Seed': '1'},
    body: JSON.stringify(body ?? {}),
  });
  if (!response.headers.get('Content-Type')?.includes('application/json')) throw Error('连接中断或登录已过期，请刷新页面');
  const data = await response.json();
  if (!response.ok) throw Error(data.error || '请求失败');
  return data;
}

function editArchive(record, done) {
  const dialog = $('factorEditor');
  const name = $('factorArchiveName'), note = $('factorArchiveNote'), error = $('factorEditorError');
  name.value = record.name || '';
  name.placeholder = record.default_name || '';
  note.value = record.note || '';
  error.textContent = '';
  $('cancelFactorEdit').onclick = () => dialog.close();
  dialog.querySelector('form').onsubmit = async event => {
    event.preventDefault();
    $('saveFactorEdit').disabled = true;
    try {
      const updated = await factorApi('factor/archive/' + record.id, 'PATCH', {name: name.value, note: note.value});
      dialog.close();
      done(updated);
    } catch (e) { error.textContent = e.message; }
    finally { $('saveFactorEdit').disabled = false; }
  };
  dialog.showModal();
}

function confirmArchiveDelete(a, done) {
  const dialog = $('caseOptions');
  const blocked = a.favorite ? '请先取消收藏，再删除记录。' : '';
  dialog.innerHTML = `<h2 id="optionTitle">删除${esc(FACTOR_KIND_LABEL[a.kind])}记录？</h2>
    <p>${esc(a.name)}</p>
    <p>${esc(a.universe_title)} · ${esc(a.actual_start)} 至 ${esc(a.actual_end)} · ${esc(archiveTime(a.created))} 归档</p>
    <p class="deleteInfo">${blocked || '将删除这条记录的完整结果、名称和备注。删除后无法恢复。'}</p>
    <p role="alert" class="error" id="deleteError"></p>
    <div class="row"><button id="dismiss" autofocus>取消</button>
      ${blocked ? '' : '<button class="confirmDelete" id="removeResult">确认删除</button>'}</div>`;
  $('dismiss').onclick = () => dialog.close();
  const action = $('removeResult');
  if (action) action.onclick = async () => {
    action.disabled = true;
    try {
      await factorApi('factor/archive/' + a.id, 'DELETE');
      dialog.close();
      archivePicks.delete(a.id);
      done();
    } catch (error) {
      if (dialog.open) { $('deleteError').textContent = error.message; action.disabled = false; }
      else notice(error.message);
    }
  };
  const row = page.querySelector('.swipe[data-archive="' + a.id + '"]');
  if (row) reveal(row, false);
  dialog.showModal();
}

function reuseArchiveParams(a) {
  if (a.kind === 'single') {
    factorDraft.single = {
      key: a.factor_key,
      params: a.params || {},
      universe: a.universe,
      start: a.start,
      end: a.end,
      horizons: (a.horizons || []).join(','),
      groups: a.groups,
    };
    location.hash = '#factor/new/single';
  } else {
    factorDraft.corr = {
      items: (a.factors || []).map(f => ({key: f.key, params: f.params || {}})),
      universe: a.universe,
      start: a.start,
      end: a.end,
      threshold: a.threshold,
    };
    location.hash = '#factor/new/corr';
  }
}

// ---------- 图表与结果渲染 ----------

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

// ---------- 因子管理列表页（与回测管理同构） ----------

const PENCIL_SVG = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">
  <path d="M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zM14 6l4 4M13 21h8"/></svg>`;

function factorRecordCard(a) {
  const isSingle = a.kind === 'single';
  const badge = isSingle
    ? `<span class="pill">持有 ${a.horizon} 日</span>`
    : `<span class="pill ${a.high_corr_count ? 'incomplete' : ''}">${a.high_corr_count ? a.high_corr_count + ' 组高相关' : '无高相关'}</span>`;
  const bodyTitle = isSingle
    ? `<div class="caseTitle">
        <h3>${esc(a.factors[0]?.label || a.factor_key || a.name)}</h3>
        <small>${esc(archiveParamText(a.params))} · ${a.groups} 组</small>
        <small>ICIR ${factorFmt(a.rank_icir, 2, true)} · 多空 ${factorPct(a.long_short, true)} · 胜率 ${factorPct(a.win_rate, false)}</small>
      </div>
      <div class="caseReturn"><small>Rank IC</small><strong class="${factorColorClass(a.rank_ic_mean)}">${factorFmt(a.rank_ic_mean, 4, true)}</strong></div>`
    : `<div class="caseTitle">
        <h3>${esc(archiveFactors(a))}</h3>
        <small>${a.factors.length} 项信号 · ${a.pair_count} 组配对 · 高相关阈值 ≥ ${a.threshold}</small>
      </div>
      <div class="caseReturn"><small>最大 |Rank 相关|</small><strong class="${a.high_corr_count ? 'down' : ''}">${a.max_abs_corr == null ? '—' : a.max_abs_corr.toFixed(2)}</strong></div>`;
  const pick = isSingle
    ? `<label class="check"><input type="checkbox" data-archive-pick="${a.id}" aria-label="对比 ${esc(a.name)}" ${archivePicks.has(a.id) ? 'checked' : ''}>对比</label>`
    : '';
  return `<section class="experiment" data-archive-card="${a.id}">
    <div class="runHeader">
      <div class="runTop">
        <h2 class="runName" title="${esc(a.name)}">${esc(a.name)}</h2>
        <button type="button" class="subtle renameRun" data-archive-edit="${a.id}" aria-label="编辑名称和备注">${PENCIL_SVG}</button>
      </div>
      <div class="runDates"><span>检验区间</span><time>${esc(a.actual_start)}</time> 至 <time>${esc(a.actual_end)}</time></div>
      <div class="runMeta"><small>股票池 ${esc(a.universe_title)}</small><small>归档于 ${esc(archiveTime(a.created))}</small>${badge}</div>
    </div>
    ${a.note ? `<p class="note">${esc(a.note)}</p>` : ''}
    <div class="swipe" data-archive="${a.id}">
      <button type="button" class="removeCase" data-archive-delete="${a.id}" tabindex="-1" aria-hidden="true">删除</button>
      <div class="swipeSurface">
        <a class="caseLink" href="#factor/archive/${a.id}">${bodyTitle}<span aria-hidden="true">›</span></a>
        <div class="caseTools">${pick}
          <button type="button" class="subtle" data-archive-copy="${a.id}">复用参数</button>
          <button type="button" class="subtle star" aria-pressed="${a.favorite}" data-archive-fav="${a.id}">${a.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
          <button type="button" class="subtle caseMore" aria-label="删除 ${esc(a.name)}" data-archive-more="${a.id}">•••</button>
        </div>
      </div>
    </div>
  </section>`;
}

function archivePickBar() {
  const n = archivePicks.size;
  return `<div id="archivePickBar" ${n ? '' : 'hidden'}>
    <span id="archivePicked" aria-live="polite">${n === 1 ? '已选 1 条，再选 1 条' : `已选 ${n} / ${MAX_ARCHIVE_COMPARE} 条`}</span>
    <button type="button" class="subtle" id="archiveClearPicks">清空</button>
    <button type="button" class="primary" id="archiveComparePicks" ${n < 2 ? 'disabled' : ''}>开始对比</button>
  </div>`;
}

const labState = {catalog: null, draft: null, editingId: null, preview: ''};

function labHelp(text) {
  return text ? `<small class="strategyHint">${esc(text)}</small>` : '';
}

function labParamText(parameters) {
  const entries = Object.entries(parameters || {});
  return entries.length
    ? entries.map(([name, item]) => `${item.title || name}=${item.default}`).join(' · ')
    : '无可调参数';
}

function labFactorCard(cat, item) {
  const direction = cat.directions[item.direction]?.title || item.direction;
  const params = Object.keys(item.parameters || {});
  return `<section class="experiment" data-lab-card="${item.id}">
    <div class="runHeader">
      <div class="runTop">
        <h2 class="runName" title="${esc(item.title)}">${esc(item.title)}</h2>
        <button type="button" class="subtle renameRun" data-lab-edit="${item.id}" aria-label="编辑 ${esc(item.title)}">${PENCIL_SVG}</button>
      </div>
      <div class="runDates">${item.description ? esc(item.description) : '&nbsp;'}</div>
      <div class="runMeta"><small>${esc(direction)}</small><small>保存于 ${esc(archiveTime(item.updated || item.created))}</small><span class="pill">${params.length} 个参数</span></div>
    </div>
    <div class="swipe" data-lab="${item.id}">
      <button type="button" class="removeCase" data-lab-delete="${item.id}" tabindex="-1" aria-hidden="true">删除</button>
      <div class="swipeSurface">
        <a class="caseLink" href="#factor/lab/${item.id}">
          <div class="caseTitle">
            <h3>${esc(item.formula)}</h3>
            <small>${esc(labParamText(item.parameters))}</small>
          </div>
          <span aria-hidden="true">›</span>
        </a>
        <div class="caseTools">
          <a href="#factor/new/single" data-lab-test="${esc(item.key)}">去检验</a>
          <button type="button" class="subtle star" aria-pressed="${item.favorite}" data-lab-fav="${item.id}">${item.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
          <button type="button" class="subtle caseMore" aria-label="删除 ${esc(item.title)}" data-lab-more="${item.id}">•••</button>
        </div>
      </div>
    </div>
  </section>`;
}

function confirmLabDelete(item, done) {
  const dialog = $('caseOptions');
  const blocked = item.favorite ? '请先取消收藏，再删除这个因子。' : '';
  dialog.innerHTML = `<h2 id="optionTitle">删除自定义因子？</h2>
    <p>${esc(item.title)}</p>
    <p>${esc(item.key)} · ${esc(item.formula)}</p>
    <p class="deleteInfo">${blocked || '已完成的检验记录仍会保留。删除后无法恢复。'}</p>
    <p role="alert" class="error" id="deleteError"></p>
    <div class="row"><button id="dismiss" autofocus>取消</button>
      ${blocked ? '' : '<button class="confirmDelete" id="removeResult">确认删除</button>'}</div>`;
  $('dismiss').onclick = () => dialog.close();
  const action = $('removeResult');
  if (action) action.onclick = async () => {
    action.disabled = true;
    try {
      await factorApi('factor/lab/' + item.id, 'DELETE', {});
      dialog.close();
      done();
    } catch (error) {
      if (dialog.open) { $('deleteError').textContent = error.message; action.disabled = false; }
      else notice(error.message);
    }
  };
  dialog.showModal();
}

function labClone(value) {
  return JSON.parse(JSON.stringify(value));
}

function labDefaultDraft(cat) {
  return {
    title: '',
    description: '',
    direction: 'high',
    tree: labClone(cat.default_tree),
    parameters: labClone(cat.default_parameters),
  };
}

function labNodeAt(tree, path) {
  return path.reduce((node, index) => node.args[index], tree);
}

function labSetNode(draft, path, node) {
  if (!path.length) {
    draft.tree = node;
    return;
  }
  labNodeAt(draft.tree, path.slice(0, -1)).args[path[path.length - 1]] = node;
}

function labEnsureParam(draft, cat, name, type) {
  if (Object.hasOwn(draft.parameters, name)) return name;
  if (name === 'lookback' && cat.default_parameters.lookback) {
    draft.parameters.lookback = labClone(cat.default_parameters.lookback);
    return 'lookback';
  }
  draft.parameters[name] = {
    title: name,
    description: '',
    type,
    minimum: type === 'integer' ? 1 : 0,
    maximum: type === 'integer' ? 250 : 1,
    default: type === 'integer' ? 20 : 0.5,
  };
  return name;
}

function labDefaultArg(arg, draft, cat) {
  if (arg.kind === 'window' || arg.kind === 'lag') {
    const name = Object.keys(draft.parameters).find(key => draft.parameters[key].type === 'integer')
      || labEnsureParam(draft, cat, 'lookback', 'integer');
    return {kind: 'param', name};
  }
  if (arg.kind === 'quantile') return {kind: 'number', value: 0.5};
  return {kind: 'field', name: '$close'};
}

function labDefaultNode(kind, draft, cat, expect) {
  if (expect !== 'expr') {
    if (kind === 'param') {
      const type = expect === 'quantile' ? 'number' : 'integer';
      const name = Object.keys(draft.parameters).find(key => draft.parameters[key].type === type)
        || labEnsureParam(draft, cat, type === 'integer' ? 'lookback' : 'quantile', type);
      return {kind: 'param', name};
    }
    return {kind: 'number', value: expect === 'quantile' ? 0.5 : 20};
  }
  if (kind === 'field') return {kind: 'field', name: '$close'};
  if (kind === 'number') return {kind: 'number', value: 1};
  if (kind === 'param') {
    const name = Object.keys(draft.parameters)[0] || labEnsureParam(draft, cat, 'lookback', 'integer');
    return {kind: 'param', name};
  }
  const tree = labClone(cat.default_tree);
  labEnsureParam(draft, cat, 'lookback', 'integer');
  return tree;
}

function labKindOptions(expect) {
  return expect === 'expr' ? ['field', 'number', 'param', 'call'] : ['number', 'param'];
}

function labOperatorOptions(cat, selected) {
  const groups = {};
  for (const [name, item] of Object.entries(cat.operators)) {
    (groups[item.group] ||= []).push([name, item]);
  }
  return Object.entries(groups).map(([group, items]) =>
    `<optgroup label="${esc(group)}">${items.map(([name, item]) =>
      `<option value="${esc(name)}" ${name === selected ? 'selected' : ''}>${esc(item.title)}（${esc(name)}）</option>`
    ).join('')}</optgroup>`
  ).join('');
}

function labRenderNode(cat, draft, node, path, expect, argMeta) {
  const kinds = labKindOptions(expect);
  const kind = kinds.includes(node.kind) ? node.kind : kinds[0];
  const pathKey = path.join('-') || 'root';
  const kindHelp = cat.node_kinds[kind];
  let valueLabel = '';
  let valueControl = '';
  let hint = kindHelp.description;
  let children = '';
  if (kind === 'field') {
    const field = cat.fields[node.name] ? node.name : '$close';
    valueLabel = '行情字段';
    valueControl = `<select data-lab-field="${pathKey}">${Object.entries(cat.fields).map(([name, item]) =>
      `<option value="${esc(name)}" ${name === field ? 'selected' : ''}>${esc(item.title)} ${esc(name)}</option>`).join('')}</select>`;
    hint = cat.fields[field].description;
  } else if (kind === 'number') {
    valueLabel = '常数值';
    valueControl = `<input data-lab-number="${pathKey}" type="number" step="any" value="${esc(node.value ?? 1)}">`;
    hint = expect === 'window' ? '窗口必须是正整数，表示回看多少个交易日。'
      : expect === 'lag' ? '回看天数必须是正整数，表示向前取多少个交易日。'
      : expect === 'quantile' ? '分位点是 0 到 1 之间的小数。'
      : '固定数字，例如阈值、倍数或乘方次数。';
  } else if (kind === 'param') {
    const names = Object.keys(draft.parameters);
    const current = names.includes(node.name) ? node.name : names[0] || '';
    const meta = draft.parameters[current];
    valueLabel = '参数名';
    valueControl = `<select data-lab-param="${pathKey}">${names.map(name =>
      `<option value="${esc(name)}" ${name === current ? 'selected' : ''}>${esc(draft.parameters[name].title || name)}（${esc(name)}）</option>`).join('')}</select>`;
    hint = meta?.description || cat.node_kinds.param.description;
  } else {
    const op = cat.operators[node.op] ? node.op : 'Mean';
    const spec = cat.operators[op];
    valueLabel = '运算';
    valueControl = `<select data-lab-op="${pathKey}">${labOperatorOptions(cat, op)}</select>`;
    hint = spec.description;
    children = spec.args.map((arg, index) => {
      const child = node.args?.[index] || labDefaultArg(arg, draft, cat);
      return labRenderNode(cat, draft, child, path.concat(index), arg.kind, arg);
    }).join('');
  }
  return `<div class="signal labNode${path.length ? ' labChild' : ''} ${path.length >= 2 && path.length % 2 === 0 ? 'labToneDark' : ''}" data-lab-node="${pathKey}" data-lab-expect="${esc(expect)}">
    ${argMeta ? `<div class="row"><strong>${esc(argMeta.title)}</strong><small>${esc(argMeta.description)}</small></div>` : ''}
    <div class="fields">
      <label>类型
        <select data-lab-kind="${pathKey}">${kinds.map(item =>
          `<option value="${item}" ${item === kind ? 'selected' : ''}>${esc(cat.node_kinds[item].title)}</option>`).join('')}</select>
      </label>
      <label>${esc(valueLabel)}${valueControl}${labHelp(hint)}</label>
    </div>
    ${children}
  </div>`;
}

function labRenderCanvas(cat, draft, node, path, expect, argMeta) {
  const pathKey = path.join('-') || 'root';
  const label = node.kind === 'param' && draft.parameters[node.name]
    ? {type: cat.node_kinds.param.title, title: draft.parameters[node.name].title || node.name, detail: node.name}
    : node.kind === 'field'
      ? {type: cat.node_kinds.field.title, title: cat.fields[node.name]?.title || node.name, detail: node.name}
      : node.kind === 'number'
        ? {type: cat.node_kinds.number.title, title: String(node.value ?? 1), detail: expect === 'quantile' ? '分位点' : '固定数值'}
        : {type: cat.node_kinds.call.title, title: cat.operators[node.op]?.title || node.op, detail: cat.operators[node.op]?.description || node.op};
  const children = node.kind === 'call' && cat.operators[node.op]
    ? cat.operators[node.op].args.map((arg, index) => labRenderCanvas(
      cat, draft, node.args?.[index] || labDefaultArg(arg, draft, cat), path.concat(index), arg.kind, arg)).join('')
    : '';
  return `<div class="labCanvasBranch${path.length ? ' labCanvasChild' : ''}">
    <button type="button" class="labCanvasNode" data-lab-edit="${pathKey}" data-lab-expect="${esc(expect)}">
      <span class="labCanvasNodeMeta">${argMeta ? esc(argMeta.title) : '根节点'} · ${esc(label.type)}</span>
      <strong>${esc(label.title)}</strong><small>${esc(label.detail)}</small><span class="labCanvasEdit">编辑　›</span>
    </button>
    ${children ? `<div class="labCanvasChildren">${children}</div>` : ''}
  </div>`;
}

function labCollectDraft() {
  const draft = labState.draft;
  draft.title = $('labTitle')?.value ?? draft.title;
  draft.description = $('labDescription')?.value ?? draft.description;
  draft.direction = $('labDirection')?.value ?? draft.direction;
  document.querySelectorAll('[data-lab-param-name]').forEach(input => {
    const old = input.dataset.labParamName;
    if (!Object.hasOwn(draft.parameters, old)) return;
    const item = draft.parameters[old];
    const card = input.closest('[data-lab-param-card]');
    const read = field => card.querySelector('[data-lab-param-' + field + ']').value.trim();
    item.title = read('title') || item.title;
    item.description = read('desc');
    item.type = read('type');
    for (const [key,field] of [['default','default'],['minimum','min'],['maximum','max']]) {
      const value = read(field);
      if (value === '') delete item[key];
      else item[key] = Number(value);
    }
  });
  return draft;
}

function labRenameParam(draft, oldName, newName) {
  if (newName === oldName || !Object.hasOwn(draft.parameters, oldName)) return;
  if (!/^[a-z][a-z0-9_]{0,31}$/.test(newName) || Object.hasOwn(draft.parameters, newName)) {
    notice('参数名须以小写字母开头，仅含小写字母、数字和下划线，最多 32 个字符，且不能重复。');
    return;
  }
  draft.parameters[newName] = draft.parameters[oldName];
  delete draft.parameters[oldName];
  const walk = node => {
    if (node.kind === 'param' && node.name === oldName) node.name = newName;
    (node.args || []).forEach(walk);
  };
  walk(draft.tree);
}

function labRenderParams(cat, draft) {
  const entries = Object.entries(draft.parameters);
  if (!entries.length) return `<p class="muted">当前公式没有可调参数。窗口类运算默认会加入 lookback。</p>`;
  return entries.map(([name, item]) => `<div class="labParamCard" data-lab-param-card="${esc(name)}">
    <div class="row">
      <div><strong>${esc(item.title || name)}</strong><small>${esc(name)}</small></div>
      <button type="button" class="subtle" data-lab-param-remove="${esc(name)}">删除</button>
    </div>
    <div class="fields">
      <label title="${esc(cat.param_fields.name.description)}">${esc(cat.param_fields.name.title)}<input data-lab-param-name="${esc(name)}" value="${esc(name)}"></label>
      <label title="${esc(cat.param_fields.title.description)}">${esc(cat.param_fields.title.title)}<input data-lab-param-title="${esc(name)}" value="${esc(item.title || '')}"></label>
      <label title="${esc(cat.param_fields.type.description)}">${esc(cat.param_fields.type.title)}<select data-lab-param-type="${esc(name)}">
        <option value="integer" ${item.type === 'integer' ? 'selected' : ''}>整数</option>
        <option value="number" ${item.type === 'number' ? 'selected' : ''}>小数</option>
      </select></label>
      <label title="${esc(cat.param_fields.default.description)}">${esc(cat.param_fields.default.title)}<input data-lab-param-default="${esc(name)}" type="number" step="any" value="${esc(item.default ?? '')}"></label>
      <label title="${esc(cat.param_fields.minimum.description)}">${esc(cat.param_fields.minimum.title)}<input data-lab-param-min="${esc(name)}" type="number" step="any" value="${esc(item.minimum ?? '')}"></label>
      <label title="${esc(cat.param_fields.maximum.description)}">${esc(cat.param_fields.maximum.title)}<input data-lab-param-max="${esc(name)}" type="number" step="any" value="${esc(item.maximum ?? '')}"></label>
    </div>
    <label title="${esc(cat.param_fields.description.description)}">${esc(cat.param_fields.description.title)}<input data-lab-param-desc="${esc(name)}" value="${esc(item.description || '')}" placeholder="可不填"></label>
  </div>`).join('');
}

function labPayload(draft) {
  return {
    title: draft.title.trim(),
    description: draft.description.trim(),
    direction: draft.direction,
    tree: draft.tree,
    parameters: draft.parameters,
  };
}

function renderFactorLabList(cat, query = '', favoriteOnly = false) {
  const box = $('factorLab');
  if (!box) return [];
  labState.catalog = cat;
  const words = managementWords(query);
  const saved = (cat.factors || []).filter(item => (!favoriteOnly || item.favorite) && words.every(word =>
    [item.title, item.key, item.formula, item.description, labParamText(item.parameters)].join(' ').toLowerCase().includes(word)));
  if (saved.length) {
    box.innerHTML = `<div class="deck">${saved.map(item => labFactorCard(cat, item)).join('')}</div>`;
  } else {
    const filtered = words.length > 0 || favoriteOnly;
    box.innerHTML = managementEmpty(
      filtered ? '没有匹配的自定义因子。' : '还没有自定义因子。',
      filtered ? '' : '<a class="btn primary" href="#factor/lab/new">＋ 开始拼接第一个因子</a>',
    );
  }
  return saved;
}

function renderFactorLabEditor(cat) {
  if (!labState.draft) labState.draft = labDefaultDraft(cat);
  const draft = labState.draft;
  page.innerHTML = `<a class="back" href="#factor/lab">← 返回因子实验</a>
    <section class="labHero">
      <div><small class="eyebrow">因子实验</small>
        <h1>${labState.editingId ? '编辑自定义因子' : '新建自定义因子'}</h1>
        <p>用可视化节点组合公式，保存后可在单因子检验、回测和每日选股中使用。</p>
      </div>
      <span class="pill">自定义因子</span>
    </section>
    <div id="labEditor" class="labEditor">
      <div class="labMain">
        <section class="labCard labIdentity">
          <div class="labSectionHead"><div><small class="eyebrow">基本信息</small><h2>因子定义</h2></div></div>
          <div class="fields">
            <label title="${esc(cat.form.title.description)}">${esc(cat.form.title.title)}<input id="labTitle" maxlength="64" value="${esc(draft.title)}" placeholder="例如：收盘均线"></label>
            <label title="${esc(cat.form.direction.description)}">${esc(cat.form.direction.title)}<select id="labDirection">${Object.entries(cat.directions).map(([key, item]) =>
              `<option value="${esc(key)}" ${draft.direction === key ? 'selected' : ''}>${esc(item.title)}</option>`).join('')}</select></label>
          </div>
          <label title="${esc(cat.form.description.description)}">${esc(cat.form.description.title)}<textarea id="labDescription" maxlength="300" rows="3" placeholder="可选，说明这个分数在衡量什么">${esc(draft.description)}</textarea></label>
          <p class="labHint">${esc(cat.directions[draft.direction].description)}</p>
        </section>
        <section class="labCard labFormulaCard">
          <div class="labSectionHead"><div><small class="eyebrow">公式构建器</small><h2>${esc(cat.form.tree.title)}</h2></div><span class="pill">从外到内编辑</span></div>
          <p class="labHint">${esc(cat.form.tree.description)}</p>
          <div id="labTree" class="labTree">${labRenderCanvas(cat, draft, draft.tree, [], 'expr')}</div>
        </section>
      </div>
      <aside class="labSide">
        <section class="labCard labSideCard">
          <div class="labSectionHead"><div><small class="eyebrow">可复用配置</small><h2>${esc(cat.form.parameters.title)}</h2></div>
            <button type="button" id="labAddParam">添加参数</button></div>
          <p class="labHint">${esc(cat.form.parameters.description)}</p>
          <div id="labParams">${labRenderParams(cat, draft)}</div>
        </section>
        <section class="labCard labPreviewCard">
          <div class="labSectionHead"><div><small class="eyebrow">输出检查</small><h2>${esc(cat.form.expression.title)}</h2></div><span class="pill">预览</span></div>
          <pre id="labPreview" class="labPreviewCode">${esc(labState.preview || '点击下方“预览公式”后显示生成结果。')}</pre>
          <p class="labHint">${esc(cat.form.expression.description)}</p>
        </section>
        <section class="labActions">
          <div id="labError" class="error" role="alert"></div>
          <p class="labHint">预览通过后再保存，因子会进入因子库。</p>
          <div class="tools"><button type="button" id="labPreviewBtn">预览公式</button>
            <button type="button" class="primary" id="labSave">${labState.editingId ? '保存修改' : '保存因子'}</button></div>
        </section>
      </aside>
    </div>
    <dialog id="labNodeDialog" aria-labelledby="labNodeTitle"></dialog>`;
  bindFactorLabEditor(cat);
}

function bindFactorLabEditor(cat) {
  const box = $('labEditor');
  const redraw = () => {
    labCollectDraft();
    renderFactorLabEditor(cat);
  };
  const pathOf = key => key === 'root' || !key ? [] : key.split('-').map(Number);
  const nodeStack = [];
  $('labNodeDialog').onclose = () => { nodeStack.length = 0; };
  const renderCanvas = () => {
    $('labTree').innerHTML = labRenderCanvas(cat, labState.draft, labState.draft.tree, [], 'expr');
  };
  const openNode = (path, expect, push = true) => {
    const dialog = $('labNodeDialog');
    if (!dialog.open) nodeStack.length = 0;
    if (push) nodeStack.push({path, expect});
    const renderNodeEditor = () => {
      const node = labNodeAt(labState.draft.tree, path);
      const kinds = labKindOptions(expect);
      const kind = kinds.includes(node.kind) ? node.kind : kinds[0];
      let body = '';
      if (kind === 'field') {
        const field = cat.fields[node.name] ? node.name : '$close';
        body = `<label>行情字段<select data-lab-modal-field>${Object.entries(cat.fields).map(([name, item]) =>
          `<option value="${esc(name)}" ${name === field ? 'selected' : ''}>${esc(item.title)}（${esc(name)}）</option>`).join('')}</select></label>`;
      } else if (kind === 'number') {
        body = `<label>${expect === 'quantile' ? '分位点' : '数值'}<input data-lab-modal-number type="number" step="any" value="${esc(node.value ?? 1)}"></label>
          <p class="labHint">${expect === 'quantile' ? '分位点应在 0 到 1 之间。' : '可以填写固定阈值、倍数或次数。'}</p>`;
      } else if (kind === 'param') {
        const names = Object.keys(labState.draft.parameters);
        body = names.length ? `<label>参数<select data-lab-modal-param>${names.map(name =>
          `<option value="${esc(name)}" ${name === node.name ? 'selected' : ''}>${esc(labState.draft.parameters[name].title || name)}（${esc(name)}）</option>`).join('')}</select></label>`
          : '<p class="empty">还没有可用参数，请先添加参数。</p>';
      } else {
        const op = cat.operators[node.op] ? node.op : 'Mean';
        const spec = cat.operators[op];
        body = `<label>运算<select data-lab-modal-op>${labOperatorOptions(cat, op)}</select></label>
          <div class="labModalArgs">${spec.args.map((arg, index) => {
            const child = node.args?.[index] || labDefaultArg(arg, labState.draft, cat);
            const childLabel = child.kind === 'call' ? cat.operators[child.op]?.title || child.op
              : child.kind === 'field' ? cat.fields[child.name]?.title || child.name
                : child.kind === 'param' ? labState.draft.parameters[child.name]?.title || child.name : String(child.value ?? 1);
            const childPath = path.concat(index).join('-');
            return `<button type="button" class="labModalArg" data-lab-modal-child="${childPath}" data-lab-modal-child-expect="${esc(arg.kind)}"><span><strong>${esc(arg.title)}</strong><small>${esc(childLabel)}</small></span><span>编辑　›</span></button>`;
          }).join('')}</div>`;
      }
      const backLabel = nodeStack.length > 1 ? '返回上一级' : '关闭';
      dialog.innerHTML = `<div><small class="eyebrow">节点编辑</small><h2 id="labNodeTitle">编辑公式节点</h2></div>
        <p class="labHint">选择节点类型后编辑当前节点的内容。</p>
        <label>节点类型<select data-lab-modal-kind>${kinds.map(item =>
          `<option value="${item}" ${item === kind ? 'selected' : ''}>${esc(cat.node_kinds[item].title)}</option>`).join('')}</select></label>
        <div class="labModalBody">${body}</div>
        <div class="labModalFooter"><button type="button" data-lab-modal-back>${backLabel}</button></div>`;
      const back = () => {
        if (nodeStack.length > 1) {
          nodeStack.pop();
          const previous = nodeStack[nodeStack.length - 1];
          openNode(previous.path, previous.expect, false);
        } else {
          nodeStack.length = 0;
          dialog.close();
        }
      };
      dialog.oncancel = event => { event.preventDefault(); back(); };
      dialog.querySelectorAll('[data-lab-modal-back]').forEach(button => button.onclick = back);
      dialog.querySelector('[data-lab-modal-kind]').onchange = event => {
        labSetNode(labState.draft, path, labDefaultNode(event.target.value, labState.draft, cat, expect));
        renderCanvas();
        renderNodeEditor();
      };
      const field = dialog.querySelector('[data-lab-modal-field]');
      if (field) field.onchange = event => { labSetNode(labState.draft, path, {kind: 'field', name: event.target.value}); renderCanvas(); renderNodeEditor(); };
      const param = dialog.querySelector('[data-lab-modal-param]');
      if (param) param.onchange = event => { labSetNode(labState.draft, path, {kind: 'param', name: event.target.value}); renderCanvas(); renderNodeEditor(); };
      const op = dialog.querySelector('[data-lab-modal-op]');
      if (op) op.onchange = event => {
        const spec = cat.operators[event.target.value];
        labSetNode(labState.draft, path, {kind: 'call', op: event.target.value,
          args: spec.args.map(arg => labDefaultArg(arg, labState.draft, cat))});
        renderCanvas();
        renderNodeEditor();
      };
      const number = dialog.querySelector('[data-lab-modal-number]');
      if (number) number.oninput = event => {
        labSetNode(labState.draft, path, {kind: 'number', value: Number(event.target.value)});
        renderCanvas();
      };
      dialog.querySelectorAll('[data-lab-modal-child]').forEach(button => button.onclick = () =>
        openNode(pathOf(button.dataset.labModalChild), button.dataset.labModalChildExpect));
    };
    renderNodeEditor();
    if (!dialog.open) dialog.showModal();
  };
  box.onchange = e => {
    const t = e.target;
    labCollectDraft();
    if (t.id === 'labDirection') { redraw(); return; }
    const kindKey = t.dataset.labKind;
    if (kindKey != null) {
      const path = pathOf(kindKey);
      const expect = t.closest('[data-lab-node]')?.dataset.labExpect || 'expr';
      labSetNode(labState.draft, path, labDefaultNode(t.value, labState.draft, cat, expect));
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labField != null) {
      const path = pathOf(t.dataset.labField);
      labSetNode(labState.draft, path, {kind: 'field', name: t.value});
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labParam != null) {
      const path = pathOf(t.dataset.labParam);
      labSetNode(labState.draft, path, {kind: 'param', name: t.value});
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labOp != null) {
      const path = pathOf(t.dataset.labOp);
      const spec = cat.operators[t.value];
      labSetNode(labState.draft, path, {
        kind: 'call', op: t.value,
        args: spec.args.map(arg => labDefaultArg(arg, labState.draft, cat)),
      });
      renderFactorLabEditor(cat);
    }
  };
  box.oninput = e => {
    const t = e.target;
    if (t.dataset.labNumber != null) {
      const path = pathOf(t.dataset.labNumber);
      labSetNode(labState.draft, path, {kind: 'number', value: Number(t.value)});
    }
  };
  box.onclick = async e => {
    const t = e.target.closest('button, a');
    if (!t) return;
    if (t.dataset.labEdit != null) {
      openNode(pathOf(t.dataset.labEdit), t.dataset.labExpect || 'expr');
      return;
    }
    if (t.dataset.labParamRemove) {
      labCollectDraft();
      delete labState.draft.parameters[t.dataset.labParamRemove];
      renderFactorLabEditor(cat);
      return;
    }
    if (t.id === 'labAddParam') {
      labCollectDraft();
      let i = 1, name = 'param1';
      while (labState.draft.parameters[name]) name = 'param' + (++i);
      labEnsureParam(labState.draft, cat, name, 'integer');
      renderFactorLabEditor(cat);
      return;
    }
    if (t.id === 'labPreviewBtn' || t.id === 'labSave') {
      if (t.disabled) return;
      const draft = labClone(labCollectDraft());
      const editingId = labState.editingId;
      t.disabled = true;
      $('labError').textContent = '';
      try {
        const preview = await api('factor/lab/preview', labPayload(draft));
        if (!t.isConnected) return;
        labState.preview = preview.formula;
        $('labPreview').textContent = labState.preview;
        if (t.id === 'labSave') {
          const saved = editingId
            ? await factorApi('factor/lab/' + editingId, 'PUT', labPayload(draft))
            : await factorApi('factor/lab', 'POST', labPayload(draft));
          if (!t.isConnected) return;
          labState.editingId = saved.id;
          labState.catalog = await api('factor/lab');
          if (!t.isConnected) return;
          labState.draft = {
            title: saved.title, description: saved.description, direction: saved.direction,
            tree: labClone(saved.tree), parameters: labClone(saved.parameters),
          };
          notice('已保存自定义因子，可到单因子检验、回测和每日选股中选用。');
          location.hash = '#factor/lab';
        }
      } catch (err) {
        if (t.isConnected) $('labError').textContent = err.message;
      } finally {
        t.disabled = false;
      }
    }
  };
  box.querySelectorAll('[data-lab-param-name]').forEach(input => {
    input.onchange = () => {
      labCollectDraft();
      labRenameParam(labState.draft, input.dataset.labParamName, input.value.trim());
      renderFactorLabEditor(cat);
    };
  });
}

async function renderFactorManagePage(current, tabParam, focusId = null) {
  if (['single', 'corr', 'library', 'lab', 'screen', 'daily'].includes(tabParam) || (opts.factor_ai && tabParam === 'ai') || (opts.candidates && tabParam === 'candidates') || (opts.regimes && tabParam === 'regimes')) factorFilter.tab = tabParam;
  const [recordsInit, cat, labCat, candidateList] = await Promise.all([
    factorApi('factor/archive'),
    api('factor/catalog'),
    api('factor/lab'),
    opts.candidates ? api('factor/candidates') : Promise.resolve([]),
  ]);
  if (current !== version) return;
  if (cat.warnings?.length) notice(cat.warnings.join(' '));
  let records = recordsInit;
  for (const id of [...archivePicks]) {
    if (!records.some(r => r.id === id && r.kind === 'single')) archivePicks.delete(id);
  }
  const models = cat.signals ?? {...cat.builtin, ...cat.strategies};
  const entries = Object.entries(models);
  const factorOptions = entries.map(([key, model]) => option(key, model.title || key, 'momentum')).join('');

  page.innerHTML = `<section class="hero">
      <div class="row">
        <div>
          <h1>因子管理</h1>
          <p>在「因子实验」中创建公式，在「候选管理」中追溯筛选并人工确认入库，在「自动筛选」与「市场状态」中检验和分阶段分析。</p>
        </div>
        <a class="btn primary" id="newFactorBtn" href="#factor/new/${factorFilter.tab === 'corr' ? 'corr' : 'single'}">＋ 新建检验</a>
      </div>
    </section>
    <section class="manage-bar">
      <div class="row risk-header">
        <div id="factorModeTabs" class="risk-tabs" role="tablist" aria-label="因子管理分类">
          <button type="button" role="tab" data-tab="single">单因子检验 <span class="risk-count" id="singleCount">0</span></button>
          <button type="button" role="tab" data-tab="corr">多因子相关性 <span class="risk-count" id="corrCountTab">0</span></button>
          <button type="button" role="tab" data-tab="lab">因子实验 <span class="risk-count" id="labCount">0</span></button>
          ${opts.factor_ai ? '<button type="button" role="tab" data-tab="ai">AI 选因子</button>' : ''}
          ${opts.candidates ? '<button type="button" role="tab" data-tab="candidates">候选管理 <span class="risk-count" id="candidateCount">0</span></button>' : ''}
          ${opts.screening ? '<button type="button" role="tab" data-tab="screen">自动筛选</button><button type="button" role="tab" data-tab="daily">每日研究</button>' : ''}
          ${opts.regimes ? '<button type="button" role="tab" data-tab="regimes">市场状态</button>' : ''}
          <button type="button" role="tab" data-tab="library">策略库说明</button>
        </div>
        <div class="tools" id="factorFilterTools">
          <input class="search" type="search" id="archiveSearch" placeholder="搜索名称、备注、因子、股票池或日期" aria-label="筛选检验记录">
          <label class="check"><input type="checkbox" id="archiveFavorites">只看收藏</label>
        </div>
      </div>
    </section>
    <div id="factorListWrap"></div>
    <div id="factorLab" hidden></div>
    <div id="factorLibrary" class="strategyLibrary" hidden>
      ${factorOptions ? `<section><label class="strategyLibraryPicker">选择策略
        <select id="strategyLibraryKey" aria-controls="strategyLibraryDetails">${factorOptions}</select>
      </label>
      <div id="strategyLibraryDetails"></div></section>` : '<section class="empty">暂无策略说明。</section>'}
    </div>
    ${archivePickBar()}`;

  const search = $('archiveSearch'), favorites = $('archiveFavorites'), listWrap = $('factorListWrap');
  const libraryBox = $('factorLibrary'), labBox = $('factorLab'), filterTools = $('factorFilterTools'), newBtn = $('newFactorBtn');
  labState.catalog = labCat;
  if ($('candidateCount')) $('candidateCount').textContent = String(candidateList.length);
  search.value = factorFilter.query;
  favorites.checked = factorFilter.favorite;

  const librarySelect = $('strategyLibraryKey');
  const renderLibrary = () => {
    const item = models[librarySelect?.value];
    if (item) $('strategyLibraryDetails').innerHTML = renderStrategyDetails(item);
  };
  if (librarySelect) {
    librarySelect.onchange = renderLibrary;
    renderLibrary();
  }

  const updateBar = () => {
    const bar = $('archivePickBar');
    if (!bar) return;
    const show = factorFilter.tab === 'single' && archivePicks.size > 0;
    bar.outerHTML = show ? archivePickBar() : '<div id="archivePickBar" hidden></div>';
    if (!show) return;
    $('archiveClearPicks').onclick = () => {
      archivePicks.clear();
      listWrap.querySelectorAll('[data-archive-pick]').forEach(b => { b.checked = false; });
      notice();
      updateBar();
    };
    $('archiveComparePicks').onclick = () => {
      location.hash = '#factor/compare/' + [...archivePicks].sort((a, b) => a - b).join(',');
    };
  };

  let generation = 0;
  function render() {
    if (current !== version || !listWrap.isConnected) return;
    const run = ++generation;
    const live = () => current === version && run === generation && listWrap.isConnected;
    dispose?.(); dispose = null;
    factorFilter.query = search.value;
    factorFilter.favorite = favorites.checked;
    const q = managementWords(factorFilter.query);
    const matched = records.filter(a => (!factorFilter.favorite || a.favorite)
      && q.every(word => [a.name, a.note, a.universe_title, a.universe, a.actual_start, a.actual_end,
        archiveTime(a.created), archiveFactors(a), a.factors.map(f => f.key).join(' '),
        FACTOR_KIND_LABEL[a.kind]].join(' ').toLowerCase().includes(word)));
    const singleList = matched.filter(a => a.kind === 'single');
    const corrList = matched.filter(a => a.kind === 'corr');
    $('singleCount').textContent = String(singleList.length);
    $('corrCountTab').textContent = String(corrList.length);
    const labFactors = labState.catalog?.factors || labCat.factors || [];
    $('labCount').textContent = String(labFactors.filter(item => (!factorFilter.favorite || item.favorite)
      && q.every(word => [item.title, item.key, item.formula, item.description, labParamText(item.parameters)].join(' ').toLowerCase().includes(word))).length);

    $('factorModeTabs').querySelectorAll('button').forEach(btn => {
      const on = String(btn.dataset.tab === factorFilter.tab);
      btn.setAttribute('aria-selected', on);
    });
    const isLibrary = factorFilter.tab === 'library';
    const isLab = factorFilter.tab === 'lab';
    const isDaily = factorFilter.tab === 'daily';
    const isScreen = factorFilter.tab === 'screen';
    const isAI = factorFilter.tab === 'ai';
    const isCandidates = factorFilter.tab === 'candidates';
    const isRegimes = factorFilter.tab === 'regimes';
    filterTools.hidden = isLibrary || isScreen || isAI || isCandidates || isRegimes || isDaily;
    search.placeholder = isLab ? '搜索名称、公式或编号' : '搜索名称、备注、因子、股票池或日期';
    listWrap.hidden = isLibrary || isLab;
    libraryBox.hidden = !isLibrary;
    labBox.hidden = !isLab;
    newBtn.hidden = isLibrary || isAI || isCandidates || isRegimes || isDaily;
    if (isAI) {
      listWrap.innerHTML = '<p>正在加载 AI 选因子…</p>';
      import('/static/factor-ai.js').then(module => {
        if (live() && factorFilter.tab === 'ai') module.renderAI(listWrap, opts.factor_ai);
      }).catch(err => { if (current === version) notice(err.message); });
    } else if (isCandidates) {
      listWrap.innerHTML = '<p>正在加载候选因子…</p>';
      import('/static/candidates.js').then(module => {
        if (live() && factorFilter.tab === 'candidates') module.renderCandidates(current, listWrap, focusId);
      }).catch(err => { if (current === version) notice(err.message); });
    } else if (isRegimes) {
      listWrap.innerHTML = '<p>正在加载市场状态分析…</p>';
      import('/static/regimes.js').then(module => {
        if (live() && factorFilter.tab === 'regimes') module.renderRegimes(current, listWrap);
      }).catch(err => { if (current === version) notice(err.message); });
    } else if (isDaily) {
      listWrap.innerHTML = '<p>正在加载研究日报…</p>';
      import('/static/daily.js').then(module => {
        if (live() && factorFilter.tab === 'daily') module.dailyPage(current, listWrap);
      }).catch(err => { if (current === version) notice(err.message); });
    } else if (isScreen) {
      newBtn.textContent = '＋ 新建筛选';
      newBtn.href = '#factor/screen/new';
      listWrap.innerHTML = '<p>正在加载筛选任务…</p>';
      import('/static/screening.js').then(module => {
        if (live() && factorFilter.tab === 'screen') module.screenList(current, listWrap);
      }).catch(err => { if (current === version) notice(err.message); });
    } else if (isLab) {
      newBtn.textContent = '＋ 新建因子';
      newBtn.href = '#factor/lab/new';
      renderFactorLabList(labState.catalog || labCat, factorFilter.query, factorFilter.favorite);
    } else {
      newBtn.textContent = '＋ 新建检验';
      newBtn.href = '#factor/new/' + (factorFilter.tab === 'corr' ? 'corr' : 'single');
    }

    if (!isLibrary && !isLab && !isScreen && !isAI && !isCandidates && !isRegimes && !isDaily) {
      const shown = factorFilter.tab === 'corr' ? corrList : singleList;
      if (shown.length) {
        listWrap.innerHTML = `<div class="deck">${shown.map(factorRecordCard).join('')}</div>`;
      } else {
        const filtered = factorFilter.favorite || q.length > 0;
        const kindLabel = factorFilter.tab === 'corr' ? '多因子相关性' : '单因子检验';
        listWrap.innerHTML = managementEmpty(
          filtered ? '没有匹配的检验记录。' : `还没有${kindLabel}记录。`,
          filtered ? '' : `<a class="btn primary" href="#factor/new/${factorFilter.tab === 'corr' ? 'corr' : 'single'}">＋ 开始第一次${kindLabel}</a>`,
        );
      }
    }
    updateBar();
  }

  const reload = async () => {
    records = await factorApi('factor/archive');
    if (current === version && listWrap.isConnected) render();
  };

  $('factorModeTabs').onclick = e => {
    const btn = e.target.closest('button[data-tab]');
    if (!btn) return;
    if (factorFilter.tab === btn.dataset.tab) return;
    focusId = null;
    factorFilter.tab = btn.dataset.tab;
    history.replaceState(null, '', '#factor/' + factorFilter.tab);
    notice();
    render();
  };
  search.oninput = render;
  favorites.onchange = render;

  managementDelegate(listWrap, async (e, t) => {
    const link = t.closest('a[href^="#factor/archive/"]');
    if (link) {
      try { sessionStorage.removeItem('quant.factor.archiveBack.' + link.getAttribute('href').split('/')[2]); } catch {}
      return;
    }
    const pick = t.closest('[data-archive-pick]');
    if (pick) {
      const id = Number(pick.dataset.archivePick);
      if (pick.checked) {
        if (archivePicks.size >= MAX_ARCHIVE_COMPARE) {
          pick.checked = false;
          notice(`一次最多对比 ${MAX_ARCHIVE_COMPARE} 条单因子检验`);
          return;
        }
        archivePicks.add(id);
      } else {
        archivePicks.delete(id);
      }
      notice();
      updateBar();
      return;
    }
    const copy = t.closest('[data-archive-copy]');
    if (copy) {
      const a = records.find(r => r.id === Number(copy.dataset.archiveCopy));
      if (a) reuseArchiveParams(a);
      return;
    }
    const fav = t.closest('[data-archive-fav]');
    if (fav) {
      const a = records.find(r => r.id === Number(fav.dataset.archiveFav));
      if (!a) return;
      if (a.favorite && !confirm('取消收藏这条检验记录吗？')) return;
      fav.disabled = true;
      try {
        Object.assign(a, await factorApi('factor/archive/' + a.id, 'PATCH', {favorite: !a.favorite}));
        render();
      } catch (err) { notice(err.message); fav.disabled = false; }
      return;
    }
    const edit = t.closest('[data-archive-edit]');
    if (edit) {
      const a = records.find(r => r.id === Number(edit.dataset.archiveEdit));
      if (a) editArchive(a, updated => { Object.assign(a, updated); render(); });
      return;
    }
    const del = t.closest('[data-archive-delete],[data-archive-more]');
    if (del) {
      const id = Number(del.dataset.archiveDelete ?? del.dataset.archiveMore);
      const a = records.find(r => r.id === id);
      if (a) confirmArchiveDelete(a, () => reload().catch(err => notice(err.message)));
    }
  });
  managementDelegate(labBox, async (e, t) => {
    if (t.dataset.labEdit) {
      location.hash = '#factor/lab/' + t.dataset.labEdit;
      return;
    }
    if (t.dataset.labTest) {
      factorDraft.single = {key: t.dataset.labTest};
      return;
    }
    if (t.dataset.labFav) {
      const item = (labState.catalog?.factors || []).find(row => row.id === Number(t.dataset.labFav));
      if (!item) return;
      if (item.favorite && !confirm('取消收藏这个自定义因子吗？')) return;
      t.disabled = true;
      try {
        Object.assign(item, await factorApi('factor/lab/' + item.id, 'PATCH', {favorite: !item.favorite}));
        render();
      } catch (err) { notice(err.message); t.disabled = false; }
      return;
    }
    const del = t.closest('[data-lab-delete],[data-lab-more]');
    if (del) {
      const id = Number(del.dataset.labDelete ?? del.dataset.labMore);
      const item = (labState.catalog?.factors || []).find(row => row.id === id);
      if (item) confirmLabDelete(item, async () => {
        labState.catalog = await api('factor/lab');
        render();
      });
    }
  });
  render();
}

async function renderFactorLabPage(current, idParam) {
  const cat = await api('factor/lab');
  if (current !== version) return;
  labState.catalog = cat;
  if (!idParam || idParam === 'new') {
    labState.editingId = null;
    labState.draft = labDefaultDraft(cat);
    labState.preview = '';
  } else {
    const item = (cat.factors || []).find(row => row.id === Number(idParam));
    if (!item) throw Error('找不到这个自定义因子');
    labState.editingId = item.id;
    labState.draft = {
      title: item.title, description: item.description, direction: item.direction,
      tree: labClone(item.tree), parameters: labClone(item.parameters),
    };
    labState.preview = item.formula;
  }
  renderFactorLabEditor(cat);
}

// ---------- 新建检验页（与新建回测同构） ----------

function corrChoice(key, item) {
  const title = item.title || key;
  return `<label class="corrChoice" title="${esc(key)}">
    <input type="checkbox" data-key="${esc(key)}" data-title="${esc(title)}">
    <span>${esc(title)}</span></label>`;
}

function factorPicker(entries) {
  return `<details id="corrPicker" class="corrPicker">
          <summary><span id="corrSummary">选择评分信号</span><small id="corrCount">已选 0 / 10 项</small></summary>
          <div class="corrPanel">
            <input id="corrSearch" type="search" placeholder="搜索信号名称或代码" aria-label="搜索评分信号">
            <div id="corrChoices" class="corrChoices">${entries.map(([k, m]) => corrChoice(k, m)).join('')}</div>
            <p id="corrNoMatches" class="muted" hidden>没有匹配的信号</p>
          </div>
        </details>
        <div id="corrSelected" class="corrSelected" hidden></div>`;
}

function bindFactorPicker(savedKeysList, onSelection) {
  const boxes = [...$('corrPicker').querySelectorAll('input[type=checkbox]')];
  const picker = $('corrPicker'), summary = picker.querySelector('summary');
  const cSearch = $('corrSearch'), selected = $('corrSelected');
  const listeners = new AbortController();
  const checkedBoxes = () => boxes.filter(b => b.checked);
  const savedKeys = new Set(savedKeysList);
  for (const box of boxes) box.checked = savedKeys.has(box.dataset.key);

  picker.ontoggle = () => { if (picker.open) cSearch.focus({preventScroll: true}); };
  picker.onkeydown = event => {
    if (event.key !== 'Escape' || !picker.open) return;
    event.preventDefault();
    picker.open = false;
    summary.focus();
  };
  picker.onfocusout = event => {
    if (event.relatedTarget && !picker.contains(event.relatedTarget)) picker.open = false;
  };
  document.addEventListener('pointerdown', event => {
    if (!picker.contains(event.target)) picker.open = false;
  }, {signal: listeners.signal});
  dispose = () => listeners.abort();

  function filterChoices() {
    const query = cSearch.value.trim().toLowerCase();
    let matchCount = 0;
    for (const box of boxes) {
      const match = box.dataset.title.toLowerCase().includes(query) || box.dataset.key.toLowerCase().includes(query);
      box.parentElement.hidden = !match;
      if (match) matchCount++;
    }
    $('corrChoices').hidden = !matchCount;
    $('corrNoMatches').hidden = !!matchCount;
  }

  function updateSelection() {
    const checked = checkedBoxes();
    const full = checked.length >= CORR_MAX_SIGNALS;
    for (const box of boxes) box.disabled = full && !box.checked;
    onSelection(checked.map(box => box.dataset.key));
    const names = checked.slice(0, 2).map(b => b.dataset.title).join('、');
    $('corrSummary').textContent = names ? names + (checked.length > 2 ? ' 等' : '') : '选择评分信号';
    $('corrCount').textContent = `已选 ${checked.length} / ${CORR_MAX_SIGNALS} 项`;
    selected.innerHTML = checked.map(b => `<button type="button" data-remove-key="${esc(b.dataset.key)}"
      aria-label="移除 ${esc(b.dataset.title)}">${esc(b.dataset.title)} <span aria-hidden="true">×</span></button>`).join('');
    selected.hidden = !checked.length;
  }

  cSearch.oninput = filterChoices;
  cSearch.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
  boxes.forEach(box => box.onchange = () => { updateSelection(); });
  selected.onclick = event => {
    const button = event.target.closest('button[data-remove-key]');
    if (!button) return;
    const box = boxes.find(input => input.dataset.key === button.dataset.removeKey);
    if (!box) return;
    const position = [...selected.children].indexOf(button);
    box.checked = false;
    updateSelection();
    const nextFocus = selected.children[Math.min(position, selected.children.length - 1)] || cSearch;
    nextFocus.focus();
  };
  filterChoices();
  updateSelection();

  return {checkedBoxes, updateSelection};
}

async function renderFactorNewPage(current, kindParam) {
  const cat = await api('factor/catalog');
  if (current !== version) return;
  if (cat.warnings?.length) notice(cat.warnings.join(' '));
  const endDay = opts.last;
  const endYear = Number(endDay.slice(0, 4));
  const candidateStart = `${endYear - 1}-${endDay.slice(5) === '02-29' ? '02-28' : endDay.slice(5)}`;
  const startDay = candidateStart < opts.first ? opts.first : (candidateStart > endDay ? opts.first : candidateStart);
  const models = cat.signals ?? {...cat.builtin, ...cat.strategies};
  const requestItem = key => cat.signals ? {key} : {
    key, source: Object.hasOwn(cat.strategies, key) ? 'strategy' : 'builtin',
  };
  const entries = Object.entries(models);
  const factorOptions = entries.map(([key, model]) => option(key, model.title || key, 'momentum')).join('');
  let mode = kindParam === 'corr' ? 'corr' : 'single';

  page.innerHTML = `<a class="back" href="#factor/${mode}">← 返回因子管理</a>
    <h1>新建因子检验</h1>
    <p>行情快照 ${esc(opts.snapshot)} · ${esc(opts.first)} 至 ${esc(opts.last)} · 完成后自动归档并打开详情</p>
    <div id="factorNewTabs" class="risk-tabs" role="tablist" aria-label="检验类型">
      <button type="button" role="tab" data-mode="single" aria-selected="${mode === 'single'}">单因子检验</button>
      <button type="button" role="tab" data-mode="corr" aria-selected="${mode === 'corr'}">多因子相关性</button>
    </div>
    <div id="factorSingle" ${mode === 'single' ? '' : 'hidden'}>
      <section id="factorSettings">
        <form id="factorForm">
          <div class="fields">
            <label>检验对象<select id="factorKey" required>${factorOptions || '<option value="">暂无可检验的因子或信号</option>'}</select></label>
            <label>股票池<select name="universe">${choices(cat.universes, cat.default_universe)}</select></label>
            <label>开始日期<input name="start" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(startDay)}"></label>
            <label>结束日期<input name="end" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(endDay)}"></label>
            <label>持有期（交易日）<input name="horizons" value="${esc(cat.default_horizons.join(','))}" placeholder="1,5,10,20"></label>
            <label>分组数<select name="groups">
              <option value="5" selected>5 组（经典五分位）</option>
              <option value="10">10 组（十分位）</option>
              <option value="3">3 组</option>
            </select></label>
          </div>
          <div id="factorParams" class="fields"></div>
          <p id="factorHint" class="strategyHint"></p>
          <div class="row list">
            <small>${esc(cat.entry_rule)}</small>
            <button type="submit" class="primary" id="factorRun" ${factorOptions ? '' : 'disabled'}>开始检验</button>
          </div>
        </form>
      </section>
      <div id="factorOutput" aria-live="polite"></div>
    </div>
    <div id="factorCorr" ${mode === 'corr' ? '' : 'hidden'}>
      <section><form id="corrForm">
        <p><strong>选择 2 至 10 项因子或策略信号</strong>（使用各策略默认参数，检查是否存在同质信号叠加）</p>
        ${factorPicker(entries)}
        <div class="fields">
          <label>股票池<select name="universe">${choices(cat.universes, cat.default_universe)}</select></label>
          <label>高相关阈值<input name="threshold" type="number" min="0" max="1" step="0.01" value="0.7" required></label>
          <label>开始日期<input name="start" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(startDay)}"></label>
          <label>结束日期<input name="end" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(endDay)}"></label>
        </div>
        <div class="row list">
          <small>按每日历史成分股计算截面相关，再对有效交易日取平均。</small>
          <button type="submit" class="primary" id="corrRun" disabled>计算相关性</button>
        </div>
      </form></section>
      <div id="corrOutput" aria-live="polite"></div>
    </div>`;

  const modeTabs = [...$('factorNewTabs').querySelectorAll('button')];
  const panels = {single: $('factorSingle'), corr: $('factorCorr')};
  modeTabs.forEach(tab => tab.onclick = () => {
    mode = tab.dataset.mode;
    modeTabs.forEach(b => {
      const on = String(b.dataset.mode === mode);
      b.setAttribute('aria-selected', on);
    });
    panels.single.hidden = mode !== 'single';
    panels.corr.hidden = mode !== 'corr';
    history.replaceState(null, '', '#factor/new/' + mode);
  });

  // Single-factor form binding
  const form = $('factorForm'), keySelect = $('factorKey'), paramsBox = $('factorParams');
  const hint = $('factorHint'), output = $('factorOutput');
  const singleDraft = factorDraft.single;
  factorDraft.single = null;
  const pendingSingle = pendingFactorRun?.mode === 'single' ? pendingFactorRun : null;
  const savedSingle = singleDraft ?? pendingSingle?.payload ?? readFactorSession('single')?.payload;

  function renderParams(values) {
    const model = models[keySelect.value];
    if (!model) { paramsBox.innerHTML = ''; hint.textContent = ''; return; }
    paramsBox.innerHTML = params(keySelect.value, values ?? {}, model);
    hint.textContent = model.description || '';
  }

  if (savedSingle?.key && Object.hasOwn(models, savedSingle.key)) keySelect.value = savedSingle.key;
  restoreFactorFields(form, savedSingle, ['universe', 'start', 'end', 'horizons', 'groups']);
  keySelect.onchange = () => { renderParams(); output.innerHTML = ''; };
  renderParams(savedSingle?.key === keySelect.value ? savedSingle.params : undefined);

  async function finishSingle(run) {
    const controls = [...form.elements, ...modeTabs];
    controls.forEach(c => { c.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面因子与未来收益，请稍候…</section>';
    try {
      const entry = await run.promise;
      if (current !== version || !output.isConnected) return;
      if (entry.result?.archive_id) {
        location.hash = '#factor/archive/' + entry.result.archive_id;
      }
    } catch (err) {
      if (output.isConnected) output.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      controls.forEach(c => { c.disabled = false; });
    }
  }

  form.onsubmit = async e => {
    e.preventDefault();
    const key = keySelect.value;
    const model = models[key];
    if (!model || pendingFactorRun) return;
    const fd = new FormData(form);
    const payload = {
      ...requestItem(key),
      universe: fd.get('universe'),
      start: fd.get('start'),
      end: fd.get('end'),
      horizons: fd.get('horizons'),
      groups: Number(fd.get('groups')),
      params: readParams(paramsBox, model),
      snapshot: opts.snapshot,
    };
    await finishSingle(startFactorRun('single', 'factor/run', payload));
  };
  if (pendingSingle) finishSingle(pendingSingle);

  // Correlation form binding
  const cForm = $('corrForm'), cOutput = $('corrOutput');
  const corrDraft = factorDraft.corr;
  factorDraft.corr = null;
  const pendingCorr = pendingFactorRun?.mode === 'corr' ? pendingFactorRun : null;
  const savedCorr = corrDraft ?? pendingCorr?.payload ?? readFactorSession('corr')?.payload;
  restoreFactorFields(cForm, savedCorr, ['universe', 'threshold', 'start', 'end']);
  const {checkedBoxes, updateSelection} = bindFactorPicker(savedCorr?.items?.map(item => item.key), keys => {
    $('corrRun').disabled = keys.length < CORR_MIN_SIGNALS || keys.length > CORR_MAX_SIGNALS;
    cOutput.innerHTML = '';
  });

  async function finishCorr(run) {
    const controls = [...cForm.elements, ...modeTabs];
    controls.forEach(c => { c.disabled = true; });
    cOutput.innerHTML = '<section class="empty">正在计算截面相关性，请稍候…</section>';
    try {
      const entry = await run.promise;
      if (current !== version || !cOutput.isConnected) return;
      if (entry.result?.archive_id) {
        location.hash = '#factor/archive/' + entry.result.archive_id;
      }
    } catch (err) {
      if (cOutput.isConnected) cOutput.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      if (cForm.isConnected) {
        controls.forEach(c => { c.disabled = false; });
        updateSelection();
      }
    }
  }

  cForm.onsubmit = async event => {
    event.preventDefault();
    const items = checkedBoxes().map(box => requestItem(box.dataset.key));
    if (items.length < CORR_MIN_SIGNALS || items.length > CORR_MAX_SIGNALS || pendingFactorRun) return;
    const fd = new FormData(cForm);
    const payload = {
      items,
      universe: fd.get('universe'),
      start: fd.get('start'),
      end: fd.get('end'),
      threshold: Number(fd.get('threshold')),
      snapshot: opts.snapshot,
    };
    await finishCorr(startFactorRun('corr', 'factor/corr', payload));
  };
  if (pendingCorr) finishCorr(pendingCorr);
}

// ---------- 检验详情页（与回测详情同构：深绿 .hero 指标 + 下方明细） ----------

async function renderFactorDetailPage(current, rawId) {
  const id = Number(rawId);
  if (!Number.isInteger(id) || id <= 0) {
    page.innerHTML = `<a class="back" href="#factor">← 返回因子管理</a>
      <section class="error" role="alert">研究记录编号无效</section>`;
    return;
  }
  let a;
  try {
    a = await factorApi('factor/archive/' + id);
  } catch (err) {
    if (current !== version) return;
    page.innerHTML = `<a class="back" href="#factor">← 返回因子管理</a>
      <section class="error" role="alert">${esc(err.message)}</section>`;
    return;
  }
  if (current !== version) return;

  let back = '';
  try { back = sessionStorage.getItem('quant.factor.archiveBack.' + a.id) || ''; } catch {}
  const fromCompare = back.startsWith('#factor/compare/');
  const backHref = fromCompare ? back : '#factor/' + a.kind;
  const backLabel = fromCompare ? '← 返回对比' : '← 返回因子管理';
  const view = {horizon: a.horizon, kind: 'rank'};

  function detailHero() {
    if (a.kind === 'single') {
      const hr = a.result.results[String(view.horizon)];
      return `<section class="hero">
        <div class="row">
          <div>
            <h2>${esc(a.name)}</h2>
            <p>${esc(a.universe_title)} · ${esc(a.actual_start)} 至 ${esc(a.actual_end)} · ${esc(archiveParamText(a.params))} · 快照 ${esc(a.snapshot)}</p>
            ${a.note ? `<p>备注：${esc(a.note)}</p>` : ''}
          </div>
          <span class="pill">持有 ${view.horizon} 日</span>
        </div>
        <div class="metrics">
          <div><small>Rank IC 均值</small><strong>${factorFmt(hr.rank_ic_mean, 4, true)}</strong><small>IC ${factorFmt(hr.ic_mean, 4, true)}</small></div>
          <div><small>Rank ICIR</small><strong>${factorFmt(hr.rank_icir, 2, true)}</strong><small>ICIR ${factorFmt(hr.icir, 2, true)}</small></div>
          <div><small>多空收益 (G${a.groups}−G1)</small><strong>${factorPct(hr.long_short.mean_return, true)}</strong><small>胜率 ${factorPct(hr.long_short.win_rate, false)}</small></div>
          <div><small>Rank IC 胜率</small><strong>${factorPct(hr.rank_ic_positive_ratio, false)}</strong><small>有效覆盖 ${factorPct(hr.paired_valid_ratio, false)}</small></div>
        </div>
      </section>`;
    }
    return `<section class="hero">
      <div class="row">
        <div>
          <h2>${esc(a.name)}</h2>
          <p>${esc(a.universe_title)} · ${esc(a.actual_start)} 至 ${esc(a.actual_end)} · 快照 ${esc(a.snapshot)}</p>
          ${a.note ? `<p>备注：${esc(a.note)}</p>` : ''}
        </div>
        <span class="pill">多因子相关性</span>
      </div>
      <div class="metrics">
        <div><small>最大 |Rank 相关|</small><strong>${a.max_abs_corr == null ? '—' : a.max_abs_corr.toFixed(2)}</strong><small>高相关阈值 ≥ ${a.threshold}</small></div>
        <div><small>高相关组合</small><strong>${a.high_corr_count} 组</strong><small>共 ${a.pair_count} 组配对</small></div>
        <div><small>检验信号</small><strong>${a.factors.length} 项</strong><small>${a.result.trading_days} 个交易日</small></div>
        <div><small>归档时间</small><strong>${esc(archiveTime(a.created).slice(5))}</strong><small>${esc(archiveTime(a.created).slice(0, 4))} 年</small></div>
      </div>
    </section>`;
  }

  function draw() {
    const body = a.kind === 'single' ? renderFactorBody(a.result, view.horizon) : renderCorrelation(a.result, view.kind);
    page.innerHTML = `<div class="row factorDetailTop">
        <a class="back" href="${esc(backHref)}">${backLabel}</a>
        <div class="tools">
          <button type="button" class="subtle" data-detail-copy>复用本次参数</button>
          <button type="button" class="subtle star" aria-pressed="${a.favorite}" data-detail-fav>${a.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
          <button type="button" class="subtle" data-detail-edit>编辑名称和备注</button>
          <button type="button" class="subtle danger" data-detail-delete>删除</button>
        </div>
      </div>
      ${detailHero()}
      <div id="archiveDetailBody">${body}</div>`;

    page.querySelector('[data-detail-copy]').onclick = () => reuseArchiveParams(a);
    page.querySelector('[data-detail-fav]').onclick = async e => {
      if (a.favorite && !confirm('取消收藏这条检验记录吗？')) return;
      e.currentTarget.disabled = true;
      try {
        Object.assign(a, await factorApi('factor/archive/' + a.id, 'PATCH', {favorite: !a.favorite}));
        draw();
      } catch (err) { notice(err.message); e.currentTarget.disabled = false; }
    };
    page.querySelector('[data-detail-edit]').onclick = () => editArchive(a, updated => { Object.assign(a, updated); draw(); });
    page.querySelector('[data-detail-delete]').onclick = () => confirmArchiveDelete(a, () => { location.hash = '#factor/' + a.kind; });

    const bodyBox = $('archiveDetailBody');
    bodyBox.querySelectorAll('tr[data-horizon]').forEach(row => {
      const pick = () => { view.horizon = Number(row.dataset.horizon); draw(); };
      row.onclick = pick;
      row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } };
    });
    bodyBox.querySelectorAll('#corrKind button').forEach(button => button.onclick = () => { view.kind = button.dataset.kind; draw(); });
  }
  draw();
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

async function renderFactorComparePage(current, rawIds) {
  const ids = (rawIds || '').split(',').map(Number).filter(n => Number.isInteger(n) && n > 0);
  let cmp;
  try {
    cmp = await factorApi('factor/archive/compare', 'POST', {ids});
  } catch (err) {
    if (current !== version) return;
    page.innerHTML = `<a class="back" href="#factor/single">← 返回因子管理</a>
      <section class="error" role="alert">${esc(err.message)}</section>`;
    return;
  }
  if (current !== version) return;
  const canonicalIds = cmp.records.map(r => r.id).join(',');
  for (const r of cmp.records) {
    try { sessionStorage.setItem('quant.factor.archiveBack.' + r.id, '#factor/compare/' + canonicalIds); } catch {}
  }
  const decayHead = '<tr><th>持有期</th>' + cmp.records.map((r, i) => '<th>' + (i + 1) + '. ' + esc(r.name) + '</th>').join('') + '</tr>';
  const decayRows = cmp.decay.map(d => '<tr><td><strong>' + d.horizon + ' 日</strong></td>' +
    d.rank_ic.map(v => '<td class="' + factorColorClass(v) + '">' + factorFmt(v, 4, true) + '</td>').join('') + '</tr>').join('');
  const quantileRows = cmp.quantiles.map((q, i) => {
    const lo = q.values[0]?.mean_return, hi = q.values[q.values.length - 1]?.mean_return;
    return '<tr><td><strong>' + (i + 1) + '. ' + esc(cmp.records[i].name) + '</strong></td><td class="' + factorColorClass(lo) + '">' + factorPct(lo, true) + '</td>' +
      '<td class="' + factorColorClass(hi) + '">' + factorPct(hi, true) + '</td><td class="' + factorColorClass(q.long_short) + '">' + factorPct(q.long_short, true) + '</td></tr>';
  }).join('');

  page.innerHTML = `<a class="back" href="#factor/single">← 返回因子管理</a>
    <section class="hero">
      <div class="row">
        <div>
          <h1>单因子检验对比</h1>
          <p>指标取各记录默认展示的持有期；高亮为该项绝对值（胜率、覆盖率为数值）最佳的记录，标「不同」的是各记录之间不一致的设置。</p>
        </div>
        <span class="pill">跨区间对比 · ${cmp.records.length} 条</span>
      </div>
    </section>
    <section><div class="row"><h2>指标与设置</h2></div>${compareTable(cmp)}</section>
    <div class="factorGrid">
      <section><div class="row"><h2>持有期衰减对比</h2><small>Rank IC</small></div>
        ${renderDecayCompareChart(cmp)}${compareLegend(cmp)}
        <div class="tableWrap"><table class="factorTable compact"><thead>${decayHead}</thead><tbody>${decayRows}</tbody></table></div>
      </section>
      <section><div class="row"><h2>分组平均收益对比</h2><small>按分组相对位置对齐</small></div>
        ${renderQuantileCompareChart(cmp)}${compareLegend(cmp, i => '（持有 ' + cmp.quantiles[i].horizon + ' 日，' + cmp.quantiles[i].groups + ' 组）')}
        <div class="tableWrap"><table class="factorTable compact"><thead><tr><th>记录</th><th>最低组</th><th>最高组</th><th>多空</th></tr></thead><tbody>${quantileRows}</tbody></table></div>
      </section>
    </div>`;
}

// ---------- 入口路由 ----------

async function factorPage(current) {
  if (!opts.last) {
    page.innerHTML = `<section class="hero"><div class="row"><div><h1>因子管理</h1>
      <p>在「因子实验」中创建公式，在「自动筛选」中批量检验已有因子、去重并回测。</p></div></div></section>
      <section class="empty">请先在 <a href="#data">数据管理</a> 下载行情快照。</section>`;
    return;
  }
  const parts = location.hash.slice(1).split('/');
  if (parts[1] === 'daily' && parts[2]) {
    const module = await import('/static/daily.js');
    if (current === version) return module.dailyPage(current, page, parts[2]);
    return;
  }
  if (parts[1] === 'screen' && parts[2]) {
    const module = await import('/static/screening.js');
    if (current === version) return module.screenPage(current, parts[2], parts[3]);
    return;
  }
  if (parts[1] === 'candidates' && parts[2] && opts.candidates) {
    return renderFactorManagePage(current, 'candidates', Number(parts[2]));
  }
  if (parts[1] === 'new') return renderFactorNewPage(current, parts[2]);
  if (parts[1] === 'lab' && parts[2]) return renderFactorLabPage(current, parts[2]);
  if (parts[1] === 'compare') return renderFactorComparePage(current, parts[2]);
  if (parts[1] === 'archive' && parts[2]) return renderFactorDetailPage(current, parts[2]);
  return renderFactorManagePage(current, parts[1] === 'archive' ? 'single' : parts[1]);
}
