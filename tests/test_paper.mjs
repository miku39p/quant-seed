// Exercise the paper page's actual rendering and date handler without a DOM dependency.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../src/ashare_quant/web/static/paper.js', import.meta.url), 'utf8');

test('alert date opens visible daily fills, fees, actions and risk events under the frozen title', async () => {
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
  const ctx = vm.createContext({page, $, version:1, dispose:null, api:async path=>responses[path],
    opts:{models:{custom_1:{title:'已改名'}},universes:{}}, window:{addEventListener:noop},
    esc:String, pct:String, money:String, num:String, choices:noop, riskSummaryText:noop, colored:noop,
    benchmarkName:String, mountChart:noop, MutationObserver:class{observe(){}}, Event, clearTimeout,
    notice:assert.fail});
  vm.runInContext(source,ctx);
  await ctx.paperPage(1,'1');
  await new Promise(resolve=>setImmediate(resolve));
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
