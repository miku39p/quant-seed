'use strict';

async function riskRequest(url, method, body) {
  const response = await fetch('/api/' + url, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-Quant-Seed': '1' },
    body: JSON.stringify(body ?? {}),
  });
  if (!response.headers.get('Content-Type')?.includes('application/json')) {
    throw Error('连接中断或登录已过期，请刷新页面');
  }
  const data = await response.json();
  if (!response.ok) throw Error(data.error || '请求失败');
  return data;
}

function riskRuleTags(kind, cfg) {
  if (!cfg) return [];
  const tags = [];
  if (kind === 'signal') {
    const ma = cfg.benchmark_ma;
    if (ma?.enabled) {
      const bname = opts?.benchmarks?.[ma.benchmark] || ma.benchmark;
      const target = ma.below_exposure === 0 ? '空仓' : `降仓至 ${Math.round(ma.below_exposure * 100)}%`;
      tags.push(`${bname} 破 MA${ma.window} ${target}`);
    }
    const cap = cfg.max_weight;
    if (cap?.enabled) {
      const mode = cap.mode === 'redistribute' ? '按比例重分配' : '超出留现金';
      tags.push(`单票上限 ${Math.round(cap.limit * 100)}%（${mode}）`);
    }
    const liq = cfg.min_amount;
    if (liq?.enabled) {
      tags.push(`${liq.window}日均成交额 ≥ ${liq.min_wan}万`);
    }
  } else if (kind === 'account') {
    const sl = cfg.stop_loss;
    if (sl?.enabled) tags.push(`个股止损 -${Math.round(sl.threshold * 100)}%`);
    const ts = cfg.trailing_stop;
    if (ts?.enabled) {
      const act = ts.activation > 0 ? `（盈利≥${Math.round(ts.activation * 100)}%激活）` : '';
      tags.push(`移动止盈 -${Math.round(ts.drawdown * 100)}%${act}`);
    }
    if ((sl?.enabled || ts?.enabled) && cfg.cooldown_days > 0) {
      tags.push(`冷却 ${cfg.cooldown_days} 交易日`);
    }
    const pdd = cfg.portfolio_drawdown;
    if (pdd?.enabled) {
      const act = pdd.reduced_exposure === 0 ? '清仓' : `降仓至 ${Math.round(pdd.reduced_exposure * 100)}%`;
      tags.push(`组合回撤 -${Math.round(pdd.max_drawdown * 100)}% ${act}（${pdd.recovery_days}日恢复）`);
    }
  }
  return tags;
}

function riskSummaryText(snap) {
  if (!snap) return '无';
  const tags = riskRuleTags(snap.kind, snap.config);
  const name = snap.name || (snap.kind === 'signal' ? '信号风控' : '账户风控');
  return tags.length ? `${name}（${tags.join(' · ')}）` : name;
}

function canonicalRiskJson(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + value.map(canonicalRiskJson).join(',') + ']';
  return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonicalRiskJson(value[k])).join(',') + '}';
}

function riskSelectHtml(kind, currentSnap, presets, { inheritOption = false } = {}) {
  const list = (presets && presets[kind]) || [];
  const parts = [];
  if (inheritOption) {
    parts.push('<option value="__inherit__" selected>沿用信号所属方案（默认）</option>');
  }
  parts.push(`<option value=""${!inheritOption && !currentSnap ? ' selected' : ''}>无</option>`);
  let matched = false;
  const snapCfg = currentSnap ? canonicalRiskJson(currentSnap.config) : null;
  for (const item of list) {
    const sel = !inheritOption && currentSnap && currentSnap.preset_id === item.id && snapCfg === canonicalRiskJson(item.config);
    if (sel) matched = true;
    parts.push(`<option value="${item.id}"${sel ? ' selected' : ''}>${esc(item.name)}</option>`);
  }
  if (!inheritOption && currentSnap && !matched) {
    parts.push(`<option value="__snapshot__" selected>${esc(currentSnap.name || '已固化风控')}（已固化快照）</option>`);
  }
  return parts.join('');
}

