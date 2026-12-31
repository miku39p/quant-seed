'use strict';

function managementWords(query) {
  return String(query || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
}

function managementFilter(items, query, text) {
  const words = managementWords(query);
  return items.filter(item => words.every(word => String(text(item) || '').toLowerCase().includes(word)));
}

function managementEmpty(message, action = '') {
  return `<section class="empty"><p>${esc(message)}</p>${action ? `<p>${action}</p>` : ''}</section>`;
}

function managementDelegate(container, handler) {
  container.onclick = event => {
    const target = event.target.closest('button, a, input[type=checkbox]');
    if (target && container.contains(target)) handler(event, target);
  };
}

function detailsIdentity(el, index) {
  const key = el.dataset?.detailsKey || el.dataset?.periods || el.dataset?.report || el.dataset?.key || el.id;
  if (key) return 'k:' + key;
  const summary = el.querySelector?.('summary')?.textContent?.trim();
  return summary ? `s:${summary}#${index}` : `i:${index}`;
}

function hasFocusedEditor(container) {
  if (!container || typeof document === 'undefined') return false;
  const active = document.activeElement;
  if (!active || active === document.body) return false;
  if (typeof container.contains === 'function' && !container.contains(active)) return false;
  const tag = String(active.tagName || '').toUpperCase();
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || Boolean(active.isContentEditable);
}

function captureUiState(container) {
  if (!container || typeof container.querySelectorAll !== 'function') {
    return {openDetails: new Set(), focus: null};
  }
  const openDetails = new Set(), closedDetails = new Set();
  const detailsList = [...container.querySelectorAll('details')];
  detailsList.forEach((el, idx) => {
    (el.open ? openDetails : closedDetails).add(detailsIdentity(el, idx));
  });
  let focus = null;
  const active = typeof document !== 'undefined' ? document.activeElement : null;
  if (active && typeof container.contains === 'function' && container.contains(active)) {
    const id = active.id || null;
    const name = active.getAttribute?.('name') || active.name || null;
    if (id || name) {
      focus = {
        id,
        name,
        tag: String(active.tagName || '').toUpperCase(),
        value: typeof active.value === 'string' ? active.value : undefined,
        selectionStart: typeof active.selectionStart === 'number' ? active.selectionStart : null,
        selectionEnd: typeof active.selectionEnd === 'number' ? active.selectionEnd : null,
      };
    } else {
      focus = {key: controlKey(active)};
    }
  }
  return {openDetails, closedDetails, focus};
}

function restoreUiState(container, snapshot, {restoreValue = false} = {}) {
  if (!container || !snapshot) return;
  if ((snapshot.openDetails?.size || snapshot.closedDetails?.size) && typeof container.querySelectorAll === 'function') {
    const detailsList = [...container.querySelectorAll('details')];
    detailsList.forEach((el, idx) => {
      const key = detailsIdentity(el, idx);
      if (snapshot.openDetails.has(key)) el.open = true;
      else if (snapshot.closedDetails?.has(key)) el.open = false;
    });
  }
  const focus = snapshot.focus;
  if (!focus) return;
  let target = focus.id ? $(focus.id) : null;
  if (focus.key) {
    target = [...container.querySelectorAll('button,input,a,summary')].find(el => controlKey(el) === focus.key);
  }
  if (!target && focus.name && typeof container.querySelector === 'function') {
    const escaped = focus.name.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    target = container.querySelector(`[name="${escaped}"]`);
  }
  if (!target) return;
  if (restoreValue && focus.value !== undefined && typeof target.value === 'string') {
    target.value = focus.value;
  }
  if (typeof target.focus === 'function') {
    try { target.focus({preventScroll: true}); } catch { target.focus(); }
  }
  if (focus.selectionStart != null && typeof target.setSelectionRange === 'function') {
    try { target.setSelectionRange(focus.selectionStart, focus.selectionEnd ?? focus.selectionStart); } catch {}
  }
}

// Match the same control within the same job or case even if rows change order.
function controlKey(el) {
  const row = el.closest?.('[data-id],[data-job],[data-run]');
  return JSON.stringify([row?.dataset.id, row?.dataset.job, row?.dataset.run,
    el.tagName, el.getAttribute?.('href'), el.className, el.dataset]);
}

function replaceResults(container, html) {
  const snapshot = captureUiState(container);
  container.innerHTML = html;
  restoreUiState(container, snapshot);
}

const _moduleCache = new Map();
const _modulePending = new Map();

function getLoadedModule(url) {
  return _moduleCache.get(url) || null;
}

function loadModule(url) {
  const cached = _moduleCache.get(url);
  if (cached) return Promise.resolve(cached);
  const inflight = _modulePending.get(url);
  if (inflight) return inflight;
  const promise = import(url).then(mod => {
    _moduleCache.set(url, mod);
    _modulePending.delete(url);
    return mod;
  }, error => {
    _modulePending.delete(url);
    throw error;
  });
  _modulePending.set(url, promise);
  return promise;
}

// Delay showing loading text/spinners so fast (<180ms) switches swap cleanly with zero flicker.
function beginDelayedLoad(container, isLive, onSlow, delayMs = 180) {
  container?.setAttribute?.('aria-busy', 'true');
  let timer = typeof setTimeout === 'function' ? setTimeout(() => {
    timer = null;
    if (isLive()) onSlow?.();
  }, delayMs) : null;
  return () => {
    if (timer != null && typeof clearTimeout === 'function') clearTimeout(timer);
    timer = null;
    if (isLive()) container?.removeAttribute?.('aria-busy');
  };
}

const DECK_PAGE_SIZE = 50;

function deckPager(shown, total, unit = '条') {
  if (shown >= total) return '';
  const step = Math.min(DECK_PAGE_SIZE, total - shown);
  return `<div class="row deckPager"><small data-deck-status>已显示 ${shown} / ${total} ${unit}</small><div class="tools">
    <button type="button" data-deck-more>加载更多（+${step}）</button>
    <button type="button" class="subtle" data-deck-all>显示全部</button></div></div>`;
}

function updateDeckPager(container, shown, total, unit = '条') {
  const pager = container?.querySelector?.('.deckPager');
  if (!pager) return;
  if (shown >= total) {
    pager.remove();
    return;
  }
  const step = Math.min(DECK_PAGE_SIZE, total - shown);
  const status = pager.querySelector?.('[data-deck-status]');
  if (status) status.textContent = `已显示 ${shown} / ${total} ${unit}`;
  const more = pager.querySelector?.('[data-deck-more]');
  if (more) more.textContent = `加载更多（+${step}）`;
}
