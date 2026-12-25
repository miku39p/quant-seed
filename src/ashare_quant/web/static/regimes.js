// Market regime rules, causal regime classification, and regime-conditioned factor/backtest analysis.
let selectedRuleId = '';
let renderToken = 0;
let lastMarket = null;
let lastFactor = null;
let lastBacktest = null;

function invalidateCache(ruleId = null) {
  const drop = item => !item
    || (opts.snapshot && item.snapshot && item.snapshot !== opts.snapshot)
    || (ruleId !== null && item.rule?.id === ruleId);
  if (drop(lastMarket)) lastMarket = null;
  if (drop(lastFactor)) lastFactor = null;
  if (drop(lastBacktest)) lastBacktest = null;
}

const STATE_META = {
  bull: {label: '上涨', cls: 'regime-bull'},
  bear: {label: '下跌', cls: 'regime-bear'},
  sideways: {label: '震荡', cls: 'regime-sideways'},
  panic: {label: '恐慌', cls: 'regime-panic'},
};

const pct = (v, signed = true) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v) * 100;
  return `${signed && n > 0 ? '+' : ''}${n.toFixed(2)}%`;
};

const num = (v, digits = 4, signed = false) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return `${signed && n > 0 ? '+' : ''}${n.toFixed(digits)}`;
};

const statePill = (state, label) => {
  const m = STATE_META[state] || {label: label || state, cls: ''};
  return `<span class="pill regimePill ${m.cls}">${esc(label || m.label)}</span>`;
};

const sampleBadge = (days, low, note) => {
  const base = `<span class="regimeSample">${days} 日</span>`;
  return low ? `${base} <span class="pill regimeWarn" title="${esc(note || '样本不足')}">样本不足</span>` : base;
};

function defaultStartDate(first, last) {
  if (!last) return '';
  const d = new Date(last + 'T00:00:00Z');
  if (Number.isNaN(d.getTime())) return first || '';
  d.setUTCFullYear(d.getUTCFullYear() - 1);
  const yearAgo = d.toISOString().slice(0, 10);
  return first && yearAgo < first ? first : yearAgo;
}

function ruleSummaryText(rule) {
  const c = rule.config;
  return `均线 MA${c.ma_window}（上涨 ≥ ${pct(c.bull_trend, false)} / 下跌 ≤ -${pct(c.bear_trend, false)}）· ` +
    `波动 ${c.vol_window} 日（恐慌 ≥ ${pct(c.panic_volatility, false)} 且趋势为负）· ` +
    `回撤 ${c.drawdown_window} 日（恐慌 ≤ -${pct(c.panic_drawdown, false)}）· 样本门槛 ${c.min_samples} 日`;
}

function renderMarketResult(data) {
  if (!data) return '';
  const latest = data.latest;
  const cards = data.order.map(state => {
    const s = data.summary[state];
    return `<article class="card regimeCard">
      <div class="row">${statePill(state, s.label)}${sampleBadge(s.days, s.low_sample, s.sample_note)}</div>
      <div class="regimeStatGrid">
        <div><small>占比</small><b>${pct(s.ratio, false)}</b></div>
        <div><small>出现段数</small><b>${s.episodes} 段</b></div>
        <div><small>区间基准</small><b>${pct(s.benchmark_return)}</b></div>
        <div><small>平均趋势</small><b>${pct(s.avg_trend)}</b></div>
        <div><small>平均波动</small><b>${pct(s.avg_volatility, false)}</b></div>
        <div><small>最深回撤</small><b>${pct(s.worst_drawdown, false)}</b></div>
      </div>
    </article>`;
  }).join('');

  const segRows = data.segments.slice(-30).reverse().map(seg => `<tr>
    <th scope="row">${statePill(seg.state, seg.label)}</th>
    <td data-label="开始日期">${esc(seg.start)}</td>
    <td data-label="结束日期">${esc(seg.end)}</td>
    <td data-label="交易日数">${seg.days} 日</td>
    <td data-label="基准收益">${pct(seg.benchmark_return)}</td>
  </tr>`).join('');

  return `<section class="regimeResult">
    <div class="row">
      <h3>市场状态分布 · ${esc(data.benchmark_label)}（${esc(data.actual_start)} 至 ${esc(data.actual_end)}）</h3>
      <small>最新状态（${esc(latest.date)}）：${statePill(latest.state, latest.label)} · 趋势 ${pct(latest.trend)} · 波动 ${pct(latest.volatility, false)} · 回撤 ${pct(latest.drawdown, false)}</small>
    </div>
    <p class="regimeNote">${esc(data.causal_note)}${data.rule.effective_date ? ` 当前规则「${esc(data.rule.name)}」生效日期：${esc(data.rule.effective_date)}。` : ''}</p>
    <div class="regimeCards">${cards}</div>
    <details class="list"><summary>查看近期市场状态切换段（共 ${data.segments.length} 段${data.segments.length > 30 ? '，展示最近 30 段' : ''}）</summary>
      <div tabindex="0" role="region" aria-labelledby="regimeSegTitle" class="tableWrap regimeTableWrap">
        <table class="factorTable regimeTable">
          <caption id="regimeSegTitle" class="srOnly">市场状态切换区间明细</caption>
          <thead><tr><th scope="col">状态</th><th scope="col">开始日期</th><th scope="col">结束日期</th><th scope="col">交易日数</th><th scope="col">基准收益</th></tr></thead>
          <tbody>${segRows}</tbody>
        </table>
      </div>
    </details>
  </section>`;
}

