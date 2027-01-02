// Exercise the paper page's actual rendering and date handler without a DOM dependency.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../src/ashare_quant/web/static/paper.js', import.meta.url), 'utf8');
const attribution = await readFile(new URL('../src/ashare_quant/web/static/attribution.js', import.meta.url), 'utf8');

function setup() {
  const trade = '2025-02-06', latest = '2025-02-07';
  const spec = {portfolio:{universe:'csi300', exposure:1, interval:2}, trading:{}, source:{},
    strategies:[{name:'custom_1', count:1}], definitions:{custom_1:{title:'锁定名称'}}};
  const monitor = {rules:{window:1}, observations:[], pending:1,
    alerts:[{id:1, metric:'fees', category:'execution', day:trade}]};
  const account = {id:1, day:latest, benchmark:'SH000300', upcoming:[], spec};
  const curve = [trade, latest].map(day => ({day, nav:1, benchmark_nav:1}));
  const book = {positions:{}, actions:[], orders:[]};
  const responses = {
    paper:{accounts:[account], tracks:[], benchmarks:{}, latest}, risk:{},
    'paper/accounts/1/history':{curve, stats:{}},
    'paper/accounts/1':{bindings:[{spec}], logs:[], monitor},
    ['paper/accounts/1/session?day='+latest]:{book},
    ['paper/accounts/1/session?day='+trade]:{book:{...book,
      orders:[{instrument:'SH600006',side:'BUY',requested_shares:900,filled_shares:900,
        value:14076,price_cny:15.64,cost:7.04,reason:'filled'}],
      actions:[{instrument:'SH600001',dividend_cash:10}],risk_events:[{rule_label:'个股止损'}]}},
  };
  const nodes = {};
  const noop = () => {};
  const $ = id => nodes[id] ??= {innerHTML:'', value:'1', querySelector:()=>null, querySelectorAll:()=>[],
    replaceChildren(){this.innerHTML='';}, addEventListener:noop, setAttribute:noop,
    dispatchEvent:noop, scrollIntoView:noop};
  const tabs = ['daily','logs'].map(view=>({dataset:{view},setAttribute:noop,click(){this.onclick();}}));
  $('accountTabs').querySelectorAll = () => tabs;
  $('accountTabs').querySelector = () => tabs[0];
  const page = {};
  let tick;
  const ctx = vm.createContext({page, $, version:1, dispose:null, api:async path=>responses[path],
    document:{hidden:false}, setInterval:fn=>{tick=fn;}, clearInterval:noop, riskSelectHtml:noop,
    opts:{models:{custom_1:{title:'已改名'}},universes:{}}, window:{addEventListener:noop},
    esc:String, pct:String, money:String, num:String, choices:noop, riskSummaryText:noop, colored:noop,
    benchmarkName:String, mountChart:noop, MutationObserver:class{observe(){}}, Event, clearTimeout,
    notice:assert.fail});
  vm.runInContext(attribution,ctx);
  vm.runInContext(source,ctx);
  const open = async (mode='1', focus) => {
    await ctx.paperPage(1,mode,focus);
    await new Promise(resolve=>setImmediate(resolve));
  };
  return {open, page, $, tabs, trade, account, monitor, responses, poll:()=>tick(), ctx};
}

test('opening a paper account starts all first-paint reads before any resolves', async () => {
  const {ctx, open, responses, page} = setup();
  const pending = new Map();
  ctx.api = path => new Promise(resolve => pending.set(path, resolve));
  const opening = open();
  assert.deepEqual([...pending.keys()].sort(), ['paper', 'paper/accounts/1', 'paper/accounts/1/history', 'risk']);
  ctx.api = async path => responses[path];
  for (const [path, resolve] of [...pending].reverse()) resolve(responses[path]);
  await opening;
  assert.match(page.innerHTML, /id="paperMetrics"/);
});

test('the paper account list needs only the overview', async () => {
  const {ctx, open, responses} = setup();
  const calls = [];
  ctx.api = async path => { calls.push(path); return responses[path]; };
  await open('');
  assert.deepEqual(calls, ['paper']);
});

test('a missing alert shows a notice and leaves the account usable', async () => {
  const {open,ctx,$}=setup();
  let message;
  ctx.notice=value=>{message=value;};
  ctx.$=id=>id==='alert-999'?null:$(id);
  await open('1','alert-999');
  assert.match(message,/预警已不存在/);
  assert.match($('strategyMonitor').innerHTML,/id="alert-1"/);
});

test('a dashboard link expands and locates an alert even after review', async () => {
  const {open, $, monitor} = setup();
  monitor.pending = 0;
  monitor.alerts[0].reviewed = '2025-02-08';
  const details = {open:false};
  let focused, scrolled;
  Object.assign($('alert-1'), {
    closest: () => details,
    classList:{add: name=>{focused=name;}},
    scrollIntoView: options=>{scrolled=options.block;}
  });
  await open('1', 'alert-1');
  assert.match($('strategyMonitor').innerHTML,/id="alert-1"/);
  assert.ok(details.open);
  assert.equal(focused,'focusedAlert');
  assert.equal(scrolled,'center');
});

