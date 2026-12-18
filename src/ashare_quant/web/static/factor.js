'use strict';

let factorCatalog = null;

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
        <h2>${esc(f.title)} <small>（${f.source === 'builtin' ? '内置因子' : '策略信号'} · ${esc(paramStr)}）</small></h2>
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
      <thead><tr><th>持有期</th><th>有效日</th><th>IC 均值</th><th>Rank IC</th><th>Rank ICIR</th><th>IC 胜率</th><th>多空收益</th><th>单调性</th></tr></thead>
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
      <div class="tableWrap"><table class="factorTable compact">
        <thead><tr><th>分组</th><th>平均收益</th><th>胜率</th><th>折算累计</th><th>日均股数</th></tr></thead>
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
        <p><strong>样本覆盖：</strong>区间共 ${cov.trading_days} 个交易日，历史成分日均 ${cov.avg_constituents} 只（总计 ${num(cov.total_constituent_days)} 股日）；因子有效率 ${factorPct(cov.factor_valid_ratio, false)}（缺失 ${num(cov.factor_missing_days)} 股日）；当前持有期标签有效率 ${factorPct(hr.label_valid_ratio, false)}，双端有效配对 ${factorPct(hr.paired_valid_ratio, false)}（缺失或停牌 ${num(hr.missing_count)} 股日，均未静默丢弃）。</p>
      </div>
    </section>
  </div>`;
}

async function factorPage() {
  if (!opts.last) {
    page.innerHTML = '<h1>因子研究</h1><section class="empty">请先在 <a href="#data">数据管理</a> 下载行情快照。</section>';
    return;
  }
  const cat = factorCatalog || (factorCatalog = await api('factor/catalog'));
  const endDay = opts.last;
  const endYear = Number(endDay.slice(0, 4));
  const candidateStart = `${endYear - 1}-${endDay.slice(5)}`;
  const startDay = candidateStart < opts.first ? opts.first : (candidateStart > endDay ? opts.first : candidateStart);

  page.innerHTML = `<h1>因子研究</h1>
    <p>先检验因子本身的截面预测力与持有期衰减，再决定是否进入交易回测。</p>
    <div id="factorModeTabs" role="group" aria-label="研究方式">
      <button type="button" data-mode="single" aria-pressed="true">单因子检验</button>
      <button type="button" data-mode="corr" aria-pressed="false">多因子相关性</button>
      <button type="button" data-mode="library" aria-pressed="false">策略库说明</button>
    </div>
    <div id="factorSingle">
    <div id="factorSourceTabs" role="group" aria-label="因子来源">
      <button type="button" data-source="builtin" aria-pressed="true">内置因子</button>
      <button type="button" data-source="strategy" aria-pressed="false">已有策略信号</button>
    </div>
    <section id="factorSettings">
      <form id="factorForm" novalidate>
        <div class="fields">
          <label>选择因子<select name="key" id="factorKey"></select></label>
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
      <section id="corrSettings"><form id="corrForm" novalidate>
        <p>勾选 2 至 10 个内置因子或策略信号，按每日历史成分计算截面相关性并逐日平均。</p>
        <div class="corrChoices"><h3>内置因子</h3><div class="corrGrid">
          ${Object.entries(cat.builtin).map(([k, v]) => corrChoice('builtin', k, v)).join('')}</div>
          <h3>策略信号</h3><div class="corrGrid">
          ${Object.entries(cat.strategies).map(([k, v]) => corrChoice('strategy', k, v)).join('')}</div></div>
        <div class="fields">
          <label>股票池<select name="universe">${choices(cat.universes, cat.default_universe)}</select></label>
          <label>开始日期<input name="start" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(startDay)}"></label>
          <label>结束日期<input name="end" type="date" required min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(endDay)}"></label>
          <label>高相关阈值<input name="threshold" type="number" min="0.1" max="1" step="0.05" value="0.7" required></label>
        </div>
        <div class="row list"><small id="corrCount">已选 0 项</small><button class="primary" type="submit">计算相关性</button></div>
      </form></section>
      <div id="corrOutput" aria-live="polite"></div>
    </div>
    <div id="factorLibrary" hidden>${strategyLibrary(cat.strategies)}</div>`;

  let source = 'builtin';
  const form = $('factorForm');
  const keySelect = $('factorKey');
  const paramsBox = $('factorParams');
  const hintBox = $('factorHint');
  const output = $('factorOutput');
  const tabs = [...$('factorSourceTabs').querySelectorAll('button')];

  function populateKeys() {
    const pool = source === 'builtin' ? cat.builtin : cat.strategies;
    const entries = Object.entries(pool);
    keySelect.innerHTML = entries.map(([k, v]) => `<option value="${esc(k)}">${esc(v.title)} (${esc(k)})</option>`).join('');
    renderParams();
  }

  function renderParams() {
    const pool = source === 'builtin' ? cat.builtin : cat.strategies;
    const item = pool[keySelect.value];
    if (!item) {
      paramsBox.innerHTML = '';
      hintBox.textContent = '';
      return;
    }
    const entries = Object.entries(item.parameters || {});
    paramsBox.innerHTML = entries.map(([k, spec]) => {
      const val = spec.default != null ? spec.default : '';
      const min = spec.minimum != null ? ` min="${spec.minimum}"` : '';
      const max = spec.maximum != null ? ` max="${spec.maximum}"` : '';
      const step = spec.type === 'integer' ? ' step="1"' : ' step="any"';
      return `<label>${esc(spec.title || k)}<input type="number" data-param="${esc(k)}" value="${esc(val)}"${min}${max}${step} required></label>`;
    }).join('');
    const parts = [item.style ? `风格：${item.style}` : '', item.description, item.logic,
      item.direction, item.expression ? `公式：${item.expression}` : '',
      item.risk ? `风险提示：${item.risk}` : ''].filter(Boolean);
    hintBox.textContent = parts.join(' · ');
  }

  tabs.forEach(tab => {
    tab.onclick = () => {
      if (tab.dataset.source === source) return;
      source = tab.dataset.source;
      tabs.forEach(t => t.setAttribute('aria-pressed', String(t === tab)));
      populateKeys();
      output.innerHTML = '';
    };
  });
  keySelect.onchange = () => { renderParams(); output.innerHTML = ''; };
  populateKeys();

  function showResult(result, chosenHorizon) {
    const primary = chosenHorizon || result.horizons.find(h => h === 5 && result.results[String(h)]?.evaluated_days > 0)
      || result.horizons.find(h => result.results[String(h)]?.evaluated_days > 0)
      || result.horizons[0];
    output.innerHTML = renderFactorResult(result, primary);
    output.querySelectorAll('tr[data-horizon]').forEach(row => {
      const pick = () => showResult(result, Number(row.dataset.horizon));
      row.onclick = pick;
      row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } };
    });
  }

  const modeTabs = [...$('factorModeTabs').querySelectorAll('button')];
  const panels = {single: $('factorSingle'), corr: $('factorCorr'), library: $('factorLibrary')};
  modeTabs.forEach(tab => tab.onclick = () => {
    modeTabs.forEach(t => t.setAttribute('aria-pressed', String(t === tab)));
    for (const [mode, panel] of Object.entries(panels)) panel.hidden = mode !== tab.dataset.mode;
  });
  bindCorrelation(cat, modeTabs);

  form.onsubmit = async e => {
    e.preventDefault();
    const fd = new FormData(form);
    const params = {};
    for (const inp of paramsBox.querySelectorAll('input[data-param]')) {
      const raw = inp.value.trim();
      if (raw !== '') params[inp.dataset.param] = Number(raw);
    }
    const payload = {
      source,
      key: fd.get('key'),
      universe: fd.get('universe'),
      start: fd.get('start'),
      end: fd.get('end'),
      horizons: fd.get('horizons'),
      groups: Number(fd.get('groups')),
      params,
      snapshot: opts.snapshot,
    };
    const controls = [...form.elements, ...tabs];
    controls.forEach(c => { c.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面因子与未来收益，请稍候…</section>';
    try {
      const result = await api('factor/run', payload);
      if (!output.isConnected) return;
      showResult(result);
    } catch (err) {
      output.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      controls.forEach(c => { c.disabled = false; });
    }
  };
}

function corrChoice(source, key, item) {
  return `<label class="corrChoice"><input type="checkbox" data-source="${source}" data-key="${esc(key)}">
    <span>${esc(item.title)}<small>${esc(key)}</small></span></label>`;
}

function strategyLibrary(strategies) {
  const cards = Object.entries(strategies).map(([key, item]) => {
    const params = Object.entries(item.parameters || {}).map(([k, spec]) =>
      `${esc(spec.title || k)}${spec.default != null ? '：默认 ' + esc(spec.default) : ''}`).join('；') || '无可调参数';
    return `<article class="strategyCard"><div class="row"><h3>${esc(item.title)} <small>${esc(key)}</small></h3>
      ${item.style ? `<span class="pill">${esc(item.style)}</span>` : ''}</div>
      ${item.description ? `<p>${esc(item.description)}</p>` : ''}
      ${item.logic ? `<p><strong>核心逻辑：</strong>${esc(item.logic)}</p>` : ''}
      <p><strong>参数：</strong>${params}</p>
      ${item.risk ? `<p class="strategyRisk"><strong>风险提示：</strong>${esc(item.risk)}</p>` : ''}</article>`;
  });
  return cards.length ? `<div class="strategyLibrary">${cards.join('')}</div>` : '<section class="empty">暂无可用策略。</section>';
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
  const banner = result.high_correlation.length
    ? `<div class="corrWarning" role="status"><strong>发现 ${result.high_correlation.length} 组高相关（|Rank 相关| ≥ ${result.threshold}）</strong>
        <ul>${result.high_correlation.map(h => `<li>${esc(h.message)}</li>`).join('')}</ul></div>`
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
    <div class="list factorMeta">${result.items.map((x, i) => `<p>${i + 1}. ${esc(x.label)}（${x.source === 'builtin' ? '内置因子' : '策略信号'} ${esc(x.key)}，有效率 ${factorPct(x.valid_ratio, false)}）</p>`).join('')}
      <p>每个交易日在当日历史成分股中，对两项都有效的股票计算截面相关系数，再对有效交易日取平均。红色表示正相关，绿色表示负相关，颜色越深相关越强。</p></div>
  </section>`;
}