function renderFactorResult(data) {
  if (!data) return '';
  const blocks = data.factors.map((entry, idx) => {
    const capId = `regimeFactorCap_${idx}`;
    const rows = [
      {key: 'overall', label: '全区间总体', pill: '<span class="pill">全区间</span>', d: entry.overall},
      ...data.order.map(s => ({key: s, label: entry.regimes[s].label, pill: statePill(s, entry.regimes[s].label), d: entry.regimes[s]})),
    ].map(({pill, d}) => `<tr class="${d.low_sample ? 'regimeLowRow' : ''}">
      <th scope="row">${pill}</th>
      <td data-label="有效样本">${sampleBadge(d.evaluated_days, d.low_sample, d.sample_note)}</td>
      <td data-label="Rank IC">${num(d.rank_ic_mean, 4, true)}</td>
      <td data-label="Rank ICIR">${num(d.rank_icir, 3, true)}</td>
      <td data-label="胜率">${pct(d.rank_ic_positive_ratio, false)}</td>
      <td data-label="样本覆盖">${pct(d.coverage_ratio, false)}</td>
      <td data-label="多空均值">${pct(d.long_short_mean)}</td>
      <td data-label="单调性">${num(d.monotonicity, 3, true)}</td>
    </tr>`).join('');

    return `<article class="card regimeBlock">
      <div class="row">
        <div>
          <h4>${esc(entry.factor.label)}</h4>
          <small class="regimeMeta"><code>${esc(entry.factor.key)}</code> · 持有 ${data.horizon} 日 · ${esc(data.universe_title)} · 基准 ${esc(data.benchmark_label)}</small>
        </div>
        <small class="regimeMeta">预热 ${data.warmup_days} 日 · 样本门槛 ${data.min_samples} 日</small>
      </div>
      <div tabindex="0" role="region" aria-labelledby="${capId}" class="tableWrap regimeTableWrap">
        <table class="factorTable regimeTable">
          <caption id="${capId}" class="srOnly">${esc(entry.factor.label)} 在各市场状态下的因子表现</caption>
          <thead><tr>
            <th scope="col">市场状态</th><th scope="col">有效样本</th><th scope="col">Rank IC</th>
            <th scope="col">Rank ICIR</th><th scope="col">胜率</th><th scope="col">样本覆盖</th>
            <th scope="col">多空均值</th><th scope="col">单调性</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </article>`;
  }).join('');

  return `<section class="regimeResult">
    <div class="row">
      <h3>因子分阶段分析结果（${esc(data.actual_start)} 至 ${esc(data.actual_end)}）</h3>
      <small>${esc(data.entry_rule || '')}</small>
    </div>
    <p class="regimeNote">${esc(data.causal_note)}</p>
    ${blocks}
  </section>`;
}

