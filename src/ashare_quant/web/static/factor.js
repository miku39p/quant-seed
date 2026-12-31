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
      const updated = await requestJSON('factor/archive/' + record.id, 'PATCH', {name: name.value, note: note.value});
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
      await requestJSON('factor/archive/' + a.id, 'DELETE');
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

async function renderFactorManagePage(current, tabParam, focusId = null) {
  if (['single', 'corr', 'library', 'lab', 'screen', 'daily'].includes(tabParam) || (opts.factor_ai && tabParam === 'ai') || (opts.candidates && tabParam === 'candidates') || (opts.regimes && tabParam === 'regimes')) factorFilter.tab = tabParam;
  const [recordsInit, cat, labCat, candidateList] = await Promise.all([
    requestJSON('factor/archive'),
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

  const archiveHaystack = new WeakMap();
  const archiveSearchText = a => {
    const sig = `${a.name || ''}\0${a.note || ''}`;
    const cached = archiveHaystack.get(a);
    if (cached && cached.sig === sig) return cached.text;
    const text = [a.name, a.note, a.universe_title, a.universe, a.actual_start, a.actual_end,
      archiveTime(a.created), archiveFactors(a), a.factors.map(f => f.key).join(' '),
      FACTOR_KIND_LABEL[a.kind]].join(' ').toLowerCase();
    archiveHaystack.set(a, {sig, text});
    return text;
  };

  let generation = 0, finishTabLoad;
  let archiveLimit = DECK_PAGE_SIZE, currentShown = [], renderedCount = 0;

  function bindArchivePager() {
    const more = listWrap.querySelector?.('[data-deck-more]');
    const all = listWrap.querySelector?.('[data-deck-all]');
    if (more) more.onclick = () => {
      archiveLimit += DECK_PAGE_SIZE;
      appendArchiveMore();
    };
    if (all) all.onclick = () => {
      archiveLimit = currentShown.length;
      appendArchiveMore();
    };
  }

  function appendArchiveMore() {
    const deck = listWrap.querySelector?.('.deck');
    const next = Math.min(archiveLimit, currentShown.length);
    if (!deck || next <= renderedCount) return render();
    deck.insertAdjacentHTML('beforeend', currentShown.slice(renderedCount, next).map(factorRecordCard).join(''));
    renderedCount = next;
    updateDeckPager(listWrap, renderedCount, currentShown.length);
  }

  function render(resetLimit = false) {
    if (current !== version || !listWrap.isConnected) return;
    if (resetLimit) archiveLimit = DECK_PAGE_SIZE;
    finishTabLoad?.();
    finishTabLoad = null;
    const run = ++generation;
    const live = () => current === version && run === generation && listWrap.isConnected;
    dispose?.(); dispose = null;
    factorFilter.query = search.value;
    factorFilter.favorite = favorites.checked;
    const q = managementWords(factorFilter.query);
    const matched = records.filter(a => (!factorFilter.favorite || a.favorite)
      && (!q.length || q.every(word => archiveSearchText(a).includes(word))));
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
    const mountLazyTab = (tabName, url, label, mount) => {
      const stillActive = () => live() && factorFilter.tab === tabName;
      listWrap.inert = true;
      const done = beginDelayedLoad(listWrap, live, () => {
        listWrap.innerHTML = `<p>正在加载${label}…</p>`;
      });
      const finish = () => {
        done();
        if (live()) listWrap.inert = false;
      };
      finishTabLoad = finish;
      const cached = getLoadedModule(url);
      Promise.resolve(cached || loadModule(url)).then(mod => {
        if (!stillActive()) return;
        return mount(mod);
      }).catch(err => {
        if (stillActive()) {
          listWrap.innerHTML = `<section class="error" role="alert">${esc(err.message)}</section>`;
          notice(err.message);
        }
      }).finally(finish);
    };
    if (isAI) {
      mountLazyTab('ai', '/static/factor-ai.js', ' AI 选因子', module => module.renderAI(listWrap, opts.factor_ai));
    } else if (isCandidates) {
      mountLazyTab('candidates', '/static/candidates.js', '候选因子', module => module.renderCandidates(current, listWrap, focusId, run === 1 ? candidateList : null));
    } else if (isRegimes) {
      mountLazyTab('regimes', '/static/regimes.js', '市场状态分析', module => module.renderRegimes(current, listWrap));
    } else if (isDaily) {
      mountLazyTab('daily', '/static/daily.js', '研究日报', module => module.dailyPage(current, listWrap));
    } else if (isScreen) {
      newBtn.textContent = '＋ 新建筛选';
      newBtn.href = '#factor/screen/new';
      mountLazyTab('screen', '/static/screening.js', '筛选任务', module => module.screenList(current, listWrap));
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
      currentShown = shown;
      if (shown.length) {
        const slice = shown.slice(0, archiveLimit);
        renderedCount = slice.length;
        listWrap.innerHTML = `<div class="deck">${slice.map(factorRecordCard).join('')}</div>${deckPager(renderedCount, shown.length)}`;
        bindArchivePager();
      } else {
        renderedCount = 0;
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
    records = await requestJSON('factor/archive');
    if (current === version && listWrap.isConnected) render();
  };

  $('factorModeTabs').onclick = e => {
    const btn = e.target.closest('button[data-tab]');
    if (!btn) return;
    if (factorFilter.tab === btn.dataset.tab) return;
    navRequests.abortAll();
    focusId = null;
    factorFilter.tab = btn.dataset.tab;
    history.replaceState(null, '', '#factor/' + factorFilter.tab);
    notice();
    render(true);
  };
  search.oninput = () => render(true);
  favorites.onchange = () => render(true);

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
        Object.assign(a, await requestJSON('factor/archive/' + a.id, 'PATCH', {favorite: !a.favorite}));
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
      if (a) confirmArchiveDelete(a, () => reload().catch(err => { if (err.name !== 'AbortError') notice(err.message); }));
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
        Object.assign(item, await requestJSON('factor/lab/' + item.id, 'PATCH', {favorite: !item.favorite}));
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
    a = await requestJSON('factor/archive/' + id);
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
        Object.assign(a, await requestJSON('factor/archive/' + a.id, 'PATCH', {favorite: !a.favorite}));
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

async function renderFactorComparePage(current, rawIds) {
  const ids = (rawIds || '').split(',').map(Number).filter(n => Number.isInteger(n) && n > 0);
  let cmp;
  try {
    cmp = await requestJSON('factor/archive/compare', 'POST', {ids}, {pageRead: true});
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
    const module = await loadModule('/static/daily.js');
    if (current === version) return module.dailyPage(current, page, parts[2]);
    return;
  }
  if (parts[1] === 'screen' && parts[2]) {
    const module = await loadModule('/static/screening.js');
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
