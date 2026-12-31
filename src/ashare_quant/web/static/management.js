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

// Match the same control within the same job or case even if rows change order.
function replaceResults(container, html) {
  const focused = document.activeElement;
  const controlKey = el => {
    const row = el.closest('[data-id],[data-job],[data-run]');
    return JSON.stringify([row?.dataset.id, row?.dataset.job, row?.dataset.run,
      el.tagName, el.getAttribute('href'), el.className, el.dataset]);
  };
  const key = focused && container.contains(focused) ? controlKey(focused) : null;
  const periods = new Map();
  for (const group of container.querySelectorAll('details[data-periods]')) {
    periods.set(group.dataset.periods, group.open);
  }
  container.innerHTML = html;
  if (periods.size) {
    for (const group of container.querySelectorAll('details[data-periods]')) {
      if (periods.has(group.dataset.periods)) group.open = periods.get(group.dataset.periods);
    }
  }
  if (key) {
    for (const el of container.querySelectorAll('button,input,a,summary')) {
      if (controlKey(el) === key) {
        el.focus({preventScroll: true});
        break;
      }
    }
  }
}
