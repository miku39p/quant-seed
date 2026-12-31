// Persistent research candidate management: review, trace screening runs, deduplicate and manually admit.
const picked = new Set();
let pickedItems = [];
let currentFilter = {status: 'all', query: ''};

const LIFECYCLE_LABELS = {
  pending: '待筛选',
  running: '筛选中',
  passed: '已通过',
  rejected: '未通过',
  failed: '计算失败',
  admitted: '已入库',
};
const SOURCE_LABELS = {ai: 'AI 生成', demo: '本地演示', rule: '本地规则'};
const STATUS_FILTERS = {
  all: '全部状态',
  pending: '待筛选',
  running: '筛选中',
  passed: '已通过',
  rejected: '未通过',
  failed: '计算失败',
  admitted: '已入库',
};

const periodLabel = (p, i) => `第 ${i + 1} 段 · ${esc(p.actual_start)} 至 ${esc(p.actual_end)}`;

export function selectedCandidates() {
  return pickedItems.map(c => ({key: c.factor_key || c.key, idea: c.idea}));
}

function lifecyclePill(state) {
  const cls = state === 'passed' || state === 'admitted' ? 'success' : state === 'failed' ? 'failed' : state === 'running' ? 'running' : '';
  return `<span class="pill ${cls}">${esc(LIFECYCLE_LABELS[state] || state)}</span>`;
}

function renderRunTrace(r) {
  const windows = r.windows || [];
  const statusText = {passed: '通过', rejected: '淘汰', failed: '计算失败', interrupted: '已中断'}[r.status] || r.stage || r.status;
  const paramsText = Object.entries(r.params || {}).map(([k, v]) => esc((r.labels || {})[k] || k) + ' ' + esc(v)).join(' · ');
  const dup = r.duplicate;
  return `<article class="list candidateRun">
    <div class="row">
      <a href="#factor/screen/${esc(r.job)}"><b>${esc(r.label)}</b></a>
      <span class="pill ${r.status === 'passed' ? 'success' : r.status === 'failed' ? 'failed' : ''}">${esc(statusText)}</span>
    </div>
    <p><small>${fmt(r.created * 1000)} · ${esc(opts.universes[r.universe] || r.universe || '')} · ${esc(r.snapshot || '')} · ${r.holdout ? '含样本外验证' : '仅样本内'}${r.source_name ? ' · ' + esc(r.source_name) : ''}</small></p>
    ${paramsText ? `<p>${paramsText}</p>` : ''}
    ${dup ? `<p class="dupHint">${dup.kind === 'exact' ? '重复实验' : '重叠区间复测'}（此前 ${dup.count} 次）：<a href="#factor/screen/${esc(dup.job)}">${esc(dup.label)}</a></p>` : ''}
    ${r.reason ? `<p>${esc(r.reason)}</p>` : ''}
    ${r.tests?.length ? table(['单因子检验', '有效日', '样本覆盖率', 'Rank IC', 'Rank IC 胜率'], r.tests.map((t, i) =>
      [periodLabel(windows[i] || {}, i), t.days, shareText(t.coverage), factorFmt(t.rank_ic), shareText(t.win_rate)])) : ''}
    ${(r.correlations ?? []).map(c => `<p>与${esc(c.peer)}的各段排名相关性　${c.values.map(v => factorFmt(v)).join(' · ')}</p>`).join('')}
    ${r.benchmark_error ? `<p class="error">${esc(r.benchmark_error)}</p>` : ''}
    ${r.returns ? table(['样本内回测', '净收益', '基准收益', '最大回撤'], r.returns.map((m, i) =>
      [periodLabel(windows[i] || {}, i), colored(m.net_return), colored(m.benchmark_return), pct(m.max_drawdown)])) : ''}
    ${r.stress_loss != null ? `<p>压力测试最大降幅 ${money(r.stress_loss * 100)} 个百分点</p>` : ''}
    ${r.neighbors ? `<p>相邻组合平均净收益　${r.neighbors.map(v => pct(v)).join(' · ')}</p>` : ''}
    ${r.validation ? `<p><b>样本外验证</b>　净收益 ${colored(r.validation.net_return)} · 基准 ${colored(r.validation.benchmark_return)} · 回撤 ${pct(r.validation.max_drawdown)}</p>
      ${r.unknown_source ? '<p class="hint">原方案已清理，无法核对验证日期。</p>' : ''}
      ${r.prior ? `<p class="hint">已有 ${r.prior} 次实验涉及验证段，样本可能不独立。</p>` : ''}` : ''}
    ${r.removed ? '<p><small>稳健性报告已清理，保留筛选时的指标。</small></p>' : r.run ? `<p><a href="#batch/${esc(r.run)}">查看稳健性报告 →</a></p>` : ''}
  </article>`;
}