function renderBacktestResult(data) {
  if (!data) return '';
  const blocks = data.cases.map((entry, idx) => {
    const capId = `regimeBtCap_${idx}`;
    const rows = [
      {pill: '<span class="pill">全区间</span>', d: entry.overall},
      ...data.order.map(s => ({pill: statePill(s, entry.regimes[s].label), d: entry.regimes[s]})),
    ].map(({pill, d}) => `<tr class="${d.low_sample ? 'regimeLowRow' : ''}">
      <th scope="row">${pill}</th>
      <td data-label="样本日数">${sampleBadge(d.sample_days, d.low_sample, d.sample_note)}</td>
      <td data-label="出现段数">${d.episodes} 段</td>
      <td data-label="策略净收益">${pct(d.net_return)}</td>
      <td data-label="基准收益">${pct(d.benchmark_return)}</td>
      <td data-label="超额收益">${pct(d.excess_return)}</td>
      <td data-label="子净值最大回撤">${pct(d.max_drawdown, false)}</td>
      <td data-label="日胜率">${pct(d.daily_win_rate, false)}</td>
    </tr>`).join('');

    return `<article class="card regimeBlock">
      <div class="row">
        <div>
          <h4>${esc(entry.run_name)} · ${esc(entry.case_key)}</h4>
          <small class="regimeMeta">策略 ${esc(entry.strategies.join(' + '))} · ${esc(entry.universe_title)} · ${esc(entry.actual_start)} 至 ${esc(entry.actual_end)}（${entry.trading_days} 日）</small>
        </div>
        <small class="regimeMeta">回测基准 ${esc(entry.run_benchmark_label)} · 状态基准 ${esc(data.benchmark_label)}</small>
      </div>
      ${entry.snapshot_mismatch ? `<p class="dupHint">提示：该回测归档快照为 ${esc(entry.run_snapshot)}，当前市场状态按最新快照 ${esc(data.snapshot)} 指数行情计算。</p>` : ''}
      <div tabindex="0" role="region" aria-labelledby="${capId}" class="tableWrap regimeTableWrap">
        <table class="factorTable regimeTable">
          <caption id="${capId}" class="srOnly">${esc(entry.run_name)} 在各市场状态下的策略表现</caption>
          <thead><tr>
            <th scope="col">市场状态</th><th scope="col">样本日数</th><th scope="col">出现段数</th>
            <th scope="col">策略净收益</th><th scope="col">基准收益</th><th scope="col">超额收益</th>
            <th scope="col">子净值最大回撤</th><th scope="col">日胜率</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </article>`;
  }).join('');

  return `<section class="regimeResult">
    <div class="row"><h3>策略回测分阶段分析结果</h3><small>样本门槛 ${data.min_samples} 日</small></div>
    <p class="regimeNote">${esc(data.alignment_note)}</p>
    ${blocks}
  </section>`;
}

function ensureDialog(id, titleId) {
  let d = $(id);
  if (!d) {
    d = document.createElement('dialog');
    d.id = id;
    d.className = 'regimeDialog';
    d.setAttribute('aria-labelledby', titleId);
    document.body.appendChild(d);
  }
  return d;
}

