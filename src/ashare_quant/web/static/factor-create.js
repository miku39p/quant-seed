'use strict';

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
  const previous = dispose;
  dispose = () => { previous?.(); listeners.abort(); };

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