test('alert date opens visible daily fills, fees, actions and risk events under the frozen title', async () => {
  const {open, page, $, tabs, trade} = setup();
  await open();
  assert.match(page.innerHTML,/锁定名称/);
  assert.doesNotMatch(page.innerHTML,/已改名/);
  assert.match(page.innerHTML,/<div id="orders">/);
  assert.match($('orders').innerHTML,/当日没有委托/);
  tabs[1].click();
  assert.ok($('daily').hidden);
  $('strategyMonitor').onclick({target:{closest:()=>({dataset:{settlement:trade}})}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal($('dayLabel').textContent,trade);
  assert.equal($('daily').hidden,false);
  assert.ok(!$('orders').hidden);
  const html = $('orders').innerHTML;
  for(const [label,value] of Object.entries({'委托股数':900,'成交股数':900,'成交价':15.64,'成交金额':14076,'费用':7.04})){
    assert.ok(html.includes(`data-label="${label}">${value}</td>`), label);
  }
  assert.match(html,/推算的分红送转/);
  assert.match(html,/风控触发记录.*个股止损/s);
});

test('new ordinary account previews the selected track’s frozen title and parameter labels', async () => {
  const {open, $, responses, trade} = setup();
  const track = {id:1, start:trade, universe:'csi300', interval:2, exposure:1,
    strategies:[{name:'custom_1', count:1, params:{lookback:5}}],
    definitions:{custom_1:{title:'原始名称',parameters:{lookback:{title:'观察天数'}}}}};
  responses.paper.tracks = [track, {...track, id:2, definitions:null,
    allocation:{method:'minimum_variance', window:60, strength:80},
    strategies:[{...track.strategies[0], weight:.6}, {name:'momentum', count:2, weight:.4}]}];
  const select = {value:'1'};
  $('paperCreate').elements = {track_id:select, day:{value:trade}};
  const preview = {wait_days:0, first_signal:trade, first_execution:'2025-02-07'};
  for (const {id} of responses.paper.tracks) responses[`paper/preview?track_id=${id}&start=${trade}`] = preview;
  await open('new');
  assert.match($('paperTrackSummary').innerHTML, /原始名称 · 选 1 只 · 观察天数 5/);
  assert.doesNotMatch($('paperTrackSummary').innerHTML, /基础权重/);
  select.value = '2';
  await select.onchange();
  assert.ok($('paperTrackSummary').innerHTML.includes('<div>最小方差 · 回看 60 日 · 动态占比 80% · 基础权重</div><div>已改名'));
});

test('automatic catch-up skips focused reviews and restores drafts by alert ID after redraw', async () => {
  const {open, $, account, monitor, poll} = setup();
  Object.assign(account, {auto:true, remaining:2});
  $('paperProgress').hidden = $('analysis').hidden = true;
  const panel = $('strategyMonitor');
  let focused = false, forms = [];
  panel.querySelector = selector => focused && selector.includes(':focus') ? forms[0].elements.conclusion : null;
  panel.querySelectorAll = selector => selector === 'form[data-review]' ? forms : [];
  // Replacing innerHTML discards the old inputs, just as in the browser.
  Object.defineProperty(panel, 'innerHTML', {set(html) {
    forms = [...html.matchAll(/data-review="(\d+)"/g)].map(([,review]) =>
      ({dataset:{review}, elements:{conclusion:{value:''}}}));
  }});
  await open();
  const initial = forms[0];
  initial.elements.conclusion.value = '复核草稿';
  focused = true;
  await poll();
  assert.equal(forms[0], initial);
  focused = false;
  monitor.alerts.unshift({...monitor.alerts[0], id:2});
  monitor.pending++;
  await poll();
  assert.notEqual(forms[1], initial);
  assert.deepEqual(forms.map(f=>[f.dataset.review,f.elements.conclusion.value]), [['2',''],['1','复核草稿']]);
  assert.equal($('paperProgress').hidden,true);
});

test('catch-up preserves the displayed benchmark when the account history refreshes',async()=>{
  const {open,$,account,responses,ctx,poll}=setup();
  Object.assign(account,{auto:true,remaining:1});
  const chart=[];
  ctx.mountChart=data=>{chart.push(data);return ()=>{};};
  responses['paper/accounts/1/history?benchmark=SH000905']={curve:[
    {day:'2025-02-06',benchmark_nav:1},{day:'2025-02-07',benchmark_nav:1.05}
  ]};
  await open();
  $('benchmark').value='SH000905';
  await $('benchmark').onchange({target:$('benchmark')});
  $('paperProgress').hidden=true;
  await poll();
  assert.equal(chart.length,3);
  assert.equal(chart.at(-1).lines[1].name,'SH000905');
  assert.equal(chart.at(-1).lines[1].nav.at(-1),1.05);
});

test('combination monitoring shows its own report and every frozen definition',async()=>{
  const {open,page,$,responses}=setup();
  const spec=responses['paper/accounts/1'].bindings[0].spec;
  spec.source={kind:'combination',label:'自动组合',holdout:true,snapshot:'s'};
  spec.strategies[0].weight=.5;
  spec.strategies.push({name:'custom_2',weight:.5,count:2});
  spec.definitions.custom_2={title:'第二个锁定名称',expression:'Mean($close, 5)'};
  responses['paper/accounts/1'].monitor.job='mix';
  await open();
  assert.match(page.innerHTML,/#combinations\/mix/);
  assert.match($('strategyMonitor').innerHTML,/第二个锁定名称/);
  assert.doesNotMatch($('strategyMonitor').innerHTML,/#factor\/candidates\/0/);
});
