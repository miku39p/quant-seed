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

const FACTOR_KIND_LABEL = {single: '单因子检验', corr: '多因子相关性'};

function archiveBanner(entry) {
  const id = entry.result?.archive_id;
  if (!id) return '';
  const a = entry.archive;
  if (a === null) return '<div class="archiveBanner muted">对应的研究归档已删除。</div>';
  const star = a?.favorite;
  return `<div class="archiveBanner" data-archive-banner="${id}">
    <span>已自动归档${a ? '为「' + esc(a.name) + '」' : ''}${a?.note ? ' · 备注：' + esc(a.note.length > 40 ? a.note.slice(0, 40) + '…' : a.note) : ''}</span>
    <span class="archiveBannerTools">
      <button type="button" class="subtle star" data-banner-fav aria-pressed="${!!star}">${star ? '★ 已收藏' : '☆ 收藏'}</button>
      <button type="button" class="subtle" data-banner-edit>编辑备注</button>
      <a href="#factor/archive/${id}">查看归档 →</a>
    </span></div>`;
}

async function loadBannerArchive(entry) {
  const id = entry.result?.archive_id;
  if (!id) return;
  try {
    const record = await factorApi('factor/archive/' + id);
    entry.archive = record;
  } catch {
    entry.archive = null;
  }
}