function candidateCard(c, focusId) {
  const checked = picked.has(c.key);
  const full = picked.size >= CORR_MAX_SIGNALS && !checked;
  const open = Number(focusId) === c.id;
  const admitted = c.lifecycle === 'admitted';
  return `<article class="card candidateCard" data-candidate-card="${c.id}">
    <div class="row">
      <label class="check candidateTitle">
        <input type="checkbox" data-candidate-pick="${esc(c.key)}" ${checked ? 'checked' : ''} ${full ? 'disabled' : ''}>
        <b>${esc(c.title)}</b>
      </label>
      <div class="tools">${lifecyclePill(c.lifecycle)}<span class="pill">${esc(SOURCE_LABELS[c.source] || c.source)}</span></div>
    </div>
    <p><small>${esc(c.model || SOURCE_LABELS[c.source] || '')} · 原始值${c.direction === 'high' ? '越高' : '越低'}，评分越高 · 预热 ${c.warmup} 日</small></p>
    <p><b>研究方向</b>　${esc(c.goal)}</p>
    <p>${esc(c.reason)}</p>
    <p><b>可能失效的情况</b>　${esc(c.failure)}</p>
    ${c.note ? `<p class="aiNote">${esc(c.note)}</p>` : ''}
    <details><summary>评分公式</summary><p><code>${esc(c.formula)}</code></p></details>
    <p class="candidateMeta">
      已筛选 ${c.screen_count} 次${c.repeat_count ? ` · 重复实验 ${c.repeat_count} 次` : ''}${admitted ? ` · 已入库 <code>${esc(c.factor_key)}</code>` : ''}
      ${c.latest_screen ? ` · 最近：<a href="#factor/screen/${esc(c.latest_screen.job)}">${esc(c.latest_screen.label)}</a>` : ''}
    </p>
    <details class="candidateTrace" data-trace="${c.id}" ${open ? 'open' : ''}>
      <summary>追溯各步结果（${c.screen_count} 次）</summary>
      <div class="traceBody" data-trace-body="${c.id}"><p><small>展开后加载筛选记录…</small></p></div>
    </details>
    <div class="tools list">
      ${admitted
        ? `<button type="button" class="primary" data-track="${c.id}">模拟跟踪</button><a class="btn subtle" href="#factor/lab/${c.factor_id}">查看因子实验 →</a>`
        : `<button type="button" class="primary" data-admit="${c.id}" ${c.active_job ? 'disabled' : ''}>确认入库</button>`}
      <button type="button" class="subtle" data-screen-one="${esc(c.key)}">带入筛选</button>
      <button type="button" class="subtle" data-edit-candidate="${c.id}">改名 / 备注</button>
      <button type="button" class="danger subtle" data-delete-candidate="${c.id}" ${c.active_job ? 'disabled' : ''}>删除</button>
    </div>
  </article>`;
}

const _candidateHaystack = new WeakMap();

