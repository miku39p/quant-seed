'use strict';

const CORR_MIN_SIGNALS = 2;
const CORR_MAX_SIGNALS = 10;
const factorSession = new Map();
const FACTOR_SESSION_PREFIX = 'quant.factor.last.v1.';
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

  const y0 = yOf(0);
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

function renderFactorResult(result, activeHorizon) {
  const hr = result.results[String(activeHorizon)];
  const f = result.factor;
  const cov = result.coverage;
  const paramStr = Object.entries(f.params || {}).map(([k, v]) => `${k}=${v}`).join('，') || '默认';
  const monoText = h => {
    if (h.monotonicity == null) return '—';
    const tag = h.is_monotonic ? (h.monotonic_direction === 'ascending' ? ' 递增' : ' 递减') : '';
    return factorFmt(h.monotonicity, 2, true) + tag;
  };

  return `<section>
    <div class="row">
      <div>
        <h2>${esc(f.title)} <small>（${esc(paramStr)}）</small></h2>
        <p>${esc(result.universe_title)} · ${esc(result.actual_start)} 至 ${esc(result.actual_end)} · 快照 ${esc(result.snapshot)}</p>
      </div>
      <span class="pill">当前展示：持有 ${activeHorizon} 日</span>
    </div>
    <div class="factorCards">
      <div class="factorCard"><small>Rank IC 均值</small><b class="${factorColorClass(hr.rank_ic_mean)}">${factorFmt(hr.rank_ic_mean, 4, true)}</b></div>
      <div class="factorCard"><small>Rank ICIR</small><b class="${factorColorClass(hr.rank_icir)}">${factorFmt(hr.rank_icir, 2, true)}</b></div>
      <div class="factorCard"><small>Rank IC 胜率</small><b>${factorPct(hr.rank_ic_positive_ratio, false)}</b></div>
      <div class="factorCard"><small>多空收益 (G${result.groups}−G1)</small><b class="${factorColorClass(hr.long_short.mean_return)}">${factorPct(hr.long_short.mean_return, true)}</b></div>
      <div class="factorCard"><small>有效样本覆盖</small><b>${factorPct(hr.paired_valid_ratio, false)}</b><small>日均 ${hr.avg_n_stocks ?? '—'} 只</small></div>
    </div>
  </section>

  <section>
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

async function factorPage(current) {
  if (!opts.last) {
    page.innerHTML = `<section class="hero"><div class="row"><div><h1>因子管理</h1>
      <p>先检验因子本身的截面预测力与持有期衰减，再决定是否进入交易回测。</p></div></div></section>
      <section class="empty">请先在 <a href="#data">数据管理</a> 下载行情快照。</section>`;
    return;
  }
  const cat = await api('factor/catalog');
  if (current !== version) return;
  if (cat.warnings.length) notice(cat.warnings.join(' '));
  const endDay = opts.last;
  const endYear = Number(endDay.slice(0, 4));
  const candidateStart = `${endYear - 1}-${endDay.slice(5) === '02-29' ? '02-28' : endDay.slice(5)}`;
  const startDay = candidateStart < opts.first ? opts.first : (candidateStart > endDay ? opts.first : candidateStart);
  // The running server may have loaded the previous API before the static assets changed.
  const models = cat.signals ?? {...cat.builtin, ...cat.strategies};
  const requestItem = key => cat.signals ? {key} : {
    key, source: Object.hasOwn(cat.strategies, key) ? 'strategy' : 'builtin',
  };
  const entries = Object.entries(models);
  const factorOptions = entries.map(([key, model]) =>
    option(key, model.title || key, 'momentum')).join('');

  page.innerHTML = `<section class="hero">
      <div class="row">
        <div>
          <h1>因子管理</h1>
          <p>先检验因子本身的截面预测力与持有期衰减，再决定是否进入交易回测。</p>
        </div>
      </div>
    </section>
    <div id="factorModeTabs" class="risk-tabs" role="tablist" aria-label="研究方式">
      <button type="button" role="tab" data-mode="single" aria-selected="true" aria-pressed="true">单因子检验</button>
      <button type="button" role="tab" data-mode="corr" aria-selected="false" aria-pressed="false">多因子相关性</button>
      <button type="button" role="tab" data-mode="library" aria-selected="false" aria-pressed="false">策略库说明</button>
    </div>
    <div id="factorSingle">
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
          <button class="primary" type="submit" id="factorRunBtn">开始检验</button>
        </div>
      </form>
    </section>
    <div id="factorOutput" aria-live="polite"></div>
    </div>
    <div id="factorCorr" hidden>
      <section id="corrSettings"><form id="corrForm">
        <p>勾选 ${CORR_MIN_SIGNALS} 至 ${CORR_MAX_SIGNALS} 个评分信号，按每日历史成分计算截面相关性并逐日平均。</p>
        <details class="corrPicker" id="corrPicker">
          <summary aria-controls="corrPanel">
            <span id="corrSummary">选择评分信号</span><small id="corrCount" role="status"></small>
          </summary>
          <div class="corrPanel" id="corrPanel">
            <label class="corrSearch">搜索评分信号
              <input type="search" id="corrSearch" placeholder="输入名称或代码" aria-controls="corrChoices">
            </label>
            <div class="corrSelected" id="corrSelected" role="group" aria-label="已选评分信号" hidden></div>
            <div class="corrGrid" id="corrChoices" role="group" aria-label="可选评分信号">
              ${entries.map(([key, model]) => corrChoice(key, model)).join('')}</div>
            <p id="corrNoMatches" class="muted" role="status" hidden>没有匹配的评分信号。</p>
          </div>
        </details>
        <div class="fields">
          <label>股票池<select name="universe">${choices(cat.universes, cat.default_universe)}</select></label>
          <label>高相关阈值<input name="threshold" type="number" min="0" max="1" step="0.01" value="0.7" required></label>
          <label>开始日期<input name="start" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(startDay)}"></label>
          <label>结束日期<input name="end" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(endDay)}"></label>
        </div>
        <div class="row list">
          <button class="primary" id="corrRun" type="submit">计算相关性</button></div>
      </form></section>
      <div id="corrOutput" aria-live="polite"></div>
    </div>
    <div id="factorLibrary" class="strategyLibrary" hidden>
      ${factorOptions ? `<label class="strategyLibraryPicker">选择策略
        <select id="strategyLibraryKey" aria-controls="strategyLibraryDetails">${factorOptions}</select>
      </label>
      <div id="strategyLibraryDetails" aria-live="polite"></div>` : '<section class="empty">暂无可用策略。</section>'}
    </div>`;

  const form = $('factorForm');
  const keySelect = $('factorKey');
  const paramsBox = $('factorParams');
  const hintBox = $('factorHint');
  const output = $('factorOutput');
  const libraryKey = $('strategyLibraryKey');
  if (libraryKey) {
    const libraryDetails = $('strategyLibraryDetails');
    libraryKey.onchange = () => {
      libraryDetails.innerHTML = renderStrategyDetails(models[libraryKey.value]);
    };
    libraryKey.onchange();
  }

  function renderParams(values = {}) {
    const key = keySelect.value;
    const model = models[key];
    if (!model) {
      paramsBox.innerHTML = '';
      hintBox.textContent = '';
      return;
    }
    paramsBox.innerHTML = params(key, values, model);
    const formula = model.formula || model.expression;
    const parts = [model.style, model.description, formula ? `评分公式 ${formula}` : '', model.logic,
      model.direction,
      model.risk ? `风险提示：${model.risk}` : ''].filter(Boolean);
    hintBox.textContent = parts.join(' · ');
  }

  const recent = readFactorSession('single');
  const pending = pendingFactorRun?.mode === 'single' ? pendingFactorRun : null;
  const savedInputs = pending?.payload ?? recent?.payload;
  if (savedInputs && Object.hasOwn(models, savedInputs.key)) keySelect.value = savedInputs.key;
  restoreFactorFields(form, savedInputs, ['universe', 'start', 'end', 'horizons', 'groups']);
  keySelect.onchange = () => { renderParams(); output.innerHTML = ''; };
  renderParams(savedInputs?.key === keySelect.value ? savedInputs.params : undefined);

  function showResult(entry) {
    const {result} = entry;
    const primary = (result.horizons.includes(entry.horizon) ? entry.horizon : null)
      || result.horizons.find(h => h === 5 && result.results[String(h)]?.evaluated_days > 0)
      || result.horizons.find(h => result.results[String(h)]?.evaluated_days > 0)
      || result.horizons[0];
    output.innerHTML = renderFactorResult(result, primary);
    output.querySelectorAll('tr[data-horizon]').forEach(row => {
      const pick = () => {
        entry.horizon = Number(row.dataset.horizon);
        saveFactorSession('single', entry);
        showResult(entry);
      };
      row.onclick = pick;
      row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } };
    });
  }

  const modeTabs = [...$('factorModeTabs').querySelectorAll('button')];
  const panels = {single: $('factorSingle'), corr: $('factorCorr'), library: $('factorLibrary')};
  function selectMode(mode) {
    modeTabs.forEach(tab => {
      const on = String(tab.dataset.mode === mode);
      tab.setAttribute('aria-selected', on);
      tab.setAttribute('aria-pressed', on);
    });
    for (const [name, panel] of Object.entries(panels)) panel.hidden = name !== mode;
  }
  const lastMode = readFactorSession('mode');
  selectMode(Object.hasOwn(panels, lastMode) ? lastMode : 'single');
  modeTabs.forEach(tab => tab.onclick = () => {
    selectMode(tab.dataset.mode);
    saveFactorSession('mode', tab.dataset.mode);
  });
  dispose = bindCorrelation(modeTabs, requestItem);
  form.oninput = () => { output.innerHTML = ''; };

  async function finishRun(run) {
    const controls = [...form.elements, ...modeTabs];
    controls.forEach(control => { control.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面因子与未来收益，请稍候…</section>';
    try {
      const entry = await run.promise;
      if (output.isConnected) showResult(entry);
    } catch (err) {
      if (output.isConnected) output.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      controls.forEach(control => { control.disabled = false; });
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
    await finishRun(startFactorRun('single', 'factor/run', payload));
  };
  if (pending) finishRun(pending);
  else if (recent?.result) showResult(recent);
}

function corrChoice(key, item) {
  const title = item.title || key;
  return `<label class="corrChoice" title="${esc(key)}">
    <input type="checkbox" data-key="${esc(key)}" data-title="${esc(title)}">
    <span>${esc(title)}</span></label>`;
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

function bindCorrelation(modeTabs, requestItem) {
  const form = $('corrForm'), output = $('corrOutput');
  const boxes = [...form.querySelectorAll('input[type=checkbox]')];
  const picker = $('corrPicker'), summary = picker.querySelector('summary');
  const search = $('corrSearch'), selected = $('corrSelected'), run = $('corrRun');
  const listeners = new AbortController();
  const checkedBoxes = () => boxes.filter(box => box.checked);
  const recent = readFactorSession('corr');
  const pending = pendingFactorRun?.mode === 'corr' ? pendingFactorRun : null;
  const savedInputs = pending?.payload ?? recent?.payload;
  restoreFactorFields(form, savedInputs, ['universe', 'threshold', 'start', 'end']);
  const savedKeys = new Set(savedInputs?.items.map(item => item.key));
  for (const box of boxes) box.checked = savedKeys.has(box.dataset.key);

  picker.ontoggle = () => {
    if (picker.open) search.focus({preventScroll: true});
  };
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

  function filterChoices() {
    const query = search.value.trim().toLowerCase();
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
    run.disabled = checked.length < CORR_MIN_SIGNALS || checked.length > CORR_MAX_SIGNALS;
    const names = checked.slice(0, 2).map(box => box.dataset.title).join('、');
    $('corrSummary').textContent = names ? names + (checked.length > 2 ? ' 等' : '') : '选择评分信号';
    $('corrCount').textContent = `已选 ${checked.length} / ${CORR_MAX_SIGNALS} 项`;
    selected.innerHTML = checked.map(box => `<button type="button" data-remove-key="${esc(box.dataset.key)}"
      aria-label="移除 ${esc(box.dataset.title)}">${esc(box.dataset.title)} <span aria-hidden="true">×</span></button>`).join('');
    selected.hidden = !checked.length;
  }

  search.oninput = filterChoices;
  search.onkeydown = event => {
    if (event.key === 'Enter') event.preventDefault();
  };
  function selectionChanged() {
    updateSelection();
    output.innerHTML = '';
  }
  boxes.forEach(box => box.onchange = selectionChanged);
  selected.onclick = event => {
    const button = event.target.closest('button[data-remove-key]');
    if (!button) return;
    const box = boxes.find(input => input.dataset.key === button.dataset.removeKey);
    if (!box) return;
    const position = [...selected.children].indexOf(button);
    box.checked = false;
    selectionChanged();
    const nextFocus = selected.children[Math.min(position, selected.children.length - 1)] || search;
    nextFocus.focus();
  };
  filterChoices();
  updateSelection();

  function show(entry) {
    const {result} = entry;
    const kind = entry.kind === 'pearson' ? 'pearson' : 'rank';
    output.innerHTML = renderCorrelation(result, kind);
    output.querySelectorAll('#corrKind button').forEach(button => button.onclick = () => {
      entry.kind = button.dataset.kind;
      saveFactorSession('corr', entry);
      show(entry);
    });
  }

  async function finishRun(pendingRun) {
    const controls = [...form.elements, ...modeTabs];
    controls.forEach(control => { control.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面相关性，请稍候…</section>';
    try {
      const entry = await pendingRun.promise;
      if (output.isConnected) show(entry);
    } catch (err) {
      if (output.isConnected) output.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      if (form.isConnected) {
        controls.forEach(control => { control.disabled = false; });
        updateSelection();
      }
    }
  }

  form.onsubmit = async e => {
    e.preventDefault();
    const items = checkedBoxes().map(box => requestItem(box.dataset.key));
    if (pendingFactorRun || items.length < CORR_MIN_SIGNALS || items.length > CORR_MAX_SIGNALS) return;
    picker.open = false;
    const fd = new FormData(form);
    await finishRun(startFactorRun('corr', 'factor/corr', {
      items, universe: fd.get('universe'), start: fd.get('start'), end: fd.get('end'),
      threshold: Number(fd.get('threshold')), snapshot: opts.snapshot,
    }));
  };
  form.oninput = event => {
    if (event.target.name) output.innerHTML = '';
  };
  if (pending) finishRun(pending);
  else if (recent?.result) show(recent);
  return () => listeners.abort();
}