function openRuleDialog(meta, existing, onSaved) {
  const dialog = ensureDialog('regimeRuleDialog', 'regimeRuleTitle');
  const q = sel => dialog.querySelector(sel);
  const cfg = existing ? existing.config : meta.default_config;
  const bm = existing ? existing.benchmark : meta.default_benchmark;
  const eff = existing ? existing.effective_date : (opts.last || new Date().toISOString().slice(0, 10));
  dialog.innerHTML = `<form>
    <h2 id="regimeRuleTitle">${existing ? '编辑市场状态规则' : '新建市场状态规则'}</h2>
    <label>规则名称<input id="rrName" maxlength="64" required value="${esc(existing?.name || '')}" placeholder="例如，沪深 300 标准四态"></label>
    <div class="fields studyNames">
      <label>判定基准<select id="rrBenchmark">${choices(meta.benchmarks, bm)}</select></label>
      <label>生效日期<input id="rrEffective" type="date" required value="${esc(eff)}"></label>
    </div>
    <div class="fields regimeParamsGrid">
      <label>均线窗口（日）<input id="rrMa" type="number" min="5" max="250" step="1" required value="${cfg.ma_window}"></label>
      <label>波动窗口（日）<input id="rrVol" type="number" min="5" max="120" step="1" required value="${cfg.vol_window}"></label>
      <label>回撤窗口（日）<input id="rrDd" type="number" min="5" max="250" step="1" required value="${cfg.drawdown_window}"></label>
      <label>样本门槛（日）<input id="rrMin" type="number" min="1" max="250" step="1" required value="${cfg.min_samples}"></label>
      <label>上涨趋势（%）<input id="rrBull" type="number" min="0.1" max="50" step="0.1" required value="${(cfg.bull_trend * 100).toFixed(1)}"></label>
      <label>下跌趋势（%）<input id="rrBear" type="number" min="0.1" max="50" step="0.1" required value="${(cfg.bear_trend * 100).toFixed(1)}"></label>
      <label>恐慌回撤（%）<input id="rrPanicDd" type="number" min="0.5" max="80" step="0.5" required value="${(cfg.panic_drawdown * 100).toFixed(1)}"></label>
      <label>恐慌波动（%）<input id="rrPanicVol" type="number" min="1" max="200" step="1" required value="${(cfg.panic_volatility * 100).toFixed(0)}"></label>
    </div>
    <label>规则说明<textarea id="rrDesc" maxlength="500" rows="2" placeholder="记录设定依据与适用场景">${esc(existing?.description || '')}</textarea></label>
    <p id="rrError" class="error" role="alert"></p>
    <div class="row list">
      <button type="button" id="rrCancel">取消</button>
      <button type="submit" class="primary" id="rrSave">保存规则</button>
    </div>
  </form>`;
  dialog.showModal();
  q('#rrCancel').onclick = () => dialog.close();
  q('form').onsubmit = async e => {
    e.preventDefault();
    const btn = q('#rrSave');
    btn.disabled = true;
    q('#rrError').textContent = '';
    const payload = {
      name: q('#rrName').value.trim(),
      benchmark: q('#rrBenchmark').value,
      effective_date: q('#rrEffective').value,
      description: q('#rrDesc').value.trim(),
      config: {
        ma_window: Number(q('#rrMa').value),
        vol_window: Number(q('#rrVol').value),
        drawdown_window: Number(q('#rrDd').value),
        min_samples: Number(q('#rrMin').value),
        bull_trend: Number(q('#rrBull').value) / 100,
        bear_trend: Number(q('#rrBear').value) / 100,
        panic_drawdown: Number(q('#rrPanicDd').value) / 100,
        panic_volatility: Number(q('#rrPanicVol').value) / 100,
      },
    };
    try {
      const saved = existing
        ? await factorApi('regimes/rules/' + existing.id, 'PUT', payload)
        : await factorApi('regimes/rules', 'POST', payload);
      dialog.close();
      notice(`已保存市场状态规则「${saved.name}」（生效日期 ${saved.effective_date}）`);
      onSaved(saved);
    } catch (err) {
      q('#rrError').textContent = err.message;
      btn.disabled = false;
    }
  };
}

function openDeleteRuleDialog(rule, onDeleted) {
  const dialog = ensureDialog('regimeDeleteDialog', 'regimeDelTitle');
  const q = sel => dialog.querySelector(sel);
  dialog.innerHTML = `<form>
    <h2 id="regimeDelTitle">删除市场状态规则</h2>
    <p>确认删除规则「<b>${esc(rule.name)}</b>」（生效日期 ${esc(rule.effective_date)}）？</p>
    <p id="rdError" class="error" role="alert"></p>
    <div class="row list">
      <button type="button" id="rdCancel" autofocus>取消</button>
      <button type="submit" class="danger" id="rdConfirm">确认删除</button>
    </div>
  </form>`;
  dialog.showModal();
  q('#rdCancel').onclick = () => dialog.close();
  q('form').onsubmit = async e => {
    e.preventDefault();
    const btn = q('#rdConfirm');
    btn.disabled = true;
    q('#rdError').textContent = '';
    try {
      await factorApi('regimes/rules/' + rule.id, 'DELETE');
      dialog.close();
      notice(`已删除市场状态规则「${rule.name}」`);
      onDeleted();
    } catch (err) {
      q('#rdError').textContent = err.message;
      btn.disabled = false;
    }
  };
}

