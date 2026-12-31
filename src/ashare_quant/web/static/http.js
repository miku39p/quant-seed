'use strict';

const $ = id => document.getElementById(id);
const page = $('page');
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[c]));
const pct = v => v == null ? '—' : (v > 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
const _numFmt = typeof Intl !== 'undefined' ? new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2}) : null;
const _moneyFmts = new Map();
const _dateFmt = typeof Intl !== 'undefined' ? new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}) : null;
const num = v => v == null ? '—' : (_numFmt ? _numFmt.format(Number(v)) : Number(v).toLocaleString('zh-CN', {maximumFractionDigits: 2}));
const colored = v => `<strong class="${v > 0 ? 'up' : 'down'}">${pct(v)}</strong>`;
const labels = {
  success: '已完成', running: '运行中', incomplete: '未完成', queued: '等待中',
  failed: '失败', cancelled: '已取消', cancelling: '取消中', pending: '待执行',
};
const pill = s => `<span class="pill ${esc(s)}">${labels[s] || '未知状态'}</span>`;
const fmt = t => {
  const d = new Date(t);
  if (!_dateFmt || Number.isNaN(d.getTime())) {
    return d.toLocaleString('zh-CN', {
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
    });
  }
  return _dateFmt.format(d);
};
const created = id => fmt(id.replace(/^backtest-(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)\d+Z$/, '$1-$2-$3T$4:$5:$6Z'));
function money(value, digits = 2) {
  if (value == null || value === '' || !Number.isFinite(+value)) return '—';
  if (typeof Intl !== 'undefined') {
    let f = _moneyFmts.get(digits);
    if (!f) {
      f = new Intl.NumberFormat('zh-CN', {minimumFractionDigits: digits, maximumFractionDigits: digits});
      _moneyFmts.set(digits, f);
    }
    return f.format(Number(value));
  }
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
    release(key, signal) {
      if (controllers.get(key)?.signal === signal) controllers.delete(key);
    },
  };
}

const selected = new Set();
let opts, runs = [], jobs = [], dispose, route = '', version = 0, active = false;
const navRequests = createRequestScope();
const pollRequests = createRequestScope();

// Unless a component supplies its own signal, reads belong to the current page.
// Writes survive navigation. Read-only POSTs can opt in explicitly.
async function requestJSON(path, method = 'GET', body, options = {}) {
  const {token, signal, timeoutMs, priority, pageRead = method === 'GET', key = Symbol()} = options;
  const init = {};
  if (method !== 'GET') {
    init.method = method;
    init.headers = {'Content-Type': 'application/json', 'X-Quant-Seed': '1'};
    if (token) init.headers['Idempotency-Key'] = token;
    init.body = JSON.stringify(body ?? {});
  }
  if (priority) init.priority = priority;
  const owned = pageRead && !signal ? navRequests.next(key) : undefined;
  try {
    const combined = composeRequestSignal(signal || owned, timeoutMs);
    if (combined) init.signal = combined;
    const response = await fetch('/api/' + path, init);
    combined?.throwIfAborted();
    if (!response.headers.get('Content-Type')?.includes('application/json')) {
      throw Error('连接中断或登录已过期，请刷新页面');
    }
    const data = await response.json();
    combined?.throwIfAborted();
    if (!response.ok) throw Object.assign(Error(data.error || '请求失败'), {period: data.period});
    return data;
  } catch (error) {
    if (error.name === 'TimeoutError') throw new Error('请求超时，请稍后重试', {cause: error});
    throw error;
  } finally {
    if (owned) navRequests.release(key, owned);
  }
}

function api(path, body, token, options) {
  return requestJSON(path, body === undefined ? 'GET' : 'POST', body, {...options, token});
}
