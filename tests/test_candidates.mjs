// Exercise the admission dialog with the same browser globals as the application.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('../src/ashare_quant/web/static/candidates.js', import.meta.url));
const {openAdmitDialog} = await import('data:text/javascript;base64,' + source.toString('base64'));

async function setup(windows, preferredJob) {
  const nodes = {}, requests = [];
  const dialog = {
    setAttribute() {}, remove() {},
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose(); },
    querySelector(sel) {
      if (sel.startsWith('#') && !this.innerHTML.includes('id="' + sel.slice(1) + '"')) return null;
      return nodes[sel] ??= {value: ''};
    },
  };
  const cand = {
    id: 1, title: '均线', expression: 'Mean($close, 60)',
    spec: {parameters: {lookback: {title: '天数', default: 60}}},
    passed_variants: windows.map(n => ({
      job: 'job' + n, label: '筛选', expression: 'Mean($close, ' + n + ')', params: {lookback: n},
    })),
  };
  Object.assign(globalThis, {
    document: {createElement: () => dialog, body: {append() {}}},
    esc: String, notice() {}, opts: {}, labState: {},
    option(key, label, selected) {
      if (key === selected) nodes['#admitJob'] = {value: key};
      return label;
    },
    api: async path => path === 'options' ? {} : cand,
    factorApi: async (path, method, body) => {
      requests.push({path, method, body});
      return {title: cand.title, factor_key: 'custom_1'};
    },
  });
  await openAdmitDialog({id: 1}, null, preferredJob);
  return {nodes, requests, submit: () => nodes.form.onsubmit({preventDefault() {}})};
}

test('admitting from an older report preselects its passing parameters', async () => {
  const {nodes, requests, submit} = await setup([5, 4], 'job4');
  assert.equal(nodes['#admitExpression'].textContent, 'Mean($close, 4)');
  assert.equal(nodes['#admitParams'].textContent, '天数 = 4');
  await submit();
  assert.equal(requests[0].path, 'factor/candidates/1/admit');
  assert.equal(requests[0].body.screen_job, 'job4');
  assert.equal(requests[0].body.force, false);
});

test('changing the selected run updates both preview and admission', async () => {
  const {nodes, requests, submit} = await setup([5, 4]);
  assert.equal(nodes['#admitJob'].value, 'job5');
  nodes['#admitJob'].value = 'job4';
  nodes['#admitJob'].onchange();
  assert.equal(nodes['#admitExpression'].textContent, 'Mean($close, 4)');
  assert.equal(nodes['#admitParams'].textContent, '天数 = 4');
  await submit();
  assert.equal(requests[0].body.screen_job, 'job4');
});

test('without a passed run admission requires explicit confirmation', async () => {
  const {nodes, requests, submit} = await setup([]);
  assert.equal(nodes['#admitParams'].textContent, '天数 = 60');
  await submit();
  assert.equal(requests.length, 0);
  nodes['#admitForce'].checked = true;
  nodes['#admitForce'].onchange();
  await submit();
  assert.equal(requests[0].body.force, true);
  assert.ok(!('screen_job' in requests[0].body));
});