function candidateSearchText(c) {
  const sig = `${c.title || ''}\0${c.note || ''}\0${c.lifecycle || ''}\0${c.factor_key || ''}`;
  const cached = _candidateHaystack.get(c);
  if (cached && cached.sig === sig) return cached.text;
  const text = [c.title, c.key, c.formula, c.expression, c.description, c.goal, c.reason, c.failure, c.note, c.model, c.source, c.factor_key || ''].join(' ').toLowerCase();
  _candidateHaystack.set(c, {sig, text});
  return text;
}

function matchesFilter(c, filter) {
  if (filter.status !== 'all' && c.lifecycle !== filter.status) return false;
  const words = filter.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = candidateSearchText(c);
  return words.every(w => hay.includes(w));
}

export async function renderCandidates(current, container, focusId = null, initialItems = null, initialLimit = null) {
  let stopped = false;
  const prevDispose = dispose;
  dispose = () => { stopped = true; prevDispose?.(); };
  const active = () => !stopped && current === version && container.isConnected && factorFilter.tab === 'candidates';
  let items;
  try {
    items = initialItems ?? await api('factor/candidates');
  } catch (err) {
    if (active()) container.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
    return;
  }
  if (!active()) return;
  if ($('candidateCount')) $('candidateCount').textContent = String(items.length);

  if (focusId !== null && focusId !== undefined && focusId !== '') {
    let focused = items.find(c => c.id === Number(focusId));
    if (!focused && Number.isInteger(Number(focusId))) {
      try {
        focused = await api('factor/candidates/' + Number(focusId));
        if (!active()) return;
        items.unshift(focused);
      } catch (error) {
        if (!active()) return;
        notice(error.message);
      }
    }
    if (focused && !matchesFilter(focused, currentFilter)) {
      currentFilter = {status: 'all', query: ''};
    }
  }

  const byKey = new Map(items.map(c => [c.key, c]));
  for (const key of [...picked]) if (!byKey.has(key)) picked.delete(key);
  const syncPicked = () => {
    pickedItems = [...picked].map(k => byKey.get(k)).filter(Boolean);
  };
  syncPicked();

  container.innerHTML = `<section class="candidateControls">
    <div class="row">
      <div class="tools">
        <select id="candidateStatus" aria-label="按候选状态筛选">${choices(STATUS_FILTERS, currentFilter.status)}</select>
        <input class="search" type="search" id="candidateSearch" placeholder="搜索名称、公式、研究方向、模型或备注" value="${esc(currentFilter.query)}" aria-label="搜索候选因子">
      </div>
      <div class="tools candidateBar" id="candidateBar" hidden>
        <span id="candidatePicked"></span>
        <button type="button" class="subtle" id="candidateClear">清空</button>
        <button type="button" class="primary" id="candidateScreen">带入自动筛选</button>
      </div>
    </div>
  </section>
  <div id="candidateList"></div>`;

  const statusSel = $('candidateStatus'), searchInput = $('candidateSearch'), listEl = $('candidateList');
  const bar = $('candidateBar'), pickedText = $('candidatePicked'), screenBtn = $('candidateScreen');

  function updateBar() {
    syncPicked();
    const n = picked.size;
    bar.hidden = !n;
    pickedText.textContent = `已选 ${n} / ${CORR_MAX_SIGNALS} 个`;
    screenBtn.textContent = n ? `带入自动筛选（${n}）` : '带入自动筛选';
    const full = n >= CORR_MAX_SIGNALS;
    listEl.querySelectorAll('[data-candidate-pick]').forEach(box => {
      box.disabled = full && !box.checked;
    });
  }

  async function loadTrace(id) {
    const body = listEl.querySelector(`[data-trace-body="${id}"]`);
    if (!body || body.dataset.loaded === '1' || body.dataset.loading === '1') return;
    body.dataset.loading = '1';
    const done = typeof beginDelayedLoad === 'function'
      ? beginDelayedLoad(body, () => body.isConnected && body.dataset.loading === '1', () => {
        body.innerHTML = '<p><small>正在加载筛选记录…</small></p>';
      })
      : () => {};
    try {
      const detail = await api('factor/candidates/' + id);
      if (!body.isConnected) return;
      body.dataset.loaded = '1';
      body.innerHTML = detail.runs.length
        ? detail.runs.map(renderRunTrace).join('')
        : '<p><small>尚未提交自动筛选。可点击「带入筛选」进行验证。</small></p>';
    } catch (err) {
      if (body.isConnected) body.innerHTML = `<p class="error" role="alert">${esc(err.message)}</p>`;
    } finally {
      done();
      if (body.isConnected) delete body.dataset.loading;
    }
  }

  const pageSize = typeof DECK_PAGE_SIZE === 'number' ? DECK_PAGE_SIZE : 50;
  const renderPager = (shown, total) => typeof deckPager === 'function' ? deckPager(shown, total, '个') : '';
  let limit = typeof initialLimit === 'number' && initialLimit > pageSize ? initialLimit : pageSize;
  let pendingFocus = focusId;
  let currentFiltered = [], shownCount = 0;

  function bindTraceDetails(nodes, expanded) {
    nodes.forEach(el => {
      if (el.dataset.traceBound === '1') return;
      el.dataset.traceBound = '1';
      if (expanded?.has(el.dataset.trace)) el.open = true;
      el.addEventListener('toggle', () => {
        if (el.open) loadTrace(Number(el.dataset.trace));
      });
      if (el.open) {
        loadTrace(Number(el.dataset.trace));
        if (pendingFocus != null && Number(pendingFocus) === Number(el.dataset.trace)) {
          pendingFocus = null;
          el.closest('[data-candidate-card]')?.scrollIntoView({block: 'start'});
        }
      }
    });
  }

  function bindPager() {
    const more = listEl.querySelector?.('[data-deck-more]');
    const all = listEl.querySelector?.('[data-deck-all]');
    if (more) more.onclick = () => {
      limit += pageSize;
      appendMore();
    };
    if (all) all.onclick = () => {
      limit = currentFiltered.length;
      appendMore();
    };
  }

  function appendMore() {
    const deck = listEl.querySelector?.('.deck');
    const next = Math.min(limit, currentFiltered.length);
    if (!deck || next <= shownCount) return draw();
    deck.insertAdjacentHTML('beforeend', currentFiltered.slice(shownCount, next).map(c => candidateCard(c, pendingFocus)).join(''));
    shownCount = next;
    if (typeof updateDeckPager === 'function') updateDeckPager(listEl, shownCount, currentFiltered.length, '个');
    else {
      const pager = listEl.querySelector?.('.deckPager');
      if (pager) pager.outerHTML = renderPager(shownCount, currentFiltered.length);
      bindPager();
    }
    updateBar();
    bindTraceDetails(listEl.querySelectorAll('details[data-trace]'));
  }

  function draw(resetLimit = false) {
    if (resetLimit) {
      limit = pageSize;
      pendingFocus = null;
    }
    currentFilter.status = statusSel.value;
    currentFilter.query = searchInput.value;
    const expanded = new Set(Array.from(listEl.querySelectorAll('details[data-trace][open]'), el => el.dataset.trace));
    const filtered = items.filter(c => matchesFilter(c, currentFilter));
    if (pendingFocus != null) {
      const focusIdx = filtered.findIndex(c => c.id === Number(pendingFocus));
      if (focusIdx >= limit) limit = focusIdx + 1;
    }
    currentFiltered = filtered;
    const slice = filtered.slice(0, limit);
    shownCount = slice.length;
    listEl.innerHTML = filtered.length
      ? `<div class="deck">${slice.map(c => candidateCard(c, pendingFocus)).join('')}</div>${renderPager(shownCount, filtered.length)}`
      : managementEmpty(
        items.length ? '没有匹配的候选因子。' : '还没有候选因子。到「AI 选因子」生成新公式并加入候选管理。',
        items.length ? '' : `<a class="btn primary" href="#factor/ai">前往 AI 选因子</a>`,
      );
    updateBar();
    bindTraceDetails(listEl.querySelectorAll('details[data-trace]'), expanded);
    bindPager();
  }

  statusSel.onchange = () => draw(true);
  searchInput.oninput = () => draw(true);
  $('candidateClear').onclick = () => {
    picked.clear();
    listEl.querySelectorAll('[data-candidate-pick]').forEach(b => { b.checked = false; });
    updateBar();
  };
  screenBtn.onclick = () => {
    syncPicked();
    if (pickedItems.length) location.hash = 'factor/screen/new/candidates';
  };
  listEl.onchange = e => {
    const key = e.target.dataset.candidatePick;
    if (!key) return;
    if (e.target.checked && picked.size >= CORR_MAX_SIGNALS) {
      e.target.checked = false;
      notice(`每次最多带入 ${CORR_MAX_SIGNALS} 个候选`);
      return;
    }
    notice();
    if (e.target.checked) picked.add(key); else picked.delete(key);
    updateBar();
  };
  listEl.onclick = e => {
    const trackBtn = e.target.closest('[data-track]');
    if (trackBtn) return openTrackingDialog(Number(trackBtn.dataset.track));
    const admitBtn = e.target.closest('[data-admit]');
    if (admitBtn) {
      const cand = items.find(c => c.id === Number(admitBtn.dataset.admit));
      if (cand) openAdmitDialog(cand, () => renderCandidates(current, container, cand.id, null, limit));
      return;
    }
    const oneBtn = e.target.closest('[data-screen-one]');
    if (oneBtn) {
      picked.clear();
      picked.add(oneBtn.dataset.screenOne);
      syncPicked();
      location.hash = 'factor/screen/new/candidates';
      return;
    }
    const editBtn = e.target.closest('[data-edit-candidate]');
    if (editBtn) {
      const cand = items.find(c => c.id === Number(editBtn.dataset.editCandidate));
      if (cand) openEditDialog(cand, () => renderCandidates(current, container, cand.id, null, limit));
      return;
    }
    const delBtn = e.target.closest('[data-delete-candidate]');
    if (delBtn && !delBtn.disabled) {
      const cand = items.find(c => c.id === Number(delBtn.dataset.deleteCandidate));
      if (cand) openDeleteDialog(cand, () => renderCandidates(current, container, null, null, limit));
    }
  };
  draw();
}