function bindCorrelation(cat, modeTabs) {
  const form = $('corrForm'), output = $('corrOutput');
  const boxes = [...form.querySelectorAll('input[type=checkbox]')];
  const update = () => { $('corrCount').textContent = `已选 ${boxes.filter(b => b.checked).length} 项`; output.innerHTML = ''; };
  boxes.forEach(b => b.onchange = update);
  function show(result, kind) {
    output.innerHTML = renderCorrelation(result, kind);
    output.querySelectorAll('#corrKind button').forEach(btn => btn.onclick = () => show(result, btn.dataset.kind));
  }
  form.onsubmit = async e => {
    e.preventDefault();
    const items = boxes.filter(b => b.checked).map(b => ({ source: b.dataset.source, key: b.dataset.key }));
    if (items.length < 2) { output.innerHTML = '<section class="error" role="alert">请至少勾选 2 个因子或策略。</section>'; return; }
    const fd = new FormData(form);
    const controls = [...form.elements, ...modeTabs];
    controls.forEach(c => { c.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面相关性，请稍候…</section>';
    try {
      const result = await api('factor/corr', {
        items, universe: fd.get('universe'), start: fd.get('start'), end: fd.get('end'),
        threshold: Number(fd.get('threshold')), snapshot: opts.snapshot,
      });
      if (output.isConnected) show(result, 'rank');
    } catch (err) {
      output.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    } finally {
      controls.forEach(c => { c.disabled = false; });
    }
  };
  form.oninput = () => { output.innerHTML = ''; };
}
