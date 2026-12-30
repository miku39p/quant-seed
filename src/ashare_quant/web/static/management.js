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
