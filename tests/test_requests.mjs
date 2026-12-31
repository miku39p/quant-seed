import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import {appContext} from './support/app.mjs';

const json = (data, ok = true) => ({ok, headers:{get:()=>'application/json'}, json:async()=>data});

test('deferred scripts run together in index order', async()=>{
  const root = new URL('../src/ashare_quant/web/static/',import.meta.url);
  const html = await readFile(new URL('index.html',root),'utf8');
  const node = {addEventListener(){}, querySelectorAll:()=>[]};
  const document = {getElementById:id=>id==='series'?null:node,addEventListener(){}};
  const ctx = vm.createContext({document,window:node});
  for(const [,filename] of html.matchAll(/<script defer src="\/static\/([^"]+)"/g)){
    const path = filename==='report.js'?'../../report.js':filename;
    vm.runInContext(await readFile(new URL(path,root),'utf8'),ctx,{filename});
  }
  for(const name of ['api','navigate','buildForm','plot','detail','renderFactorLabPage',
    'renderFactorNewPage','renderQuantileChart','factorPage']) assert.equal(typeof ctx[name],'function',name);
});

test('navigation cancels page reads including read-only POSTs, leaving jobs and writes intact', async()=>{
  const requests = [];
  const ctx = appContext({fetch:(path,options)=>new Promise(resolve=>requests.push({path,options,resolve})),
    renderRoute:async()=>{}});
  const read = ctx.api('runs');
  const preview = ctx.requestJSON('factor/lab/preview','POST',{}, {pageRead:true});
  const write = ctx.api('jobs',{name:'test'},'test-token');
  const background = ctx.api('jobs',undefined,undefined,{pageRead:false});
  await ctx.navigate();
  assert.equal(requests[0].options.signal.aborted,true);
  assert.equal(requests[1].options.signal.aborted,true);
  assert.equal(requests[2].options.signal,undefined);
  assert.equal(requests[3].options.signal,undefined);
  assert.equal(requests[2].options.headers['Idempotency-Key'],'test-token');
  assert.equal(requests[2].options.headers['X-Quant-Seed'],'1');
  assert.equal(requests[2].options.body,'{"name":"test"}');
  // A response already in flight can still be delivered after cancellation.
  for(const r of requests) r.resolve(json('ok'));
  await assert.rejects(read,{name:'AbortError'});
  await assert.rejects(preview,{name:'AbortError'});
  assert.deepEqual(await Promise.all([write,background]),['ok','ok']);
});

test('a superseded page cannot render late or unregister its replacement', async()=>{
  const requests = [];
  const ctx = appContext({fetch:async(path,{signal})=>({...json(null),
    json:()=>new Promise(resolve=>requests.push({path,signal,resolve}))})});
  const load = (name,n)=>ctx.requestJSON(name+'?page='+n,'GET',undefined,{key:name});
  const first = load('orders',1);
  const positions = load('positions',1);
  await new Promise(resolve=>setImmediate(resolve));
  const second = load('orders',2);
  requests[0].resolve('late');
  await assert.rejects(first,{name:'AbortError'});
  const last = load('orders',3);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(requests[2].signal.aborted,true);
  assert.equal(requests[1].signal.aborted,false);
  for (const r of requests) r.resolve(r.path);
  await assert.rejects(second,{name:'AbortError'});
  assert.deepEqual(await Promise.all([positions,last]),['/api/positions?page=1','/api/orders?page=3']);
  vm.runInContext('navRequests.abortAll()',ctx);
  assert.equal(requests[3].signal.aborted,false);
});

test('all HTTP verbs share validation errors and JSON headers',async()=>{
  const ctx = appContext({fetch:async(path,options)=>{
    assert.equal(path,'/api/risk/1');
    assert.equal(options.method,'DELETE');
    assert.equal(options.body,'{}');
    assert.equal(options.headers['Content-Type'],'application/json');
    return json({error:'区间无效',period:2},false);
  }});
  await assert.rejects(ctx.requestJSON('risk/1','DELETE'),{message:'区间无效',period:2});
  ctx.fetch=async()=>({headers:{get:()=> 'text/html'}});
  await assert.rejects(ctx.api('runs'),/登录已过期/);
});