function renderRiskDetailRows(kind, cfg, benchmarks) {
  const rows = [];
  if (kind === 'signal') {
    const ma = cfg?.benchmark_ma;
    rows.push(['基准均线择时', ma?.enabled
      ? `${benchmarks[ma.benchmark] || ma.benchmark} 收盘价低于 MA${ma.window} 时，仓位乘数降至 ${Math.round(ma.below_exposure * 100)}%${ma.below_exposure === 0 ? '（空仓）' : ''}`
      : '未启用']);
    const cap = cfg?.max_weight;
    rows.push(['单票权重上限', cap?.enabled
      ? `单票最高 ${Math.round(cap.limit * 100)}%，${cap.mode === 'redistribute' ? '超出部分按比例重分配给未超限标的' : '超出部分保留为现金'}`
      : '未启用']);
    const liq = cfg?.min_amount;
    rows.push(['流动性过滤', liq?.enabled
      ? `选股前过滤近 ${liq.window} 日日均成交额低于 ${liq.min_wan} 万元的证券`
      : '未启用']);
  } else {
    const sl = cfg?.stop_loss;
    rows.push(['个股固定止损', sl?.enabled
      ? `收盘价较持仓平均成本下跌达到 ${Math.round(sl.threshold * 100)}% 时，次日开盘清仓`
      : '未启用']);
    const ts = cfg?.trailing_stop;
    rows.push(['个股移动止盈', ts?.enabled
      ? `收盘价较持仓期最高收盘价回撤达到 ${Math.round(ts.drawdown * 100)}% 时次日开盘清仓${ts.activation > 0 ? `（需曾盈利 ≥ ${Math.round(ts.activation * 100)}% 激活）` : ''}`
      : '未启用']);
    if (sl?.enabled || ts?.enabled) {
      rows.push(['卖出冷却期', cfg.cooldown_days > 0 ? `触发卖出后 ${cfg.cooldown_days} 个交易日内不再买入该股` : '无冷却期']);
    }
    const pdd = cfg?.portfolio_drawdown;
    rows.push(['组合最大回撤保护', pdd?.enabled
      ? `账户总资产较峰值回撤达到 ${Math.round(pdd.max_drawdown * 100)}% 时，次日开盘${pdd.reduced_exposure === 0 ? '清仓' : `降仓至 ${Math.round(pdd.reduced_exposure * 100)}%`}，维持 ${pdd.recovery_days} 个交易日后重置峰值恢复`
      : '未启用']);
  }
  return rows.map(([k, v]) => `<div class="risk-kv"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('');
}

const RISK_PENCIL = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">
  <path d="M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zM14 6l4 4M13 21h8"/></svg>`;
const riskFilter = {tab: 'signal', query: ''};

function riskCard(item) {
  const tags = item.tags || [];
  const summary = tags[0] || '未启用规则';
  const rest = tags.slice(1).join(' · ') || item.kind_label;
  return `<section class="experiment" data-risk-card="${item.id}">
    <div class="runHeader">
      <div class="runTop">
        <h2 class="runName" title="${esc(item.name)}">${esc(item.name)}</h2>
        <button type="button" class="subtle renameRun" data-risk-edit="${item.id}" aria-label="编辑 ${esc(item.name)}">${RISK_PENCIL}</button>
      </div>
      <div class="runDates">${item.description ? esc(item.description) : '&nbsp;'}</div>
      <div class="runMeta"><small>${esc(item.kind_label)}</small><small>更新于 ${esc(fmt(item.updated))}</small><span class="pill">${tags.length} 条规则</span></div>
    </div>
    <div class="swipe" data-risk="${item.id}">
      <button type="button" class="removeCase" data-risk-delete="${item.id}" tabindex="-1" aria-hidden="true">删除</button>
      <div class="swipeSurface">
        <a class="caseLink" href="#risk" data-risk-view="${item.id}">
          <div class="caseTitle">
            <h3>${esc(summary)}</h3>
            <small>${esc(rest)}</small>
          </div>
          <span aria-hidden="true">›</span>
        </a>
        <div class="caseTools">
          <button type="button" class="subtle" data-risk-view="${item.id}">详情</button>
          <button type="button" class="subtle caseMore" aria-label="删除 ${esc(item.name)}" data-risk-more="${item.id}">•••</button>
        </div>
      </div>
    </div>
  </section>`;
}

async function riskPage(current) {
  let data = await api('risk');
  if (current !== version) return;
  const dialog = $('riskDialog');

  function matches(item, words) {
    const text = [item.name, item.description, item.kind_label, ...(item.tags || [])].join(' ').toLowerCase();
    return words.every(word => text.includes(word));
  }

  function render() {
    page.innerHTML = `
      <section class="hero">
        <div class="row">
          <div>
            <h1>风控管理</h1>
            <p>分「信号风控」与「账户风控」两类独立管理模板。回测、每日选股与模拟盘选用时会固化参数快照，后续修改或删除模板不影响已有记录。</p>
          </div>
          <button type="button" class="primary" id="newRiskBtn">＋ 新建风控</button>
        </div>
      </section>
      <section class="manage-bar">
        <div class="row risk-header">
          <div class="risk-tabs" role="tablist" aria-label="风控分类">
            <button type="button" role="tab" data-risk-tab="signal">信号风控 <span class="risk-count" id="signalRiskCount">0</span></button>
            <button type="button" role="tab" data-risk-tab="account">账户风控 <span class="risk-count" id="accountRiskCount">0</span></button>
          </div>
          <div class="tools" id="riskFilterTools">
            <input class="search" type="search" id="riskSearch" placeholder="搜索名称、说明或规则" aria-label="筛选风控模板">
          </div>
        </div>
      </section>
      <div id="riskList"></div>
    `;
    $('riskSearch').value = riskFilter.query;
    $('newRiskBtn').onclick = () => openForm(null, riskFilter.tab);
    $('riskSearch').oninput = renderList;
    page.querySelector('[role="tablist"]').onclick = e => {
      const btn = e.target.closest('[data-risk-tab]');
      if (!btn) return;
      riskFilter.tab = btn.dataset.riskTab;
      renderList();
    };
    $('riskList').onclick = e => {
      const t = e.target.closest('button, a');
      if (!t) return;
      if (t.dataset.riskView) {
        e.preventDefault();
        const item = findItem(t.dataset.riskView);
        if (item) openDetail(item);
        return;
      }
      if (t.dataset.riskEdit) {
        const item = findItem(t.dataset.riskEdit);
        if (item) openForm(item, item.kind);
        return;
      }
      const delId = t.dataset.riskDelete || t.dataset.riskMore;
      if (delId) {
        const item = findItem(delId);
        if (item) openDelete(item);
      }
    };
    renderList();
  }

  function findItem(id) {
    const key = Number(id);
    return [...(data.signal || []), ...(data.account || [])].find(item => item.id === key);
  }

  function renderList() {
    riskFilter.query = $('riskSearch').value;
    const words = riskFilter.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const signalList = (data.signal || []).filter(item => matches(item, words));
    const accountList = (data.account || []).filter(item => matches(item, words));
    $('signalRiskCount').textContent = String(signalList.length);
    $('accountRiskCount').textContent = String(accountList.length);
    page.querySelectorAll('[data-risk-tab]').forEach(btn => {
      const on = String(btn.dataset.riskTab === riskFilter.tab);
      btn.setAttribute('aria-selected', on);
      btn.setAttribute('aria-pressed', on);
    });
    const list = riskFilter.tab === 'account' ? accountList : signalList;
    const kindLabel = riskFilter.tab === 'account' ? '账户风控' : '信号风控';
    if (list.length) {
      $('riskList').innerHTML = `<div class="deck">${list.map(riskCard).join('')}</div>`;
      return;
    }
    const filtered = words.length > 0;
    $('riskList').innerHTML = `<section class="empty">
      <p>${filtered ? '没有匹配的风控模板。' : `还没有${kindLabel}模板。`}</p>
      ${filtered ? '' : `<p><button type="button" class="primary" id="emptyNewRiskBtn">＋ 创建第一个${kindLabel}</button></p>`}
    </section>`;
    const emptyBtn = $('emptyNewRiskBtn');
    if (emptyBtn) emptyBtn.onclick = () => openForm(null, riskFilter.tab);
  }

  function openDetail(item) {
    dialog.innerHTML = `
      <div class="row">
        <h2 id="riskDialogTitle">${esc(item.name)}</h2>
        <span class="pill">${esc(item.kind_label)}</span>
      </div>
      ${item.description ? `<p>${esc(item.description)}</p>` : ''}
      <div class="risk-detail-list">${renderRiskDetailRows(item.kind, item.config, data.benchmarks || {})}</div>
      <p><small>创建于 ${esc(fmt(item.created))} · 更新于 ${esc(fmt(item.updated))}</small></p>
      <div class="row list">
        <button type="button" id="riskCloseBtn">关闭</button>
        <div class="tools">
          <button type="button" id="riskDetailEditBtn">编辑模板</button>
        </div>
      </div>
    `;
    $('riskCloseBtn').onclick = () => dialog.close();
    $('riskDetailEditBtn').onclick = () => openForm(item, item.kind);
    dialog.showModal();
  }

  function openDelete(item) {
    dialog.innerHTML = `
      <h2 id="riskDialogTitle">删除风控模板「${esc(item.name)}」？</h2>
      <p>删除后无法恢复。已选用该模板的历史回测、每日选股和模拟盘仍保留当时的参数快照，不受影响。</p>
      <p class="error" id="riskFormError" role="alert" hidden></p>
      <div class="row list">
        <button type="button" id="riskCancelBtn">取消</button>
        <button type="button" class="confirmDelete" id="riskConfirmDelBtn">确认删除</button>
      </div>
    `;
    $('riskCancelBtn').onclick = () => dialog.close();
    $('riskConfirmDelBtn').onclick = async e => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        await riskRequest('risk/' + item.id, 'DELETE', {});
        dialog.close();
        data = await api('risk');
        if (opts) opts.risk_presets = { signal: data.signal, account: data.account };
        if (current === version) render();
      } catch (err) {
        const box = $('riskFormError');
        box.textContent = err.message;
        box.hidden = false;
        btn.disabled = false;
      }
    };
    dialog.showModal();
  }

  function openForm(item, defaultKind) {
    const isEdit = Boolean(item);
    let kind = isEdit ? item.kind : defaultKind;
    let draftName = item?.name || '';
    let draftDesc = item?.description || '';
    const cfg = item?.config || {};

    function renderFormBody() {
      const ma = cfg.benchmark_ma || {};
      const cap = cfg.max_weight || {};
      const liq = cfg.min_amount || {};
      const sl = cfg.stop_loss || {};
      const ts = cfg.trailing_stop || {};
      const pdd = cfg.portfolio_drawdown || {};
      const benchOpts = Object.entries(data.benchmarks || {}).map(([k, v]) =>
        `<option value="${esc(k)}"${(ma.benchmark || data.default_benchmark) === k ? ' selected' : ''}>${esc(v)}</option>`
      ).join('');

      const pctVal = (v, fallback) => v != null ? Number((v * 100).toFixed(2)) : fallback;
      const rulesHtml = kind === 'signal' ? `
        <fieldset class="risk-rule-group" data-rule-group="ma">
          <label class="check"><input type="checkbox" name="ma_enabled"${ma.enabled ? ' checked' : ''}><strong>基准均线择时降仓</strong></label>
          <div class="fields risk-fields">
            <label>基准指数<select name="ma_benchmark">${benchOpts}</select></label>
            <label>均线周期（日）<input type="number" name="ma_window" min="2" max="250" step="1" required value="${ma.window ?? 60}"></label>
            <label>低于均线仓位乘数<input type="number" name="ma_below" min="0" max="0.99" step="0.01" required value="${ma.below_exposure ?? 0.5}"></label>
          </div>
          <small>信号日基准收盘价低于 N 日均线时，将目标仓位乘以该比例（0 = 空仓，0.5 = 半仓）。</small>
        </fieldset>
        <fieldset class="risk-rule-group" data-rule-group="cap">
          <label class="check"><input type="checkbox" name="cap_enabled"${cap.enabled ? ' checked' : ''}><strong>单票最大权重上限</strong></label>
          <div class="fields risk-fields">
            <label>单票权重上限（%）<input type="number" name="cap_limit" min="0.01" max="100" step="0.01" required value="${pctVal(cap.limit, 15)}"></label>
            <label>超出部分处理<select name="cap_mode">
              <option value="cash"${(cap.mode || 'cash') === 'cash' ? ' selected' : ''}>超出留现金</option>
              <option value="redistribute"${cap.mode === 'redistribute' ? ' selected' : ''}>按比例重分配</option>
            </select></label>
          </div>
        </fieldset>
        <fieldset class="risk-rule-group" data-rule-group="liq">
          <label class="check"><input type="checkbox" name="liq_enabled"${liq.enabled ? ' checked' : ''}><strong>流动性过滤（日均成交额下限）</strong></label>
          <div class="fields risk-fields">
            <label>统计窗口（交易日）<input type="number" name="liq_window" min="1" max="120" step="1" required value="${liq.window ?? 20}"></label>
            <label>最低日均成交额（万元）<input type="number" name="liq_min_wan" min="0.01" max="1000000000" step="0.01" required value="${liq.min_wan ?? 5000}"></label>
          </div>
          <small>在选股排序前剔除流动性不足的股票。</small>
        </fieldset>
      ` : `
        <fieldset class="risk-rule-group" data-rule-group="sl">
          <label class="check"><input type="checkbox" name="sl_enabled"${sl.enabled ? ' checked' : ''}><strong>个股固定止损</strong></label>
          <div class="fields risk-fields">
            <label>跌破成本止损幅度（%）<input type="number" name="sl_threshold" min="1" max="99" step="0.01" required value="${pctVal(sl.threshold, 10)}"></label>
          </div>
          <small>持仓收盘价较平均买入成本下跌超过阈值时，次日开盘清仓（非调仓日也会触发）。</small>
        </fieldset>
        <fieldset class="risk-rule-group" data-rule-group="ts">
          <label class="check"><input type="checkbox" name="ts_enabled"${ts.enabled ? ' checked' : ''}><strong>个股移动止盈</strong></label>
          <div class="fields risk-fields">
            <label>最高点回撤阈值（%）<input type="number" name="ts_drawdown" min="1" max="99" step="0.01" required value="${pctVal(ts.drawdown, 12)}"></label>
            <label>激活盈利门槛（%，0=立即）<input type="number" name="ts_activation" min="0" max="500" step="0.01" required value="${pctVal(ts.activation, 0)}"></label>
          </div>
        </fieldset>
        <fieldset class="risk-rule-group" data-rule-group="cooldown">
          <div class="fields risk-fields">
            <label>个股止损/止盈后冷却期（交易日）<input type="number" name="cooldown_days" min="0" max="120" step="1" required value="${cfg.cooldown_days ?? 5}"></label>
          </div>
          <small>冷却期内即使再次入选也不会买回，防止反复打脸。</small>
        </fieldset>
        <fieldset class="risk-rule-group" data-rule-group="pdd">
          <label class="check"><input type="checkbox" name="pdd_enabled"${pdd.enabled ? ' checked' : ''}><strong>组合最大回撤保护</strong></label>
          <div class="fields risk-fields">
            <label>最大回撤阈值（%）<input type="number" name="pdd_max_dd" min="1" max="99" step="0.01" required value="${pctVal(pdd.max_drawdown, 15)}"></label>
            <label>触发后目标仓位（0=清仓）<input type="number" name="pdd_reduced" min="0" max="0.99" step="0.01" required value="${pdd.reduced_exposure ?? 0}"></label>
            <label>恢复观察期（交易日）<input type="number" name="pdd_recovery" min="1" max="250" step="1" required value="${pdd.recovery_days ?? 20}"></label>
          </div>
          <small>账户净值相对历史高点回撤超阈值时次日开盘降仓或清仓，观察期满后重置峰值并恢复正常仓位。</small>
        </fieldset>
      `;

      dialog.innerHTML = `
        <form id="riskForm">
          <h2 id="riskDialogTitle">${isEdit ? '编辑风控模板' : '新建风控模板'}</h2>
          <div class="fields risk-fields">
            <label>模板名称<input name="name" maxlength="64" required value="${esc(draftName)}" placeholder="例如，沪深300均线防回撤"></label>
            <label>风控类型<select name="kind"${isEdit ? ' disabled' : ''}>
              <option value="signal"${kind === 'signal' ? ' selected' : ''}>信号风控</option>
              <option value="account"${kind === 'account' ? ' selected' : ''}>账户风控</option>
            </select></label>
          </div>
          <label>说明（可选）<input name="description" maxlength="300" value="${esc(draftDesc)}" placeholder="简要记录适用场景或参数意图"></label>
          <div id="riskRulesBox">${rulesHtml}</div>
          <p class="error" id="riskFormError" role="alert" hidden></p>
          <div class="row list">
            <button type="button" id="riskCancelBtn">取消</button>
            <button type="submit" class="primary" id="riskSaveBtn">${isEdit ? '保存修改' : '创建模板'}</button>
          </div>
        </form>
      `;

      $('riskCancelBtn').onclick = () => dialog.close();
      const form = $('riskForm');
      const syncRuleStates = () => {
        const setGroup = (groupKey, active) => {
          const fs = form.querySelector(`[data-rule-group="${groupKey}"]`);
          if (!fs) return;
          fs.classList.toggle('inactive', !active);
          fs.querySelectorAll('.risk-fields input, .risk-fields select').forEach(el => {
            el.disabled = !active;
          });
        };
        if (kind === 'signal') {
          setGroup('ma', form.elements.ma_enabled.checked);
          setGroup('cap', form.elements.cap_enabled.checked);
          setGroup('liq', form.elements.liq_enabled.checked);
        } else {
          const slOn = form.elements.sl_enabled.checked;
          const tsOn = form.elements.ts_enabled.checked;
          setGroup('sl', slOn);
          setGroup('ts', tsOn);
          setGroup('cooldown', slOn || tsOn);
          setGroup('pdd', form.elements.pdd_enabled.checked);
        }
      };
      form.querySelectorAll('input[type="checkbox"]').forEach(cb => {
        cb.onchange = syncRuleStates;
      });
      syncRuleStates();
      if (!isEdit) {
        form.elements.kind.onchange = e => {
          draftName = form.elements.name.value;
          draftDesc = form.elements.description.value;
          kind = e.target.value;
          renderFormBody();
        };
      }
      form.onsubmit = async e => {
        e.preventDefault();
        const errBox = $('riskFormError');
        const saveBtn = $('riskSaveBtn');
        errBox.hidden = true;
        saveBtn.disabled = true;
        try {
          const fd = new FormData(form);
          const name = String(fd.get('name') || '').trim();
          const description = String(fd.get('description') || '').trim();
          let config = {};
          if (kind === 'signal') {
            if (form.elements.ma_enabled.checked) {
              config.benchmark_ma = {
                enabled: true,
                benchmark: form.elements.ma_benchmark.value,
                window: Number(form.elements.ma_window.value),
                below_exposure: Number(form.elements.ma_below.value),
              };
            }
            if (form.elements.cap_enabled.checked) {
              config.max_weight = {
                enabled: true,
                limit: Number(form.elements.cap_limit.value) / 100,
                mode: form.elements.cap_mode.value,
              };
            }
            if (form.elements.liq_enabled.checked) {
              config.min_amount = {
                enabled: true,
                window: Number(form.elements.liq_window.value),
                min_wan: Number(form.elements.liq_min_wan.value),
              };
            }
          } else {
            if (form.elements.sl_enabled.checked) {
              config.stop_loss = { enabled: true, threshold: Number(form.elements.sl_threshold.value) / 100 };
            }
            if (form.elements.ts_enabled.checked) {
              config.trailing_stop = {
                enabled: true,
                drawdown: Number(form.elements.ts_drawdown.value) / 100,
                activation: Number(form.elements.ts_activation.value) / 100,
              };
            }
            if (config.stop_loss || config.trailing_stop) {
              config.cooldown_days = Number(form.elements.cooldown_days.value);
            }
            if (form.elements.pdd_enabled.checked) {
              config.portfolio_drawdown = {
                enabled: true,
                max_drawdown: Number(form.elements.pdd_max_dd.value) / 100,
                reduced_exposure: Number(form.elements.pdd_reduced.value),
                recovery_days: Number(form.elements.pdd_recovery.value),
              };
            }
          }
          if (isEdit) {
            await riskRequest('risk/' + item.id, 'PUT', { name, description, config });
          } else {
            await riskRequest('risk', 'POST', { name, kind, description, config });
          }
          dialog.close();
          riskFilter.tab = kind;
          data = await api('risk');
          if (opts) opts.risk_presets = { signal: data.signal, account: data.account };
          if (current === version) render();
        } catch (err) {
          errBox.textContent = err.message;
          errBox.hidden = false;
          saveBtn.disabled = false;
        }
      };
    }

    renderFormBody();
    dialog.showModal();
  }

  render();
}