function bindArchiveBanner(container, entry, mode, refresh) {
  const banner = container.querySelector('[data-archive-banner]');
  if (!banner) return;
  const id = Number(banner.dataset.archiveBanner);
  banner.querySelector('[data-banner-fav]').onclick = async e => {
    e.currentTarget.disabled = true;
    try {
      const updated = await factorApi('factor/archive/' + id, 'PATCH', {favorite: !entry.archive?.favorite});
      entry.archive = {...entry.archive, ...updated};
      saveFactorSession(mode, entry);
      refresh();
    } catch (err) { notice(err.message); e.currentTarget.disabled = false; }
  };
  banner.querySelector('[data-banner-edit]').onclick = () => editArchive(entry.archive || {id}, updated => {
    entry.archive = {...entry.archive, ...updated};
    saveFactorSession(mode, entry);
    refresh();
  });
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
      <button type="button" role="tab" data-mode="archive" aria-selected="false" aria-pressed="false">研究归档</button>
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
    <div id="factorArchive" hidden></div>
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
    output.innerHTML = archiveBanner(entry) + renderFactorResult(result, primary);
    bindArchiveBanner(output, entry, 'single', () => showResult(entry));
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
  const panels = {single: $('factorSingle'), corr: $('factorCorr'), archive: $('factorArchive'), library: $('factorLibrary')};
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
    const target = tab.dataset.mode === 'archive' ? '#factor/archive' : '#factor';
    if (location.hash !== target) history.replaceState(null, '', target);
    if (tab.dataset.mode === 'archive') bindArchive(['factor', 'archive'], modeTabs, selectMode);
    else { archiveToken++; $('factorArchive').innerHTML = ''; }
  });
  dispose = bindCorrelation(modeTabs, requestItem);
  form.oninput = () => { output.innerHTML = ''; };

  async function finishRun(run) {
    const controls = [...form.elements, ...modeTabs];
    controls.forEach(control => { control.disabled = true; });
    output.innerHTML = '<section class="empty">正在计算截面因子与未来收益，请稍候…</section>';
    try {
      const entry = await run.promise;
      await loadBannerArchive(entry);
      saveFactorSession('single', entry);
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
  else if (recent?.result) {
    showResult(recent);
    if (recent.result.archive_id) loadBannerArchive(recent).then(() => {
      if (output.isConnected && !pendingFactorRun) showResult(recent);
    });
  }
  const parts = location.hash.slice(1).split('/');
  if (parts[1] === 'archive' || parts[1] === 'compare') {
    selectMode('archive');
    bindArchive(parts, modeTabs, selectMode);
  } else if (Object.hasOwn(panels, lastMode) && lastMode === 'archive') {
    bindArchive(['factor', 'archive'], modeTabs, selectMode);
  }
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
    output.innerHTML = archiveBanner(entry) + renderCorrelation(result, kind);
    bindArchiveBanner(output, entry, 'corr', () => show(entry));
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
      await loadBannerArchive(entry);
      saveFactorSession('corr', entry);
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
  else if (recent?.result) {
    show(recent);
    if (recent.result.archive_id) loadBannerArchive(recent).then(() => {
      if (output.isConnected && pendingFactorRun?.mode !== 'corr') show(recent);
    });
  }
  return () => listeners.abort();
}

// ---------- 研究归档 ----------
const MAX_ARCHIVE_COMPARE = 6;
const archiveFilter = {kind: '', favorite: false, query: ''};
const archivePicks = new Set();
const ARCHIVE_COLORS = ['#0c6855', '#b63d29', '#2f5fa8', '#b7791f', '#7a4ba8', '#3b8c8c'];
let archiveToken = 0;

function archiveTime(value) {
  return String(value || '').replace('T', ' ').slice(0, 16);
}

function archiveFactors(a) {
  return a.factors.map(f => f.label).join('、');
}

function archiveMetrics(a) {
  if (a.kind === 'corr') {
    return '<div class="archiveStats">' +
      '<span><small>信号数</small><b>' + a.factors.length + '</b></span>' +
      '<span><small>配对数</small><b>' + a.pair_count + '</b></span>' +
      '<span><small>高相关对数</small><b class="' + (a.high_corr_count ? 'down' : '') + '">' + a.high_corr_count + '</b></span>' +
      '<span><small>最大 |Rank 相关|</small><b>' + (a.max_abs_corr == null ? '—' : a.max_abs_corr.toFixed(2)) + '</b></span>' +
    '</div>';
  }
  return '<div class="archiveStats">' +
    '<span><small>Rank IC（' + a.horizon + ' 日）</small><b class="' + factorColorClass(a.rank_ic_mean) + '">' + factorFmt(a.rank_ic_mean, 4, true) + '</b></span>' +
    '<span><small>Rank ICIR</small><b class="' + factorColorClass(a.rank_icir) + '">' + factorFmt(a.rank_icir, 2, true) + '</b></span>' +
    '<span><small>多空收益</small><b class="' + factorColorClass(a.long_short) + '">' + factorPct(a.long_short, true) + '</b></span>' +
    '<span><small>胜率</small><b>' + factorPct(a.win_rate, false) + '</b></span>' +
  '</div>';
}

function archiveCard(a) {
  const note = a.note ? '<p class="note archiveNote">' + esc(a.note.length > 120 ? a.note.slice(0, 120) + '…' : a.note) + '</p>' : '';
  const pick = a.kind === 'single'
    ? '<label class="check"><input type="checkbox" data-archive-pick="' + a.id + '" aria-label="对比 ' + esc(a.name) + '" ' + (archivePicks.has(a.id) ? 'checked' : '') + '>对比</label>' : '';
  return '<div class="swipe signal-swipe archiveSwipe" data-archive="' + a.id + '">' +
    '<button class="removeCase" data-archive-delete="' + a.id + '" tabindex="-1" aria-hidden="true">删除</button>' +
    '<div class="swipeSurface archiveCard">' +
      '<div class="archiveHead">' +
        '<a class="archiveTitle" href="#factor/archive/' + a.id + '"><h3>' + (a.favorite ? '<span class="archiveStar" aria-label="已收藏">★</span> ' : '') + esc(a.name) + '</h3></a>' +
        '<span class="pill archiveKind ' + a.kind + '">' + FACTOR_KIND_LABEL[a.kind] + '</span>' +
      '</div>' +
      '<p class="archiveMeta">' + esc(a.universe_title) + ' · ' + esc(a.actual_start) + ' 至 ' + esc(a.actual_end) +
        (a.kind === 'corr' ? ' · ' + esc(archiveFactors(a)) : ' · ' + a.groups + ' 组') + ' · 归档于 ' + esc(archiveTime(a.created)) + '</p>' +
      archiveMetrics(a) + note +
      '<div class="caseTools archiveTools">' + pick +
        '<button class="subtle star" aria-pressed="' + a.favorite + '" data-archive-fav="' + a.id + '">' + (a.favorite ? '★ 已收藏' : '☆ 收藏') + '</button>' +
        '<button class="subtle" data-archive-edit="' + a.id + '">编辑名称和备注</button>' +
        '<a href="#factor/archive/' + a.id + '">查看详情 →</a>' +
        '<button class="subtle caseMore" aria-label="删除归档 ' + esc(a.name) + '" data-archive-more="' + a.id + '">•••</button>' +
      '</div>' +
    '</div></div>';
}

function archivePickBar() {
  const n = archivePicks.size;
  return '<div id="archivePickBar" ' + (n ? '' : 'hidden') + '>' +
    '<span id="archivePicked" aria-live="polite">' + (n === 1 ? '已选 1 条，再选 1 条' : '已选 ' + n + ' 条单因子检验') + '</span>' +
    '<button type="button" class="subtle" id="archiveClearPicks">清空</button>' +
    '<button type="button" class="primary" id="archiveComparePicks" ' + (n < 2 ? 'disabled' : '') + '>开始对比</button>' +
  '</div>';
}

function confirmArchiveDelete(a, done) {
  const dialog = $('caseOptions');
  const blocked = a.favorite ? '请先取消收藏，再删除归档。' : '';
  dialog.innerHTML = '<h2 id="optionTitle">删除研究归档？</h2>' +
    '<p>' + esc(a.name) + '</p><p>' + esc(a.universe_title) + ' · ' + esc(a.actual_start) + ' 至 ' + esc(a.actual_end) + ' · ' + esc(archiveTime(a.created)) + ' 归档</p>' +
    '<p class="deleteInfo">' + (blocked || '将删除这条归档的完整结果、名称和备注。删除后无法恢复。') + '</p>' +
    '<p role="alert" class="error" id="deleteError"></p>' +
    '<div class="row"><button id="dismiss" autofocus>取消</button>' +
      (blocked ? '' : '<button class="confirmDelete" id="removeResult">确认删除</button>') + '</div>';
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
  const row = page.querySelector('.archiveSwipe[data-archive="' + a.id + '"]');
  if (row) reveal(row, false);
  dialog.showModal();
}

function bindArchive(parts, modeTabs, selectMode) {
  const box = $('factorArchive');
  if (!box) return;
  selectMode('archive');
  const token = ++archiveToken;
  if (parts[1] === 'compare') return renderArchiveCompare(box, (parts[2] || '').split(',').map(Number).filter(Boolean), token);
  if (parts[1] === 'archive' && parts[2]) {
    const id = Number(parts[2]);
    if (!Number.isInteger(id) || id <= 0) return archiveMissing(box, Error('研究归档编号无效'));
    return renderArchiveDetail(box, id, token);
  }
  return renderArchiveList(box, token);
}

async function renderArchiveList(box, token) {
  box.innerHTML = '<section id="archiveFilters">' +
    '<div class="row archiveFilterRow">' +
      '<div id="archiveKindTabs" class="risk-tabs" role="tablist" aria-label="归档类型">' +
        '<button type="button" role="tab" data-kind="" aria-selected="' + (archiveFilter.kind === '') + '" aria-pressed="' + (archiveFilter.kind === '') + '">全部</button>' +
        '<button type="button" role="tab" data-kind="single" aria-selected="' + (archiveFilter.kind === 'single') + '" aria-pressed="' + (archiveFilter.kind === 'single') + '">单因子</button>' +
        '<button type="button" role="tab" data-kind="corr" aria-selected="' + (archiveFilter.kind === 'corr') + '" aria-pressed="' + (archiveFilter.kind === 'corr') + '">相关性</button>' +
      '</div>' +
      '<label class="check"><input type="checkbox" id="archiveFavorites" ' + (archiveFilter.favorite ? 'checked' : '') + '>仅看收藏</label>' +
    '</div>' +
    '<input class="search" type="search" id="archiveSearch" placeholder="搜索名称、备注、因子、股票池或日期" aria-label="搜索研究归档" value="' + esc(archiveFilter.query) + '">' +
    '<p class="hint archiveHint">单因子检验和多因子相关性完成后会自动归档。勾选 2 至 ' + MAX_ARCHIVE_COMPARE + ' 条单因子检验即可跨区间对比。</p>' +
  '</section>' +
  '<div id="archiveList" aria-live="polite"><section class="empty">正在读取研究归档…</section></div>' +
  archivePickBar();
  let records = [];
  try {
    records = await factorApi('factor/archive');
  } catch (err) {
    if (token === archiveToken && box.isConnected) $('archiveList').innerHTML = '<section class="error" role="alert">' + esc(err.message) + '</section>';
    return;
  }
  if (token !== archiveToken || !box.isConnected) return;
  for (const id of [...archivePicks]) if (!records.some(r => r.id === id && r.kind === 'single')) archivePicks.delete(id);

  const list = $('archiveList');
  const updateBar = () => {
    const bar = $('archivePickBar');
    if (!bar) return;
    bar.outerHTML = archivePickBar();
    box.classList.toggle('archivePicking', archivePicks.size > 0);
    bindBar();
  };
  function bindBar() {
    const clear = $('archiveClearPicks'), start = $('archiveComparePicks');
    if (clear) clear.onclick = () => {
      archivePicks.clear();
      list.querySelectorAll('[data-archive-pick]').forEach(b => { b.checked = false; });
      updateBar();
    };
    if (start) start.onclick = () => { location.hash = '#factor/compare/' + [...archivePicks].sort((a, b) => a - b).join(','); };
  }
  function render() {
    const q = archiveFilter.query.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = records.filter(a => (!archiveFilter.kind || a.kind === archiveFilter.kind)
      && (!archiveFilter.favorite || a.favorite)
      && q.every(word => [a.name, a.note, a.universe_title, a.universe, a.actual_start, a.actual_end,
        archiveTime(a.created), archiveFactors(a), a.factors.map(f => f.key).join(' '),
        FACTOR_KIND_LABEL[a.kind]].join(' ').toLowerCase().includes(word)));
    const filtered = archiveFilter.kind || archiveFilter.favorite || q.length;
    list.innerHTML = shown.length
      ? '<p class="archiveCount"><small>共 ' + shown.length + ' 条' + (filtered ? '（已筛选，全部 ' + records.length + ' 条）' : '') + '</small></p>' + shown.map(archiveCard).join('')
      : '<section class="empty">' + (records.length ? '没有匹配的研究归档。' : '还没有研究归档。运行一次单因子检验或多因子相关性后会自动保存在这里。') + '</section>';
    updateBar();
  }
  const rerender = async () => {
    records = await factorApi('factor/archive');
    if (token === archiveToken && list.isConnected) render();
  };
  $('archiveKindTabs').onclick = e => {
    const b = e.target.closest('button');
    if (!b) return;
    archiveFilter.kind = b.dataset.kind;
    $('archiveKindTabs').querySelectorAll('button').forEach(x => {
      const on = String(x === b);
      x.setAttribute('aria-selected', on);
      x.setAttribute('aria-pressed', on);
    });
    render();
  };
  $('archiveFavorites').onchange = e => { archiveFilter.favorite = e.target.checked; render(); };
  $('archiveSearch').oninput = e => { archiveFilter.query = e.target.value; render(); };
  list.onclick = async e => {
    const t = e.target;
    const link = t.closest('a[href^="#factor/archive/"]');
    if (link) { try { sessionStorage.removeItem('quant.factor.archiveBack.' + link.getAttribute('href').split('/')[2]); } catch {} }
    const pick = t.closest('[data-archive-pick]');
    if (pick) {
      const id = Number(pick.dataset.archivePick);
      if (pick.checked) {
        if (archivePicks.size >= MAX_ARCHIVE_COMPARE) {
          pick.checked = false;
          notice(`一次最多对比 ${MAX_ARCHIVE_COMPARE} 条研究归档`);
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
    const fav = t.closest('[data-archive-fav]');
    if (fav) {
      const a = records.find(r => r.id === Number(fav.dataset.archiveFav));
      if (!a) return;
      if (a.favorite && !confirm('取消收藏这条研究归档吗？')) return;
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
      if (!a) return;
      editArchive(a, updated => { Object.assign(a, updated); render(); });
      return;
    }
    const del = t.closest('[data-archive-delete],[data-archive-more]');
    if (del) {
      const id = Number(del.dataset.archiveDelete ?? del.dataset.archiveMore);
      const a = records.find(r => r.id === id);
      if (!a) return;
      confirmArchiveDelete(a, () => rerender().catch(err => notice(err.message)));
    }
  };
  render();
}

function archiveDetailHeader(a) {
  let back = '';
  try { back = sessionStorage.getItem('quant.factor.archiveBack.' + a.id) || ''; } catch {}
  const fromCompare = back.startsWith('#factor/compare/');
  return '<section class="archiveDetailHead" data-archive-head="' + a.id + '">' +
    '<div class="row"><a href="' + (fromCompare ? esc(back) : '#factor/archive') + '">← ' + (fromCompare ? '返回对比' : '返回研究归档') + '</a>' +
    '<span class="pill archiveKind ' + a.kind + '">' + FACTOR_KIND_LABEL[a.kind] + '</span></div>' +
    '<div class="archiveHead"><h2>' + (a.favorite ? '<span class="archiveStar">★</span> ' : '') + esc(a.name) + '</h2></div>' +
    '<p class="archiveMeta">归档于 ' + esc(archiveTime(a.created)) + (a.updated !== a.created ? ' · 更新于 ' + esc(archiveTime(a.updated)) : '') + '</p>' +
    (a.note ? '<p class="note">' + esc(a.note) + '</p>' : '<p class="muted archiveNoNote">暂无备注。</p>') +
    '<div class="tools archiveTools">' +
      '<button type="button" class="subtle star" aria-pressed="' + a.favorite + '" data-detail-fav>' + (a.favorite ? '★ 已收藏' : '☆ 收藏') + '</button>' +
      '<button type="button" class="subtle" data-detail-edit>编辑名称和备注</button>' +
      '<button type="button" class="subtle archiveDelete" data-detail-delete>删除</button>' +
    '</div>' +
  '</section>';
}

function bindDetailHeader(box, a, refresh, afterDelete) {
  box.querySelector('[data-detail-fav]').onclick = async e => {
    if (a.favorite && !confirm('取消收藏这条研究归档吗？')) return;
    e.currentTarget.disabled = true;
    try {
      Object.assign(a, await factorApi('factor/archive/' + a.id, 'PATCH', {favorite: !a.favorite}));
      refresh();
    } catch (err) { notice(err.message); e.currentTarget.disabled = false; }
  };
  box.querySelector('[data-detail-edit]').onclick = () => editArchive(a, updated => { Object.assign(a, updated); refresh(); });
  box.querySelector('[data-detail-delete]').onclick = () => confirmArchiveDelete(a, afterDelete);
}

function archiveMissing(box, err) {
  box.innerHTML = '<section class="error" role="alert">' + esc(err.message) + '</section><p><a href="#factor/archive">← 返回研究归档</a></p>';
}

async function renderArchiveDetail(box, id, token) {
  box.innerHTML = '<section class="empty">正在读取研究归档…</section>';
  let a;
  try {
    a = await factorApi('factor/archive/' + id);
  } catch (err) {
    if (token === archiveToken && box.isConnected) archiveMissing(box, err);
    return;
  }
  if (token !== archiveToken || !box.isConnected) return;
  const view = {horizon: a.horizon, kind: 'rank'};
  function draw() {
    const body = a.kind === 'single' ? renderFactorResult(a.result, view.horizon) : renderCorrelation(a.result, view.kind);
    box.innerHTML = archiveDetailHeader(a) + '<div id="archiveDetailBody">' + body + '</div>';
    bindDetailHeader(box, a, draw, () => { location.hash = '#factor/archive'; });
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
  if (!valid.length) return '<p class="empty">所选归档缺少可比较的持有期结果。</p>';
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
  if (!valid.length) return '<p class="empty">所选归档缺少分组收益。</p>';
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

async function renderArchiveCompare(box, ids, token) {
  box.innerHTML = '<section class="empty">正在读取对比数据…</section>';
  let cmp;
  try {
    cmp = await factorApi('factor/archive/compare', 'POST', {ids});
  } catch (err) {
    if (token === archiveToken && box.isConnected) archiveMissing(box, err);
    return;
  }
  if (token !== archiveToken || !box.isConnected) return;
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
  box.innerHTML = '<section class="archiveDetailHead">' +
      '<div class="row"><a href="#factor/archive">← 返回研究归档</a><span class="pill">跨区间对比 · ' + cmp.records.length + ' 条</span></div>' +
      '<h2>单因子检验对比</h2>' +
      '<p class="archiveMeta">指标取各归档默认展示的持有期；高亮为该项绝对值（胜率、覆盖率为数值）最佳的记录，标「不同」的是各记录之间不一致的设置。</p>' +
    '</section>' +
    '<section><div class="row"><h2>指标与设置</h2></div>' + compareTable(cmp) + '</section>' +
    '<div class="factorGrid">' +
      '<section><div class="row"><h2>持有期衰减对比</h2><small>Rank IC</small></div>' +
        renderDecayCompareChart(cmp) + compareLegend(cmp) +
        '<div class="tableWrap"><table class="factorTable compact"><thead>' + decayHead + '</thead><tbody>' + decayRows + '</tbody></table></div>' +
      '</section>' +
      '<section><div class="row"><h2>分组平均收益对比</h2><small>按分组相对位置对齐</small></div>' +
        renderQuantileCompareChart(cmp) + compareLegend(cmp, i => '（持有 ' + cmp.quantiles[i].horizon + ' 日，' + cmp.quantiles[i].groups + ' 组）') +
        '<div class="tableWrap"><table class="factorTable compact"><thead><tr><th>记录</th><th>最低组</th><th>最高组</th><th>多空</th></tr></thead><tbody>' + quantileRows + '</tbody></table></div>' +
      '</section>' +
    '</div>';
}