test('poll refresh preserves focus and open periods by row even when order changes',()=>{
  const ctx = appContext();
  let focused;
  const button = id=>({closest:()=>({dataset:{id}}),tagName:'BUTTON',dataset:{more:id},
    getAttribute:()=>null,focus:options=>{assert.equal(options.preventScroll,true);focused=id;}});
  const group = (id,open)=>({dataset:{periods:id},open});
  let groups = [group('A',true),group('B',false)];
  const old = button('A');
  ctx.document.activeElement=old;
  const container = {
    contains:el=>el===old,
    set innerHTML(html){groups=[group('B',true),group('A',false)];},
    querySelectorAll:selector=>selector.startsWith('details')?groups:[button('B'),button('A')]
  };
  ctx.replaceResults(container,'updated');
  assert.equal(focused,'A');
  assert.deepEqual(groups.map(g=>g.open),[false,true]);
  focused=null;
  ctx.document.activeElement=button('outside');
  ctx.replaceResults(container,'updated');
  assert.equal(focused,null);
});

test('rapid route changes keep only the latest page and reuse startup options once',async()=>{
  const requests=[];
  const ctx=appContext({location:{hash:'#factor'},fetch:(path,options)=>{
    return new Promise(resolve=>requests.push({path,options,resolve}));
  },factorPage:()=>ctx.api('factor/archive'),riskPage:()=>{ctx.$('page').textContent='risk';}});
  ctx.document.querySelectorAll=()=>[];
  ctx.window.scrollTo=()=>{};
  const first=ctx.navigate();
  assert.equal(requests[0].path,'/api/factor/archive');
  ctx.location.hash='#risk';
  await ctx.navigate();
  assert.equal(requests[0].options.signal.aborted,true);
  requests[0].resolve(json([]));
  await first;
  assert.equal(ctx.$('page').textContent,'risk');
  ctx.location.hash='#factor';
  const again=ctx.navigate();
  assert.equal(requests[1].path,'/api/options');
  requests[1].resolve(json({}));
  await new Promise(resolve=>setImmediate(resolve));
  requests[2].resolve(json([]));
  await again;
});

test('slow model polling coalesces overlapping ticks on the same page',async()=>{
  let reads=0,resolve;
  const ctx=appContext({opts:{models:{}},api:async()=>{
    reads++;
    return new Promise(done=>{resolve=done;});
  }});
  const get=ctx.document.getElementById;
  ctx.document.getElementById=id=>['gridFields','screenSource'].includes(id)?null:get(id);
  const first=ctx.refreshModels();
  await ctx.refreshModels();
  assert.equal(reads,1);
  resolve({models:{},warnings:[]});
  await first;
});

test('navigation keeps previous view visible without loading flash and only marks slow transitions', async()=>{
  const classes = new Set();
  const attrs = new Map();
  let pendingTimer = null;
  let cleared = 0;
  let resolveRuns;
  const ctx = appContext({
    location: {hash: '#home'},
    opts: {universes: {csi300: '沪深 300'}, models: {}, max_cases: 6},
    setTimeout: fn => { pendingTimer = fn; return 42; },
    clearTimeout: id => { if (id === 42) { cleared++; pendingTimer = null; } },
    api: path => path === 'runs' ? new Promise(r => { resolveRuns = r; }) : Promise.resolve({}),
  });
  ctx.document.body = {classList: {add: c => classes.add(c), remove: c => classes.delete(c)}};
  ctx.document.querySelectorAll = () => [];
  ctx.window.scrollTo = () => {};
  const pageNode = ctx.$('page');
  pageNode.innerHTML = '<section>existing-view</section>';
  pageNode.setAttribute = (k, v) => attrs.set(k, v);
  pageNode.removeAttribute = k => attrs.delete(k);

  // Fast transition resolves before timer fires: clears timer and never adds navigating class.
  let resolveFast;
  ctx.api = path => path === 'runs' ? new Promise(r => { resolveFast = r; }) : Promise.resolve({});
  const fastNav = ctx.navigate();
  assert.equal(pageNode.innerHTML, '<section>existing-view</section>');
  assert.equal(attrs.get('aria-busy'), 'true');
  assert.equal(classes.has('navigating'), false);
  assert.equal(typeof pendingTimer, 'function');
  resolveFast([]);
  await fastNav;
  assert.equal(cleared, 1);
  assert.equal(classes.has('navigating'), false);
  assert.equal(attrs.has('aria-busy'), false);

  // Slow transition exceeds 180ms threshold: activates navigating indicator without wiping existing view.
  pageNode.innerHTML = '<section>existing-view</section>';
  ctx.api = path => path === 'runs' ? new Promise(r => { resolveRuns = r; }) : Promise.resolve({});
  const slowNav = ctx.navigate();
  pendingTimer();
  assert.equal(classes.has('navigating'), true);
  assert.equal(pageNode.innerHTML, '<section>existing-view</section>');
  resolveRuns([]);
  await slowNav;
  assert.equal(attrs.has('aria-busy'), false);
  assert.equal(classes.has('navigating'), false);
});

