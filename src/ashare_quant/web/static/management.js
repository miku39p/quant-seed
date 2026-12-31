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