function openEditDialog(cand, onDone) {
  const dialog = document.createElement('dialog');
  dialog.className = 'candidateDialog';
  dialog.setAttribute('aria-labelledby', 'candEditTitle');
  dialog.innerHTML = `<form>
    <h2 id="candEditTitle">编辑候选信息</h2>
    <label>因子名称<input id="candEditName" maxlength="64" required value="${esc(cand.title)}"></label>
    <label>备注<textarea id="candEditNote" maxlength="1000" rows="4" placeholder="记录人工复核结论或后续调整建议">${esc(cand.note || '')}</textarea></label>
    <p id="candEditError" class="error" role="alert"></p>
    <div class="row list"><button type="button" id="candEditCancel">取消</button>
      <button type="submit" class="primary" id="candEditSave">保存</button></div>
  </form>`;
  document.body.append(dialog);
  const q = sel => dialog.querySelector(sel);
  dialog.onclose = () => dialog.remove();
  q('#candEditCancel').onclick = () => dialog.close();
  q('form').onsubmit = async e => {
    e.preventDefault();
    const saveBtn = q('#candEditSave');
    saveBtn.disabled = true;
    q('#candEditError').textContent = '';
    try {
      const updated = await requestJSON('factor/candidates/' + cand.id, 'PATCH', {
        title: q('#candEditName').value.trim(),
        note: q('#candEditNote').value.trim(),
      });
      dialog.close();
      onDone?.(updated);
    } catch (err) {
      q('#candEditError').textContent = err.message;
      saveBtn.disabled = false;
    }
  };
  dialog.showModal();
}