test('routes needing both options and runs fetch them in parallel', async()=>{
  const started = [];
  const resolvers = new Map();
  const ctx = appContext({
    location: {hash: '#data'},
    opts: {universes: {csi300: '沪深 300'}, models: {}, max_cases: 6},
    qualityPage: () => { ctx.$('page').innerHTML = 'quality-ready'; },
    api: path => {
      started.push(path);
      return new Promise(resolve => resolvers.set(path, resolve));
    },
  });
  vm.runInContext("route='home';", ctx);
  ctx.document.querySelectorAll = () => [];
  ctx.window.scrollTo = () => {};

  const nav = ctx.navigate();
  assert.deepEqual(started, ['options', 'runs']);
  resolvers.get('options')({universes: {csi300: '沪深 300'}, models: {}, max_cases: 6});
  resolvers.get('runs')([]);
  await nav;
  assert.equal(ctx.$('page').innerHTML, 'quality-ready');
});

test('history deck paginates large lists to 50 items while searching across all runs', () => {
  const ctx = appContext({
    opts: {universes: {csi300: '沪深 300'}, models: {momentum: {title: '动量'}}, max_cases: 6},
    benchmarkName: () => '沪深 300',
    activeBenchmark: () => 'SH000300',
  });
  const makeRun = i => ({
    id: `backtest-20250101T120000${String(i).padStart(6, '0')}Z`,
    status: 'success',
    name: `动量策略 ${String(i).padStart(3, '0')}`,
    note: '',
    favorite: false,
    options: {actual_start: '2024-01-02', actual_end: '2024-12-31', benchmark: 'SH000300', cash: 1000000},
    cases: [{
      key: 'mom',
      status: 'success',
      config: {portfolio: {universe: 'csi300', interval: 20}, strategies: [{name: 'momentum'}]},
      metrics: {net_return: 0.1},
    }],
  });
  const allRuns = Array.from({length: 120}, (_, i) => makeRun(i));
  ctx.setRuns(allRuns);
  vm.runInContext("route='history';", ctx);
  ctx.window.history = {replaceState(){}};
  const listBox = ctx.$('list');
  listBox.innerHTML = '';
  listBox.contains = () => false;
  listBox.querySelector = () => null;
  ctx.$('search').value = '';
  ctx.$('favorites').checked = false;

  ctx.historyPage();
  const initialCards = (listBox.innerHTML.match(/data-run="/g) || []).length;
  assert.equal(initialCards, 50);
  assert.match(listBox.innerHTML, /已显示 50 \/ 120 条/);
  assert.match(listBox.innerHTML, /加载更多（\+50）/);

  // Searching finds item #115 even though it was beyond the initial 50-item page.
  ctx.$('search').value = '动量策略 115';
  ctx.$('search').oninput();
  const matchedCards = (listBox.innerHTML.match(/data-run="/g) || []).length;
  assert.equal(matchedCards, 1);
  assert.match(listBox.innerHTML, /动量策略 115/);
  assert.doesNotMatch(listBox.innerHTML, /deckPager/);
});

test('history deck preserves expanded pagination across _refresh() mutations and polls', () => {
  const ctx = appContext({
    opts: {universes: {csi300: '沪深 300'}, models: {momentum: {title: '动量'}}, max_cases: 6},
    benchmarkName: () => '沪深 300',
    activeBenchmark: () => 'SH000300',
  });
  const allRuns = Array.from({length: 120}, (_, i) => ({
    id: `backtest-20250101T120000${String(i).padStart(6, '0')}Z`,
    status: 'success',
    name: `策略 ${i}`,
    note: '',
    favorite: false,
    options: {actual_start: '2024-01-02', actual_end: '2024-12-31', benchmark: 'SH000300', cash: 1000000},
    cases: [{
      key: 'mom',
      status: 'success',
      config: {portfolio: {universe: 'csi300', interval: 20}, strategies: [{name: 'momentum'}]},
      metrics: {net_return: 0.1},
    }],
  }));
  ctx.setRuns(allRuns);
  vm.runInContext("route='history';", ctx);
  ctx.window.history = {replaceState(){}};
  const moreBtn = {};
  const deck = {insertAdjacentHTML(_pos, html){ listBox.innerHTML += html; }};
  const pagerStatus = {textContent: ''};
  const pager = {
    querySelector: sel => sel === '[data-deck-status]' ? pagerStatus : sel === '[data-deck-more]' ? moreBtn : null,
    remove(){},
  };
  const listBox = ctx.$('list');
  listBox.innerHTML = '';
  listBox.contains = () => false;
  listBox.querySelector = sel => sel === '[data-deck-more]' ? moreBtn : sel === '.deck' ? deck : sel === '.deckPager' ? pager : null;
  ctx.$('search').value = '';
  ctx.$('favorites').checked = false;

  ctx.historyPage();
  assert.equal((listBox.innerHTML.match(/data-run="/g) || []).length, 50);
  moreBtn.onclick();
  assert.equal((listBox.innerHTML.match(/data-run="/g) || []).length, 100);
  assert.equal(pagerStatus.textContent, '已显示 100 / 120 条');

  // Non-filter refresh (rename/favorite/delete/poll) must keep all 100 expanded cards visible.
  allRuns[75].favorite = true;
  listBox._refresh();
  assert.equal((listBox.innerHTML.match(/data-run="/g) || []).length, 100);
});

test('navigation error replaces torn-down previous page with retry view and leaks no model timer', async()=>{
  let intervals = 0, cleared = 0;
  const ctx = appContext({
    location: {hash: '#new/missing'},
    opts: {universes: {csi300: '沪深 300'}, models: {}, max_cases: 6},
    setInterval: () => ++intervals,
    clearInterval: () => { cleared++; },
    api: async () => [],
  });
  vm.runInContext("route='home';", ctx);
  ctx.document.querySelectorAll = () => [];
  ctx.window.scrollTo = () => {};
  ctx.$('page').innerHTML = '<section>old-page</section>';

  await assert.rejects(ctx.navigate(), /该实验已清理/);
  assert.equal(intervals, 0);
  assert.equal(cleared, 0);
  assert.match(ctx.$('page').innerHTML, /该实验已清理/);
  assert.match(ctx.$('page').innerHTML, /id="retryRoute"/);
});

test('merged classic scripts execute cleanly in strict mode matching workbench.js', async()=>{
  const root = new URL('../src/ashare_quant/web/static/', import.meta.url);
  const html = await readFile(new URL('index.html', root), 'utf8');
  const parts = [];
  for (const [, filename] of html.matchAll(/<script defer src="\/static\/([^"]+)"/g)) {
    const path = filename === 'report.js' ? '../../report.js' : filename;
    parts.push(await readFile(new URL(path, root), 'utf8'));
  }
  const bundle = "'use strict';\n" + parts.join('\n;\n') + '\n;globalThis.__strictCheck=(function(){return this===undefined;})();';
  const node = {addEventListener(){}, querySelectorAll: () => []};
  const document = {getElementById: id => id === 'series' ? null : node, addEventListener(){}};
  const ctx = vm.createContext({document, window: node});
  vm.runInContext(bundle, ctx, {filename: 'workbench.js'});
  assert.equal(ctx.__strictCheck, true);
  assert.equal(typeof ctx.plot, 'function');
  assert.equal(typeof ctx.navigate, 'function');
});

test('a retained page cannot fire actions or require HTML serialization while a new route loads', async()=>{
  const pending=[];
  const ctx=appContext({renderRoute:()=>new Promise(resolve=>pending.push(resolve))});
  const page=ctx.$('page');
  const old={parentNode:page};
  page.children=[old];
  page.firstChild=old;
  Object.defineProperty(page,'innerHTML',{get(){throw Error('serialized old DOM');}});
  const earlier=ctx.navigate();
  assert.equal(old.inert,true);
  const later=ctx.navigate();
  pending[0]();
  await earlier;
  assert.equal(old.inert,true);
  pending[1]();
  await later;
  assert.equal(old.inert,false);
});

test('initial options and jobs overlap, and a jobs error still allows the first render', async()=>{
  let resolveOptions, rejectJobs, renders=0;
  const ctx=appContext({
    api:()=>new Promise(resolve=>{resolveOptions=resolve;}),
    poll:()=>new Promise((_,reject)=>{rejectJobs=reject;}),
    navigate:async()=>{renders++;},
  });
  const ready=ctx.listeners.DOMContentLoaded();
  assert.equal(typeof rejectJobs,'function');
  rejectJobs(Error('offline'));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(renders,0);
  resolveOptions({snapshot:'new'});
  await ready;
  assert.equal(renders,1);
  assert.match(ctx.$('health').textContent,/暂不可用/);
  assert.equal(vm.runInContext('opts.snapshot',ctx),'new');
});
