// Run with node --test tests/test_regimes.mjs. Use the browser module without a DOM dependency.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('../src/ashare_quant/web/static/regimes.js', import.meta.url));
const {renderRegimes} = await import('data:text/javascript;base64,' + source.toString('base64'));

async function setup() {
  const nodes = {};
  const pending = [];
  const rules = [1, 2].map(id => ({id, name: '规则' + id, config: {ma_window: id * 10}}));
  const responses = {
    'regimes/rules': {rules, benchmarks: {}, default_config: {}, max_factors: 5, max_backtests: 5},
    'factor/catalog': {signals: {momentum: {}}},
    runs: [{id: 'run', cases: [{key: 'lv', status: 'success'}]}],
  };
  Object.assign(globalThis, {
    opts: {}, version: 1, dispose: null, factorFilter: {tab: 'regimes'},
    esc: String, option: () => '', choices: () => '', notice: () => {},
    $: id => nodes[id] ??= {value: '', innerHTML: '', disabled: false},
    api: (path, body) => responses[path] ?? new Promise((resolve, reject) => {
      pending.push({path, body, resolve, reject});
    }),
  });
  await renderRegimes(1, {isConnected: true});
  $('regimeFactorPicks').querySelectorAll = () => [{dataset: {regimeFactor: 'momentum'}}];
  $('regimeBtPicks').querySelectorAll = () => [{dataset: {regimeBt: 'run|lv'}}];
  return pending;
}

function selectRule(id) {
  $('regimeRuleSelect').value = String(id);
  $('regimeRuleSelect').onchange();
}

test('a late response cannot overwrite results for a different rule', async () => {
  const pending = await setup();
  selectRule(1);
  const old = $('runRegimeFactors').onclick();
  selectRule(2);
  assert.equal($('runRegimeFactors').disabled, false);
  const next = $('runRegimeFactors').onclick();
  assert.deepEqual(pending.map(p => p.body.rule_id), [1, 2]);
  const result = label => ({order: [], factors: [{factor: {label}, overall: {}}]});
  pending[1].resolve(result('新结果'));
  await next;
  pending[0].resolve(result('旧结果'));
  await old;
  assert.match($('regimeFactorOut').innerHTML, /新结果/);
  assert.doesNotMatch($('regimeFactorOut').innerHTML, /旧结果/);
  selectRule(1);
  assert.equal($('regimeFactorOut').innerHTML, '');
});

test('changing the benchmark invalidates all requests, including stale errors', async () => {
  const pending = await setup();
  const buttons = ['runRegimeClassify', 'runRegimeFactors', 'runRegimeBacktests'].map($);
  const calls = buttons.map(button => button.onclick());
  $('regimeBench').value = 'SH000905';
  $('regimeBench').onchange();
  const retry = buttons[0].onclick();
  for (const request of pending.slice(0, 3)) request.reject(Error('过期请求'));
  await Promise.all(calls);
  for (const prefix of ['Classify', 'Factor', 'Bt']) {
    assert.equal($('regime' + prefix + 'Error').textContent, '');
  }
  assert.equal(buttons[0].disabled, true);
  pending[3].reject(Error('当前请求'));
  await retry;
  assert.equal($('regimeClassifyError').textContent, '当前请求');
  assert.equal(buttons[0].disabled, false);
});

test('independent backtest cards keep their period labels and ignore factor-only inputs', async () => {
  const pending = await setup();
  const call = $('runRegimeBacktests').onclick();
  const cases = [1, 2].map(period => ({period, case_key: 'lv', strategies: [], overall: {}}));
  pending[0].resolve({order: [], cases});
  await call;
  $('regimeHorizon').onchange();
  $('regimeStart').oninput();
  assert.match($('regimeBtOut').innerHTML, /第 1 段.*第 2 段/s);
  $('regimeBtPicks').onchange();
  assert.equal($('regimeBtOut').innerHTML, '');
});