function openDeleteDialog(cand, onDone) {
  const dialog = document.createElement('dialog');
  dialog.className = 'candidateDialog';
  dialog.setAttribute('aria-labelledby', 'candDelTitle');
  dialog.innerHTML = `<h2 id="candDelTitle">删除候选因子？</h2>
    <p><b>${esc(cand.title)}</b></p>
    <p>${cand.lifecycle === 'admitted' ? '仅删除候选记录，不会删除已入库的正式自定义因子。' : '将删除这条候选及其备注，已运行的筛选任务记录保留在队列数据库中。'}</p>
    <p id="candDelError" class="error" role="alert"></p>
    <div class="row list"><button type="button" id="candDelCancel" autofocus>取消</button>
      <button type="button" class="confirmDelete" id="candDelConfirm">确认删除</button></div>`;
  document.body.append(dialog);
  const q = sel => dialog.querySelector(sel);
  dialog.onclose = () => dialog.remove();
  q('#candDelCancel').onclick = () => dialog.close();
  q('#candDelConfirm').onclick = async () => {
    const btn = q('#candDelConfirm');
    btn.disabled = true;
    q('#candDelError').textContent = '';
    try {
      await requestJSON('factor/candidates/' + cand.id, 'DELETE');
      picked.delete(cand.key);
      dialog.close();
      onDone?.();
    } catch (err) {
      q('#candDelError').textContent = err.message;
      btn.disabled = false;
    }
  };
  dialog.showModal();
}