function availableBacktestCases(runs, models) {
  const out = [];
  for (const r of runs || []) {
    if (r.batch) continue;
    for (const c of r.cases || []) {
      if (c.status !== 'success') continue;
      const names = (c.config?.strategies || []).map(s => models[s.name]?.title || s.name).join(' + ');
      out.push({
        value: `${r.id}|${c.key}`,
        run_id: r.id,
        case_key: c.key,
        label: `${r.name || r.id} · ${c.key}（${names || '策略'} · ${r.options?.actual_start || ''}~${r.options?.actual_end || ''}）`,
      });
    }
  }
  return out;
}

export async function renderRegimes(current, container) {
  const token = ++renderToken;
  dispose = () => { if (renderToken === token) renderToken++; };
  const active = () => renderToken === token && current === version && container.isConnected && factorFilter.tab === 'regimes';

  let meta, runs, cat;
  try {
    [meta, runs, cat] = await Promise.all([api('regimes/rules'), api('runs'), api('factor/catalog')]);
  } catch (err) {
    if (active()) container.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    return;
  }
  if (!active()) return;

  invalidateCache();
  if (selectedRuleId && !meta.rules.some(r => String(r.id) === String(selectedRuleId))) {
    selectedRuleId = '';
  }

  const models = cat.signals ?? opts.models ?? {};
  const btCases = availableBacktestCases(runs, models);
  const modelEntries = Object.entries(models);
  const defaultChecked = new Set(
    ['low_volatility', 'momentum'].filter(k => models[k])
  );
  if (!defaultChecked.size && modelEntries.length) defaultChecked.add(modelEntries[0][0]);

  const startVal = defaultStartDate(opts.first, opts.last);
  const endVal = opts.last || '';

  const ruleOptions = [
    option('', '默认四态规则（临时）', String(selectedRuleId)),
    ...meta.rules.map(r => option(String(r.id), `${r.name}（${r.benchmark_label} · 生效 ${r.effective_date}）`, String(selectedRuleId))),
  ].join('');

  const factorBoxes = modelEntries.map(([key, m]) => `<label class="check regimePickItem">
    <input type="checkbox" data-regime-factor="${esc(key)}" ${defaultChecked.has(key) ? 'checked' : ''}>
    <span>${esc(m.title || key)} <small class="regimeMeta">${esc(key)}</small></span>
  </label>`).join('');

  const btBoxes = btCases.length
    ? btCases.map((item, i) => `<label class="check regimePickItem">
        <input type="checkbox" data-regime-bt="${esc(item.value)}" ${i === 0 ? 'checked' : ''}>
        <span>${esc(item.label)}</span>
      </label>`).join('')
    : '<p class="regimeMeta">暂无可分析的已完成普通回测或多区间回测。请先到 <a href="#new">回测管理</a> 运行回测。</p>';

  container.innerHTML = `
    <section class="regimePanel">
      <div class="row">
        <div>
          <h2>市场环境判定规则</h2>
          <p class="regimeMeta">按信号日已知的指数趋势、年化波动率与滚动回撤划分上涨、下跌、震荡、恐慌四种状态。</p>
        </div>
        <div class="tools">
          <button type="button" id="regimeNewRule">＋ 新建规则</button>
          <button type="button" class="subtle" id="regimeEditRule" hidden>编辑</button>
          <button type="button" class="subtle danger" id="regimeDeleteRule" hidden>删除</button>
        </div>
      </div>
      <div class="fields studyNames">
        <label>当前规则<select id="regimeRuleSelect">${ruleOptions}</select></label>
        <label id="regimeBenchWrap">临时基准<select id="regimeBench">${choices(meta.benchmarks, meta.default_benchmark)}</select></label>
      </div>
      <p id="regimeRuleSummary" class="regimeNote"></p>
      <div class="fields studyNames">
        <label>开始日期<input id="regimeStart" type="date" min="${esc(opts.first || '')}" max="${esc(opts.last || '')}" value="${esc(startVal)}"></label>
        <label>结束日期<input id="regimeEnd" type="date" min="${esc(opts.first || '')}" max="${esc(opts.last || '')}" value="${esc(endVal)}"></label>
      </div>
      <div class="row list">
        <small class="regimeMeta">提示：区间起始日需留出均线/波动/回撤预热交易日。</small>
        <button type="button" class="primary" id="runRegimeClassify">识别市场状态</button>
      </div>
      <p id="regimeClassifyError" class="error" role="alert"></p>
    </section>
    <div id="regimeClassifyOut">${renderMarketResult(lastMarket)}</div>

    <section class="regimePanel">
      <div class="row">
        <div>
          <h2>因子分阶段分析</h2>
          <p class="regimeMeta">勾选 1 至 ${meta.max_factors} 个因子（如低波动与动量），按市场状态对比 Rank IC、胜率、样本覆盖与多空收益。</p>
        </div>
      </div>
      <div class="fields regimeParamsGrid">
        <label>股票池<select id="regimeUniverse">${choices(opts.universes, 'csi300')}</select></label>
        <label>持有期（交易日）<select id="regimeHorizon">${[1, 5, 10, 20].map(h => option(String(h), h + ' 日', '5')).join('')}</select></label>
        <label>分组数<select id="regimeGroups">${[3, 5, 10].map(g => option(String(g), g + ' 组', '5')).join('')}</select></label>
      </div>
      <div class="regimePickGrid" id="regimeFactorPicks">${factorBoxes}</div>
      <div class="row list">
        <small class="regimeMeta" id="regimeFactorHint">已选 ${defaultChecked.size} / ${meta.max_factors} 个因子</small>
        <button type="button" class="primary" id="runRegimeFactors">运行因子分阶段分析</button>
      </div>
      <p id="regimeFactorError" class="error" role="alert"></p>
    </section>
    <div id="regimeFactorOut">${renderFactorResult(lastFactor)}</div>

    <section class="regimePanel">
      <div class="row">
        <div>
          <h2>策略回测分阶段分析</h2>
          <p class="regimeMeta">勾选 1 至 ${meta.max_backtests} 个已完成回测方案，按前一交易日收盘市场状态统计净收益、超额收益与最大回撤。</p>
        </div>
      </div>
      <div class="regimePickGrid" id="regimeBtPicks">${btBoxes}</div>
      <div class="row list">
        <small class="regimeMeta" id="regimeBtHint">${btCases.length ? `已选 1 / ${meta.max_backtests} 个方案` : ''}</small>
        <button type="button" class="primary" id="runRegimeBacktests" ${btCases.length ? '' : 'disabled'}>运行策略回测分阶段分析</button>
      </div>
      <p id="regimeBtError" class="error" role="alert"></p>
    </section>
    <div id="regimeBtOut">${renderBacktestResult(lastBacktest)}</div>`;

  const ruleSel = $('regimeRuleSelect');
  const benchSel = $('regimeBench');
  const benchWrap = $('regimeBenchWrap');
  const editBtn = $('regimeEditRule');
  const delBtn = $('regimeDeleteRule');
  const summaryEl = $('regimeRuleSummary');

  const currentRuleObj = () => meta.rules.find(r => String(r.id) === ruleSel.value) || null;
  const syncRuleUI = () => {
    selectedRuleId = ruleSel.value;
    const saved = currentRuleObj();
    benchWrap.hidden = Boolean(saved);
    editBtn.hidden = !saved;
    delBtn.hidden = !saved;
    if (saved) {
      summaryEl.textContent = `生效日期 ${saved.effective_date} · ${saved.benchmark_label} · ${ruleSummaryText(saved)}` +
        (saved.description ? ` · ${saved.description}` : '');
    } else {
      summaryEl.textContent = `临时规则 · ${meta.benchmarks[benchSel.value] || benchSel.value} · ${ruleSummaryText({config: meta.default_config})}`;
    }
  };
  syncRuleUI();
  ruleSel.onchange = syncRuleUI;
  benchSel.onchange = syncRuleUI;

  const rulePayload = () => {
    const saved = currentRuleObj();
    return saved ? {rule_id: saved.id} : {benchmark: benchSel.value};
  };

  $('regimeNewRule').onclick = () => openRuleDialog(meta, null, saved => {
    selectedRuleId = String(saved.id);
    if (active()) renderRegimes(current, container);
  });
  editBtn.onclick = () => {
    const saved = currentRuleObj();
    if (saved) openRuleDialog(meta, saved, updated => {
      selectedRuleId = String(updated.id);
      invalidateCache(updated.id);
      if (active()) renderRegimes(current, container);
    });
  };
  delBtn.onclick = () => {
    const saved = currentRuleObj();
    if (saved) openDeleteRuleDialog(saved, () => {
      selectedRuleId = '';
      invalidateCache(saved.id);
      if (active()) renderRegimes(current, container);
    });
  };

  const bindPickLimit = (boxId, attr, limit, hintId, unit) => {
    const box = $(boxId);
    box.onchange = e => {
      const checked = [...box.querySelectorAll(`input[${attr}]:checked`)];
      if (checked.length > limit) {
        e.target.checked = false;
        notice(`一次最多选择 ${limit} 个${unit}`);
        return;
      }
      notice();
      $(hintId).textContent = `已选 ${checked.length} / ${limit} 个${unit}`;
    };
  };
  bindPickLimit('regimeFactorPicks', 'data-regime-factor', meta.max_factors, 'regimeFactorHint', '因子');
  bindPickLimit('regimeBtPicks', 'data-regime-bt', meta.max_backtests, 'regimeBtHint', '方案');

  let classifySeq = 0, factorSeq = 0, btSeq = 0;

  $('runRegimeClassify').onclick = async () => {
    const seq = ++classifySeq;
    const btn = $('runRegimeClassify');
    btn.disabled = true;
    $('regimeClassifyError').textContent = '';
    try {
      const res = await api('regimes/classify', {
        ...rulePayload(),
        start: $('regimeStart').value,
        end: $('regimeEnd').value,
        ...(opts.snapshot ? {snapshot: opts.snapshot} : {}),
      });
      if (!active() || seq !== classifySeq) return;
      lastMarket = res;
      $('regimeClassifyOut').innerHTML = renderMarketResult(res);
    } catch (err) {
      if (active() && seq === classifySeq) $('regimeClassifyError').textContent = err.message;
    } finally {
      if (active() && seq === classifySeq) btn.disabled = false;
    }
  };

  $('runRegimeFactors').onclick = async () => {
    const keys = [...$('regimeFactorPicks').querySelectorAll('input[data-regime-factor]:checked')]
      .map(el => el.dataset.regimeFactor);
    if (!keys.length) {
      $('regimeFactorError').textContent = '请至少勾选一个因子或策略';
      return;
    }
    const seq = ++factorSeq;
    const btn = $('runRegimeFactors');
    btn.disabled = true;
    $('regimeFactorError').textContent = '';
    try {
      const res = await api('regimes/factors', {
        ...rulePayload(),
        items: keys,
        universe: $('regimeUniverse').value,
        start: $('regimeStart').value,
        end: $('regimeEnd').value,
        horizon: Number($('regimeHorizon').value),
        groups: Number($('regimeGroups').value),
        ...(opts.snapshot ? {snapshot: opts.snapshot} : {}),
      });
      if (!active() || seq !== factorSeq) return;
      lastFactor = res;
      $('regimeFactorOut').innerHTML = renderFactorResult(res);
    } catch (err) {
      if (active() && seq === factorSeq) $('regimeFactorError').textContent = err.message;
    } finally {
      if (active() && seq === factorSeq) btn.disabled = false;
    }
  };

  $('runRegimeBacktests').onclick = async () => {
    const items = [...$('regimeBtPicks').querySelectorAll('input[data-regime-bt]:checked')].map(el => {
      const [run_id, case_key] = el.dataset.regimeBt.split('|');
      return {run_id, case_key};
    });
    if (!items.length) {
      $('regimeBtError').textContent = '请至少勾选一个回测方案';
      return;
    }
    const seq = ++btSeq;
    const btn = $('runRegimeBacktests');
    btn.disabled = true;
    $('regimeBtError').textContent = '';
    try {
      const res = await api('regimes/backtests', {
        ...rulePayload(),
        items,
        ...(opts.snapshot ? {snapshot: opts.snapshot} : {}),
      });
      if (!active() || seq !== btSeq) return;
      lastBacktest = res;
      $('regimeBtOut').innerHTML = renderBacktestResult(res);
    } catch (err) {
      if (active() && seq === btSeq) $('regimeBtError').textContent = err.message;
    } finally {
      if (active() && seq === btSeq) btn.disabled = false;
    }
  };
}
