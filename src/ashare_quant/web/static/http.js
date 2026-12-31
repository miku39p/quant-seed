'use strict';

const $ = id => document.getElementById(id);
const page = $('page');
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[c]));
const pct = v => v == null ? '—' : (v > 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
const num = v => v == null ? '—' : Number(v).toLocaleString('zh-CN', {maximumFractionDigits: 2});
const colored = v => `<strong class="${v > 0 ? 'up' : 'down'}">${pct(v)}</strong>`;
const labels = {
  success: '已完成', running: '运行中', incomplete: '未完成', queued: '等待中',
  failed: '失败', cancelled: '已取消', cancelling: '取消中', pending: '待执行',
};
const pill = s => `<span class="pill ${esc(s)}">${labels[s] || '未知状态'}</span>`;
const fmt = t => new Date(t).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});
const created = id => fmt(id.replace(/^backtest-(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)\d+Z$/, '$1-$2-$3T$4:$5:$6Z'));
function money(value, digits = 2) {
  if (value == null || value === '' || !Number.isFinite(+value)) return '—';
  return Number(value).toLocaleString('zh-CN', {minimumFractionDigits: digits, maximumFractionDigits: digits});
}
function shares(value) {
  if (value == null || value === '') return '—';
  return +value > 0 && +value < 0.01 ? '&lt;0.01' : num(value);
}

// Month helpers shared by the signal-record calendar and the paper-account operation log.
function shiftMonth(ym, delta) {
  const [y, m] = ym.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1 + delta, 1)).toISOString().slice(0, 7);
}
const monthLabel = ym => `${ym.slice(0, 4)} 年 ${Number(ym.slice(5))} 月`;

// Monday-first month grid. marks maps each marked day (YYYY-MM-DD) to its data;
// cell(dayOfMonth, day, data, isSelected) returns the markup for a marked day.
function monthCalendarCells(month, marks, selectedDay, cell) {
  const [y, m] = month.split('-').map(Number);
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
  const count = new Date(Date.UTC(y, m, 0)).getUTCDate();
  let cells = ['一', '二', '三', '四', '五', '六', '日'].map(w => `<span class="log-week">${w}</span>`).join('');
  cells += '<span></span>'.repeat(lead);
  for (let d = 1; d <= count; d++) {
    const day = `${month}-${String(d).padStart(2, '0')}`;
    cells += marks.has(day) ? cell(d, day, marks.get(day), day === selectedDay) : `<span class="log-day">${d}</span>`;
  }
  return cells;
}

function notice(msg = '') {
  const box = $('notice');
  if (!box) return;
  box.textContent = msg;
  box.hidden = !msg;
}

function isAbortError(error) {
  return Boolean(error && (error.name === 'AbortError' || error.code === 20));
}

function composeRequestSignal(signal, timeoutMs) {
  const signals = [];
  if (signal) signals.push(signal);
  if (typeof timeoutMs === 'number' && timeoutMs > 0 &&
      typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    signals.push(AbortSignal.timeout(timeoutMs));
  }
  if (!signals.length) return undefined;
  if (signals.length === 1) return signals[0];
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
    return AbortSignal.any(signals);
  }
  return signals[0];
}

function createRequestScope() {
  const controllers = new Map();
  return {
    next(key = 'default') {
      const prev = controllers.get(key);
      if (prev) prev.abort();
      if (typeof AbortController !== 'function') {
        controllers.delete(key);
        return undefined;
      }
      const ctrl = new AbortController();
      controllers.set(key, ctrl);
      return ctrl.signal;
    },
    abort(key = 'default') {
      const prev = controllers.get(key);
      if (prev) {
        controllers.delete(key);
        prev.abort();
      }
    },
    abortAll() {
      for (const ctrl of controllers.values()) ctrl.abort();
      controllers.clear();
    },
    active(key = 'default') {
      const ctrl = controllers.get(key);
      return Boolean(ctrl && !ctrl.signal?.aborted);
    },
  };
}

async function requestApi(url, options = {}) {
  const {method, body, token, signal, timeoutMs, priority} = options || {};
  const verb = (method || (body === undefined ? 'GET' : 'POST')).toUpperCase();
  const init = {};
  if (verb !== 'GET' && verb !== 'HEAD') {
    init.method = verb;
    init.headers = {
      'Content-Type': 'application/json',
      'X-Quant-Seed': '1',
      ...(token ? {'Idempotency-Key': token} : {}),
    };
    init.body = JSON.stringify(body ?? {});
  }
  const combinedSignal = composeRequestSignal(signal, timeoutMs);
  if (combinedSignal) init.signal = combinedSignal;
  if (priority) init.priority = priority;
  let response;
  try {
    response = await fetch('/api/' + url, init);
  } catch (err) {
    if (err && err.name === 'TimeoutError') {
      throw new Error('请求超时，请稍后重试', {cause: err});
    }
    throw err;
  }
  if (!response.headers.get('Content-Type')?.includes('application/json')) {
    throw Error('连接中断或登录已过期，请刷新页面');
  }
  const data = await response.json();
  if (!response.ok) throw Object.assign(Error(data.error || '请求失败'), {period: data.period});
  return data;
}

async function api(url, body, token, options) {
  return requestApi(url, {
    method: body === undefined ? 'GET' : 'POST',
    body,
    token,
    ...(options || {}),
  });
}

function detailsIdentity(el, index) {
  const key = el.dataset?.detailsKey || el.dataset?.report || el.dataset?.key || el.id;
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
  const openDetails = new Set();
  const detailsList = [...container.querySelectorAll('details')];
  detailsList.forEach((el, idx) => {
    if (el.open) openDetails.add(detailsIdentity(el, idx));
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
    }
  }
  return {openDetails, focus};
}

function restoreUiState(container, snapshot, {restoreValue = false} = {}) {
  if (!container || !snapshot) return;
  if (snapshot.openDetails?.size && typeof container.querySelectorAll === 'function') {
    const detailsList = [...container.querySelectorAll('details')];
    detailsList.forEach((el, idx) => {
      if (snapshot.openDetails.has(detailsIdentity(el, idx))) el.open = true;
    });
  }
  const focus = snapshot.focus;
  if (!focus) return;
  let target = focus.id ? $(focus.id) : null;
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

const selected = new Set();
let opts, runs = [], jobs = [], dispose, route = '', version = 0, active = false;
const navRequests = createRequestScope();
const pollRequests = createRequestScope();