export async function openAdmitDialog(candOrState, onAdmitted, preferredJob = null) {
  const dialog = document.createElement('dialog');
  dialog.id = 'admitDialog';
  dialog.setAttribute('aria-labelledby', 'admitTitle');
  dialog.innerHTML = '<h2 id="admitTitle">确认入库到因子实验</h2><p>正在读取候选详情…</p>';
  document.body.append(dialog);
  const q = sel => dialog.querySelector(sel);
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  let cand;
  try {
    cand = await api('factor/candidates/' + candOrState.id);
    if (cand.active_job) throw Error('该候选正在排队或筛选中，请等待任务结束后再入库');
    if (cand.factor_exists) throw Error('该候选已入库，请刷新页面');
  } catch (err) {
    dialog.innerHTML = `<h2 id="admitTitle">确认入库到因子实验</h2>
      <p class="error" role="alert">${esc(err.message)}</p>
      <div class="row list"><button type="button" id="admitCancel">关闭</button></div>`;
    q('#admitCancel').onclick = () => dialog.close();
    return;
  }
  if (!dialog.open) return;
  const variants = cand.passed_variants;
  const passed = variants.length > 0;
  const selected = variants.find(v => v.job === preferredJob) || variants[0];
  dialog.innerHTML = `<form>
    <h2 id="admitTitle">确认入库到因子实验</h2>
    ${passed ? `<label>采用已通过的筛选记录<select id="admitJob">
      ${variants.map(v => option(v.job, v.label + ' · ' + v.expression, selected.job)).join('')}
    </select></label><p>该次筛选的参数将成为入库后的默认值。</p>`
      : '<p class="hint">该候选尚未通过自动筛选。如需强行入库供人工研究，请先勾选下方确认项。</p>'}
    <p>入库评分公式 <code id="admitExpression"></code></p>
    <p id="admitParams"></p>
    <label>因子名称<input id="admitName" maxlength="64" required value="${esc(cand.title)}"></label>
    <label>因子说明<textarea id="admitDesc" maxlength="300" rows="3">${esc(cand.description || '')}</textarea></label>
    <label>入库备注<textarea id="admitNote" maxlength="1000" rows="3" placeholder="记录确认入库的原因与适用范围">${esc(cand.note || '')}</textarea></label>
    ${passed ? '' : '<label class="check list"><input type="checkbox" id="admitForce">该候选尚未通过自动筛选，我确认仍人工入库</label>'}
    <p id="admitError" class="error" role="alert"></p>
    <div class="row list"><button type="button" id="admitCancel">取消</button>
      <button type="submit" class="primary" id="admitSubmit" ${passed ? '' : 'disabled'}>确认入库</button></div>
  </form>`;
  q('#admitCancel').onclick = () => dialog.close();
  const source = q('#admitJob');
  function showParams() {
    const variant = variants.find(v => v.job === source?.value);
    q('#admitExpression').textContent = variant?.expression ?? cand.expression;
    q('#admitParams').textContent = Object.entries(cand.spec.parameters)
      .map(([k, field]) => `${field.title || k} = ${variant?.params[k] ?? field.default}`).join(' · ');
  }
  if (source) source.onchange = showParams;
  showParams();
  const forceBox = q('#admitForce'), submitBtn = q('#admitSubmit');
  if (forceBox) forceBox.onchange = () => { submitBtn.disabled = !forceBox.checked; };
  q('form').onsubmit = async e => {
    e.preventDefault();
    if (!passed && !forceBox?.checked) return;
    submitBtn.disabled = true;
    if (source) source.disabled = true;
    q('#admitError').textContent = '';
    let updated;
    try {
      updated = await requestJSON('factor/candidates/' + cand.id + '/admit', 'POST', {
        title: q('#admitName').value.trim(),
        description: q('#admitDesc').value.trim(),
        note: q('#admitNote').value.trim(),
        ...(source ? {screen_job: source.value} : {}),
        force: !passed && Boolean(forceBox?.checked),
      });
    } catch (err) {
      q('#admitError').textContent = err.message;
      if (source) source.disabled = false;
      submitBtn.disabled = !passed && !forceBox?.checked;
      return;
    }
    // Admission is committed; refresh failures must not keep the dialog open or block onAdmitted.
    dialog.close();
    let refreshed = true;
    try {
      opts = await api('options');
      if (labState.catalog) {
        labState.catalog = await api('factor/lab');
        if ($('labCount')) $('labCount').textContent = labState.catalog.factors.length;
      }
    } catch {
      refreshed = false;
    }
    notice(`已确认入库为正式自定义因子：${updated.title}（${updated.factor_key}）` +
      (refreshed ? '' : '。因子目录刷新失败，请刷新页面后查看。'));
    onAdmitted?.(updated);
  };
}

