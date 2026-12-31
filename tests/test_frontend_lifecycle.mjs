import assert from 'node:assert/strict';
import {readdir, readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import {appContext} from './support/app.mjs';

const staticDir = new URL('../src/ashare_quant/web/static/', import.meta.url);
const read = name => readFile(new URL(name + '.js', staticDir), 'utf8');

test('all client API fetch calls are unified in http.js', async () => {
  const files = (await readdir(staticDir)).filter(f => f.endsWith('.js'));
  const directFetch = [];
  for (const file of files) {
    const src = await readFile(new URL(file, staticDir), 'utf8');
    if (/\bfetch\s*\(/.test(src)) directFetch.push(file);
  }
  assert.deepEqual(directFetch, ['http.js']);
});

test('api and requestJSON share unified headers, priority, and abort handling', async () => {
  const calls = [];
  const jsonResponse = (body, ok = true) => ({
    ok,
    headers: {get: name => name.toLowerCase() === 'content-type' ? 'application/json' : null},
    json: async () => body,
  });
  const ctx = appContext({
    fetch: async (url, init) => {
      calls.push({url, init});
      if (init?.signal?.aborted) {
        throw Object.assign(new Error('aborted'), {name: 'AbortError'});
      }
      if (url.endsWith('/fail')) return jsonResponse({error: '自定义错误', period: 2}, false);
      return jsonResponse({ok: true, url});
    },
  });
  vm.runInContext(await read('factor-charts'), ctx);
  vm.runInContext(await read('risk'), ctx);

  const ctrl = new AbortController();
  const res1 = await ctx.api('jobs', undefined, undefined, {signal: ctrl.signal, priority: 'low'});
  assert.equal(res1.ok, true);
  assert.equal(calls[0].url, '/api/jobs');
  assert.equal(calls[0].init.method, undefined);
  assert.equal(calls[0].init.signal, ctrl.signal);
  assert.equal(calls[0].init.priority, 'low');

  await ctx.requestJSON('factor/archive/1', 'PATCH', {favorite: true});
  assert.equal(calls[1].url, '/api/factor/archive/1');
  assert.equal(calls[1].init.method, 'PATCH');
  assert.equal(calls[1].init.headers['X-Quant-Seed'], '1');
  assert.equal(calls[1].init.body, '{"favorite":true}');

  await ctx.requestJSON('risk/presets/2', 'DELETE');
  assert.equal(calls[2].url, '/api/risk/presets/2');
  assert.equal(calls[2].init.method, 'DELETE');

  await assert.rejects(() => ctx.api('fail'), err => err.message === '自定义错误' && err.period === 2);

  ctrl.abort();
  await assert.rejects(() => ctx.api('jobs', undefined, undefined, {signal: ctrl.signal}), err => ctx.isAbortError(err));
});

test('rapid navigate() aborts previous in-flight route request and suppresses AbortError notice', async () => {
  const signals = [];
  const notices = [];
  const resolvers = [];
  const ctx = appContext({
    location: {hash: '#history'},
    window: {addEventListener(){}, scrollTo(){}},
    setTimeout: () => 1,
    clearTimeout() {},
    marketSize: () => '1 GiB',
    notice: msg => { if (msg) notices.push(msg); },
    fetch: (url, options) => new Promise((resolve, reject) => {
      const path = url.slice(5);
      signals.push({path, signal: options?.signal});
      options?.signal?.addEventListener('abort', () => {
        reject(Object.assign(new Error('The operation was aborted.'), {name: 'AbortError'}));
      });
      resolvers.push(resolve);
    }),
  });
  ctx.document.querySelectorAll = () => [];
  ctx.document.querySelector = () => null;

  const first = ctx.navigate();
  assert.equal(signals.length, 1);
  assert.equal(signals[0].path, 'runs');
  assert.equal(signals[0].signal.aborted, false);

  ctx.location.hash = '#home';
  const second = ctx.navigate();
  assert.equal(signals[0].signal.aborted, true);
  assert.equal(signals[1].path, 'runs');
  assert.equal(signals[1].signal.aborted, false);

  await first;
  assert.deepEqual(notices, []);

  resolvers[1]({ok:true,headers:{get:()=> 'application/json'},json:async()=>[]});
  await second;
  assert.deepEqual(notices, []);
});

test('refresh() skips destructive navigate when editor is focused and preserves open details in history and queue', async () => {
  let navigated = 0;
  const openPeriods = {open: true, dataset: {detailsKey: 'periods-r1/c1'}};
  const searchInput = {
    id: 'search',
    tagName: 'INPUT',
    value: '动量',
    selectionStart: 2,
    selectionEnd: 2,
    focused: false,
    focus() { this.focused = true; },
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; },
  };
  let renderedDetails = {open: false, dataset: {detailsKey: 'periods-r1/c1'}};
  const listNode = {
    innerHTML: '',
    contains: () => false,
    querySelectorAll: selector => selector === 'details' ? [listNode.innerHTML ? renderedDetails : openPeriods] : [],
  };

  let jobsPayload = {jobs: [{id: 'j1', status: 'running', label: 'A', stage: '运行', progress: 10, created: 1}], free: 512, disk_bytes: 2048, market_busy: false};
  const ctx = appContext({
    opts: {universes: {csi300: '沪深 300'}, models: {}},
    marketSize: () => '2 KiB',
    api: async (path, _b, _t, options) => {
      assert.equal(options?.priority, 'low');
      if (path === 'jobs') return jobsPayload;
      if (path === 'runs') return [];
      return {};
    },
  });
  ctx.document.querySelector = () => null;
  ctx.document.activeElement = searchInput;
  ctx.$('page').contains = node => node === searchInput;

  // On 'home', a focused editor inside #page prevents polling from triggering navigate().
  vm.runInContext("route='home'; jobs=[{id:'j1',status:'running'}]; lastJobs=JSON.stringify([['j1','running']]);", ctx);
  ctx.navigate = () => { navigated++; };
  jobsPayload = {jobs: [{id: 'j1', status: 'success', label: 'A', stage: '完成', progress: 100, created: 1}], free: 512, disk_bytes: 2048, market_busy: false};
  await ctx.refresh();
  assert.equal(navigated, 0);

  // When focus leaves the editor, captureUiState / restoreUiState preserves open <details> on redraw.
  const snap = ctx.captureUiState(listNode);
  assert.ok(snap.openDetails.has('k:periods-r1/c1'));
  listNode.innerHTML = '<details data-details-key="periods-r1/c1"></details>';
  ctx.restoreUiState(listNode, snap);
  assert.equal(renderedDetails.open, true);

  // Focus & cursor position restoration inside a redrawn container.
  const queueContainer = {
    contains: node => node === searchInput,
    querySelectorAll: () => [],
    querySelector: () => searchInput,
  };
  ctx.$('search').focus = () => { searchInput.focused = true; };
  ctx.$('search').setSelectionRange = (s, e) => { searchInput.selectionStart = s; searchInput.selectionEnd = e; };
  const focusSnap = ctx.captureUiState(queueContainer);
  assert.equal(focusSnap.focus?.id, 'search');
  assert.equal(focusSnap.focus?.selectionStart, 2);
  ctx.restoreUiState(queueContainer, focusSnap);
  assert.equal(searchInput.focused, true);
});

test('combinations polling aborts on dispose and preserves expanded member details across redraws', async () => {
  const source = (await read('combinations')).replace('export async', 'async');
  let timerFn;
  let capturedSignal;
  const detailsBefore = {open: true, dataset: {detailsKey: 'combo-members'}};
  const detailsAfter = {open: false, dataset: {detailsKey: 'combo-members'}};
  let renders = 0;

  const ctx = appContext({
    opts: {benchmarks: {SH000300: '沪深 300'}, universes: {csi300: '沪深 300'}},
    riskSummaryText: () => '无',
    benchmarkName: () => '沪深 300',
    shareText: v => String(v),
    table: () => '<table></table>',
    setTimeout: fn => { timerFn = fn; return 1; },
    clearTimeout: () => { timerFn = null; },
    api: async (_path, _b, _t, options) => {
      capturedSignal = options?.signal;
      return {
        id: 'c1', label: '测试组合', status: 'running', stage: '评估中', progress: 50, created: 100,
        plan: {
          universe: 'csi300',
          snapshot: '2025-02-10',
          rules: {size: 2, limit: 5, correlation: 0.7, method: 'equal_weight', cap: 60},
          windows: [{actual_start: '2024-01-02', actual_end: '2024-06-28', trading_days: 120}],
          members: [{title: '动量', count: 5, job: 's1', end: '2024-06-28', expression: 'Ref($close, 5)'}],
          template: {
            benchmark: 'SH000300', cash: 60000, trading: {},
            case: {portfolio: {universe: 'csi300', interval: 20, exposure: 1}, signal_risk: null, account_risk: null},
          },
        },
        result: null,
      };
    },
  });
  ctx.document.hidden = false;
  ctx.$('page').contains = () => false;
  ctx.$('page').querySelectorAll = selector => {
    if (selector !== 'details') return [];
    return renders === 0 ? [detailsBefore] : [detailsAfter];
  };
  Object.defineProperty(ctx.$('page'), 'innerHTML', {
    get() { return this._html || ''; },
    set(val) { this._html = val; renders++; },
  });

  vm.runInContext(`{ ${source}\n globalThis.combinationPage = combinationPage; }`, ctx);
  await ctx.combinationPage(1, 'c1');
  assert.equal(detailsAfter.open, true);
  assert.equal(typeof timerFn, 'function');
  assert.equal(capturedSignal.aborted, false);

  vm.runInContext('dispose()', ctx);
  assert.equal(capturedSignal.aborted, true);
  assert.equal(timerFn, null);
});

test('daily polling aborts on dispose and preserves both report and memory details open state', async () => {
  const source = (await read('daily')).replace(/^import .*;\n/, '').replace('export function', 'function');
  let timerFn;
  let lastSignal;
  const report = {
    job: 'd1', snapshot: '2025-02-10', status: 'running', progress: 40, stage: '筛选中',
    created: 100, attempt: 1, trigger: 'auto', demo: true, model: 'demo', prompt: '测试',
    requested: 3, generated: 1, skipped: 0, passed: 0, rejected: 0, failed: 0,
    items: [], windows: [], attempts: {}, reviewed: null,
    rationale: '依据', market: {date: '2025-02-10', label: '震荡'},
    memory: {days: 30, total: 1, outcomes: {通过: 1}, families: {}, regimes: {}, examples: [{expression: '$close', result: '通过'}]},
  };
  const reportDetails = {open: true, dataset: {report: 'd1'}};
  const memoryBefore = {open: true, dataset: {memory: 'd1'}};
  const memoryAfter = {open: false, dataset: {memory: 'd1'}};
  let draws = 0;
  const container = {
    isConnected: true,
    _html: '',
    get innerHTML() { return this._html; },
    set innerHTML(val) { this._html = val; draws++; },
    querySelectorAll(sel) {
      if (sel === '[data-report][open]') return [reportDetails];
      if (sel === '[data-memory][open]') return [memoryBefore];
      if (sel === '[data-memory]') return [memoryAfter];
      return [];
    },
    addEventListener() {},
    removeEventListener() {},
  };
  const ctx = appContext({
    document: {hidden: false, getElementById: () => ({addEventListener(){}, querySelectorAll: () => []}), addEventListener(){}},
    setTimeout: fn => { timerFn = fn; return 1; },
    clearTimeout: () => { timerFn = null; },
    notice: assert.fail,
    api: async (_path, _b, _t, options) => {
      lastSignal = options?.signal;
      return {reports: [report]};
    },
  });
  vm.runInContext(`{ ${source}\n globalThis.dailyPage = dailyPage; }`, ctx);
  ctx.dailyPage(1, container, 'd1');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(draws, 1);
  assert.equal(memoryAfter.open, true);
  assert.equal(lastSignal.aborted, false);

  vm.runInContext('dispose()', ctx);
  assert.equal(lastSignal.aborted, true);
  assert.equal(timerFn, null);
});

test('paper rapid day switching aborts stale session fetch and catch-up preserves upcoming details', async () => {
  const paperSrc = await read('paper');
  const attrSrc = await read('attribution');
  const d1 = '2025-02-06', d2 = '2025-02-07';
  const spec = {portfolio: {universe: 'csi300', exposure: 1, interval: 2}, trading: {}, source: {},
    strategies: [{name: 'momentum', count: 1}], definitions: {momentum: {title: '动量'}}};
  const account = {id: 1, day: d2, benchmark: 'SH000300', auto: true, remaining: 1,
    upcoming: [{signal: '2025-02-10', execution: '2025-02-11'}], spec};
  const curve = [d1, d2].map(day => ({day, nav: 1, benchmark_nav: 1, snapshot: 's1'}));
  const book = {positions: {}, actions: [], orders: [], equity: 60000, cash: 60000};

  const sessionSignals = [];
  const pendingSessions = [];
  let pollFn;
  const ctx = appContext({
    opts: {models: {momentum: {title: '动量'}}, universes: {csi300: '沪深 300'}},
    riskSelectHtml: () => '',
    riskSummaryText: () => '无',
    benchmarkName: String,
    mountChart: () => () => {},
    MutationObserver: class { observe(){} disconnect(){} },
    Event,
    setInterval: fn => { pollFn = fn; return 1; },
    clearInterval() {},
    setTimeout,
    clearTimeout,
    notice: assert.fail,
    api: (path, _b, _t, options) => {
      if (path.startsWith('paper/accounts/1/session')) {
        sessionSignals.push({path, signal: options?.signal});
        return new Promise((resolve, reject) => {
          options?.signal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('aborted'), {name: 'AbortError'}));
          });
          pendingSessions.push(() => resolve({book}));
        });
      }
      if (path === 'paper') return Promise.resolve({accounts: [account], tracks: [], benchmarks: {SH000300: '沪深 300'}, latest: d2});
      if (path === 'risk') return Promise.resolve({});
      if (path === 'paper/accounts/1/history') return Promise.resolve({curve, stats: {}});
      if (path === 'paper/accounts/1') return Promise.resolve({bindings: [{spec}], logs: [], monitor: null});
      return Promise.resolve({});
    },
  });
  ctx.document.hidden = false;
  ctx.window.removeEventListener = () => {};
  const origGetById = ctx.document.getElementById;
  const enriched = new Set();
  ctx.document.getElementById = id => {
    const node = origGetById(id);
    if (!enriched.has(id)) {
      enriched.add(id);
      Object.assign(node, {
        innerHTML: '',
        value: '1',
        querySelector: () => null,
        replaceChildren() { this.innerHTML = ''; },
        setAttribute() {},
        dispatchEvent() {},
      });
    }
    return node;
  };
  ctx.$('accountTabs').querySelectorAll = () => [{dataset: {view: 'daily'}, setAttribute(){}}];
  ctx.$('paperProgress').hidden = true;
  ctx.$('analysis').hidden = true;

  vm.runInContext(attrSrc, ctx);
  vm.runInContext(paperSrc, ctx);
  await ctx.paperPage(1, '1');

  // Initial load requested d2; clicking prevDay requests d1 and aborts the still-pending d2 request.
  assert.equal(sessionSignals.length, 1);
  assert.equal(sessionSignals[0].signal.aborted, false);
  ctx.$('prevDay').onclick();
  assert.equal(sessionSignals.length, 2);
  assert.equal(sessionSignals[0].signal.aborted, true);
  assert.equal(sessionSignals[1].signal.aborted, false);
  pendingSessions[1]();
  await new Promise(resolve => setImmediate(resolve));

  // Catch-up polling preserves expanded paperUpcoming <details>.
  ctx.$('paperUpcoming').querySelector = sel => sel === 'details' ? {open: true} : null;
  await pollFn();
  assert.match(ctx.$('paperUpcoming').innerHTML, /<details class="list" data-details-key="paper-upcoming" open>/);

  // Leaving the page aborts in-flight paper requests cleanly.
  ctx.$('nextDay').onclick();
  const lastSig = sessionSignals.at(-1).signal;
  assert.equal(lastSig.aborted, false);
  vm.runInContext('dispose()', ctx);
  assert.equal(lastSig.aborted, true);
});