// Only the server's admitted variant and archived screening template may be used.
export async function openTrackingDialog(id) {
  const dialog = document.createElement('dialog');
  dialog.className = 'candidateDialog trackingDialog';
  dialog.setAttribute('aria-label', '启动模拟跟踪');
  dialog.innerHTML = '<p>正在核对入库版本与筛选记录…</p>';
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  const q = sel => dialog.querySelector(sel);
  try {
    const [cand, options] = await Promise.all([api('factor/candidates/' + id), api('options')]);
    if (!dialog.open) return;
    const runs = cand.runs.filter(r => r.status === 'passed' && r.job_status === 'success' &&
      r.expression === cand.expression && r.template && r.windows.length);
    if (!cand.factor_exists || !runs.length) throw Error('请先用当前入库公式通过一次自动筛选。');
    const {last, snapshot, universes, benchmarks} = options;
    if (!last) throw Error('请先更新行情。');
    dialog.innerHTML = `<form>
      <h2>启动模拟跟踪</h2>
      <p><b>${esc(cand.title)}</b> · ${esc(cand.factor_key)}<br><code>${esc(cand.expression)}</code></p>
      <label>通过筛选的方案<select name="job">${runs.map((r,i) =>
        `<option value="${i}">${esc(r.label)} · ${fmt(r.created*1000)} · ${r.holdout?'样本外通过':'仅样本内'}</option>`).join('')}</select></label>
      <div id="trackingPreview"></div>
      <div class="fields">
        <label>模拟账户名称<input required name="account" maxlength="64" value="${esc((cand.title+' · 跟踪').slice(0,64))}"></label>
        <label>首个信号日<input required type="date" name="start" max="${esc(last)}" value="${esc(last)}"></label>
      </div>
      <small>默认从最新交易日收盘开始。此前日期属于历史回放，最早可选筛选结束日。</small>
      <h3>预警设置</h3>
      <div class="fields">
        <label>观察期（交易日）<input required name="window" type="number" min="1" max="252" value="20"></label>
        <label>跑输基准（百分点）<input required name="excess" type="number" min="0.01" max="100" step="0.01" value="5"></label>
        <label>最大回撤（%）<input required name="drawdown" type="number" min="0.01" max="100" step="0.01" value="10"></label>
        <label>成交偏差（元）<input required name="execution" type="number" min="0.01" step="0.01" value="1000"></label>
        <label>费用偏差（元）<input required name="fees" type="number" min="0.01" step="0.01" value="10"></label>
      </div>
      <p>满观察期后，任一指标达到阈值即提示人工复核。预警不会改变策略或风控。</p>
      <label class="check"><input type="checkbox" name="auto">随行情自动推进模拟盘</label>
      <label class="check"><input type="checkbox" required name="confirm">确认锁定以上方案，创建每日选股记录和模拟账户</label>
      <p class="error" role="alert"></p>
      <div class="row list"><button type="button">取消</button><button class="primary" type="submit">确认并启动</button></div>
    </form>`;
    const form = q('form'), fields = form.elements;
    const current = () => runs[Number(fields.job.value)];
    const preview = () => {
      const r = current(), t = r.template, p = t.case.portfolio;
      fields.start.min = r.windows.at(-1).actual_end;
      fields.confirm.checked = false;
      q('#trackingPreview').innerHTML = `<p>${esc(universes[p.universe] || p.universe)} · ${t.count} 只 · 仓位 ${num(p.exposure*100)}% · 每 ${p.interval} 日调仓<br>
        初始资金 ¥${money(t.cash)} · 基准 ${esc(benchmarks[t.benchmark] || t.benchmark)} · 筛选截至 ${esc(fields.start.min)}</p>
        <p>信号风控 · ${esc(riskSummaryText(t.case.signal_risk))}<br>账户风控 · ${esc(riskSummaryText(t.case.account_risk))}</p>
        <details><summary>查看锁定的交易成本与成交限制</summary>
        <p>${Object.entries(t.trading).map(([k,v])=>esc(costNames[k]||k)+' '+esc(v)).join(' · ')}</p></details>`;
    };
    fields.job.onchange = preview;
    preview();
    const cancel = q('button[type=button]');
    cancel.onclick = () => dialog.close();
    dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    form.onsubmit = async event => {
      event.preventDefault();
      const button = q('button[type=submit]');
      if (button.disabled || !fields.confirm.checked) return;
      button.disabled = cancel.disabled = true;
      button.textContent = '正在创建…';
      q('.error').textContent = '';
      try {
        const numeric = k => Number(fields[k].value);
        const result = await api('factor/candidates/'+id+'/track', {
          name:fields.account.value.trim(), start:fields.start.value, screen_job:current().job,
          factor_key:cand.factor_key, confirm:true, auto:fields.auto.checked, snapshot,
          rules:{window:numeric('window'), excess:numeric('excess')/100, drawdown:numeric('drawdown')/100,
            execution:numeric('execution'), fees:numeric('fees')},
        });
        if (dialog.open) {
          dialog.close();
          location.hash = 'paper/' + result.id;
        } else {
          notice('已创建跟踪账户 #' + result.id + '，可在模拟盘查看。');
        }
      } catch (err) {
        if (!dialog.open) return notice(err.message);
        q('.error').textContent = err.message;
        button.disabled = cancel.disabled = false;
        button.textContent = '确认并启动';
      }
    };
  } catch (err) {
    dialog.innerHTML = `<p role="alert">${esc(err.message)}</p><button>关闭</button>`;
    q('button').onclick = () => dialog.close();
  }
}