test('money() and shares() preserve empty/NaN/tiny-fraction formatting and global bindings', () => {
  const ctx = appContext();
  assert.equal(typeof ctx.money, 'function');
  assert.equal(typeof ctx.shares, 'function');
  assert.equal(ctx.money(''), '—');
  assert.equal(ctx.money(null), '—');
  assert.equal(ctx.money(Number.NaN), '—');
  assert.equal(ctx.money(1234.5), '1,234.50');
  assert.equal(ctx.shares(''), '—');
  assert.equal(ctx.shares(null), '—');
  assert.equal(ctx.shares(0.005), '&lt;0.01');
  assert.equal(ctx.shares(100), '100');
});

test('bindFactorPicker chains dispose and screening formPage dispose aborts in-flight check request', async () => {
  const screenSrc = (await read('screening')).replace(/export \{[^}]+\};?\s*$/, '').replace(/export (async )?function/g, '$1function');
  let checkSignal;
  let debounceFn;
  let priorDisposed = false;
  let pointerListenerAborted = false;

  const box = {
    checked: true,
    dataset: {key: 'momentum', title: '动量'},
    parentElement: {hidden: false},
  };
  const picker = {open: false, contains: () => false, querySelector: () => ({focus(){}})};
  const ctx = appContext({
    opts: {
      snapshot: '2025-02-10', first: '2024-01-02', last: '2025-02-10', max_batch_accounts: 100,
      universes: {csi300: '沪深 300'},
      models: {momentum: {title: '动量', formula: 'Ref($close,5)', description: '动量', parameters: {}}},
      candidates: false,
    },
    benchmarkName: () => '沪深 300',
    shareText: v => String(v),
    Event,
    setTimeout: fn => { debounceFn = fn; return 1; },
    clearTimeout() { debounceFn = null; },
    api: (path, _body, _token, options) => {
      if (path === 'factor/screens/check') {
        checkSignal = options?.signal;
        return new Promise((_resolve, reject) => {
          options?.signal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('aborted'), {name: 'AbortError'}));
          });
        });
      }
      if (path === 'runs') {
        return Promise.resolve([{
          id: 'r1', status: 'success', name: '基线',
          options: {actual_start: '2024-01-02', actual_end: '2024-06-28', cash: 60000, benchmark: 'SH000300', open_cost: 0.0005},
          cases: [{
            key: 'c1', status: 'success',
            config: {portfolio: {universe: 'csi300', interval: 20, exposure: 1}, strategies: [{name: 'momentum', count: 5}]},
          }],
        }]);
      }
      return Promise.resolve({});
    },
  });
  ctx.document.addEventListener = (type, _fn, opts) => {
    if (type === 'pointerdown' && opts?.signal) {
      opts.signal.addEventListener('abort', () => { pointerListenerAborted = true; });
    }
  };
  ctx.document.createElement = () => ({className: '', innerHTML: '', remove(){}, querySelector: () => null, querySelectorAll: () => []});
  const origGetById = ctx.document.getElementById;
  const enriched = new Set();
  ctx.document.getElementById = id => {
    const node = origGetById(id);
    if (!enriched.has(id)) {
      enriched.add(id);
      Object.assign(node, {
        value: '', checked: false, hidden: false, disabled: false, isConnected: true,
        dataset: {}, classList: {toggle(){}}, children: [],
        elements: new Proxy({}, {get: () => ({value: '5', max: 1})}),
        querySelector: () => ({disabled: false, value: '2024-01-02'}),
        querySelectorAll: () => [],
        append(){},
        dispatchEvent(){},
        checkValidity: () => true,
      });
    }
    return node;
  };
  ctx.$('corrPicker').open = false;
  Object.assign(ctx.$('corrPicker'), picker, {querySelectorAll: () => [box]});
  ctx.$('screenSource').value = 'r1/c1';
  ctx.$('screenName').value = '筛选';
  ctx.$('periods').children = [{
    querySelector: sel => ({
      value: sel.includes('start') ? '2024-01-02' : '2024-06-28',
      setAttribute(){}, removeAttribute(){},
      querySelector: () => ({textContent: '', hidden: false}),
      textContent: '', hidden: false, replaceChildren(){},
    }),
    querySelectorAll: () => [],
  }];

  vm.runInContext(await read('factor-charts'), ctx);
  vm.runInContext(await read('factor-lab'), ctx);
  vm.runInContext(await read('factor-create'), ctx);
  vm.runInContext(await read('factor'), ctx);
  vm.runInContext(`{ ${screenSrc}\n globalThis.screenPage = screenPage; }`, ctx);

  // Set an existing dispose before opening screenPage to verify chaining.
  ctx.onPriorDispose = () => { priorDisposed = true; };
  vm.runInContext('dispose = () => onPriorDispose();', ctx);

  await ctx.screenPage(1, 'new');
  box.checked = true;
  box.onchange();
  assert.equal(typeof debounceFn, 'function');
  debounceFn();
  assert.ok(checkSignal, 'factor/screens/check should receive an AbortSignal');
  assert.equal(checkSignal.aborted, false);

  vm.runInContext('dispose()', ctx);
  assert.equal(checkSignal.aborted, true);
  assert.equal(pointerListenerAborted, true);
  assert.equal(priorDisposed, true);
});
