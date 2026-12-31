// Exercise the admission dialog with the same browser globals as the application.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('../src/ashare_quant/web/static/candidates.js', import.meta.url));
const {openAdmitDialog, openTrackingDialog} = await import('data:text/javascript;base64,' + source.toString('base64'));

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
    requestJSON: async (path, method, body) => {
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

test('tracking requires a fresh confirmation and submits the selected screen without strategy overrides', async () => {
  const requests = [];
  const values = {job:0, account:'模拟账户', start:'2025-03-05', window:20, excess:5, drawdown:10, execution:1000, fees:10};
  const fields = Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value:String(value)}]));
  Object.assign(fields, {auto:{checked:false}, confirm:{checked:false}});
  const nodes = {form:{elements:fields}};
  const dialog = {
    setAttribute() {}, remove() {}, showModal(){this.open=true;}, close(){this.open=false;},
    querySelector(sel){return nodes[sel] ??= {};},
  };
  const runs = ['a','b'].map(job => ({
    job, expression:'$close', windows:[{actual_end:'2025-03-01'}], job_status:'success', status:'passed',
    template:{case:{portfolio:{universe:'csi300',exposure:1,interval:20}},count:5,trading:{open_cost:0.0003,slippage_bps:5},benchmark:'SH000300'},
  }));
  Object.assign(globalThis, {
    document:{createElement:()=>dialog,body:{append(){}}}, location:{}, fmt:String, money:String,
    num:String, esc:String, riskSummaryText:String, opts:{snapshot:'stale',last:'2025-03-04'},
    costNames:{open_cost:'买入费率',slippage_bps:'滑点（基点）'},
    api:async (path,body)=>{
      if (path === 'options') return {snapshot:'s',last:'2025-03-05',universes:{},benchmarks:{}};
      if (!body) return {factor_exists:true, factor_key:'custom_1', title:'均线', expression:'$close', runs};
      requests.push({path,body});
      return {id:9};
    },
  });
  await openTrackingDialog(3);
  assert.match(dialog.innerHTML,/max="2025-03-05" value="2025-03-05"/);
  assert.match(nodes['#trackingPreview'].innerHTML,/csi300 · 5 只/);
  assert.match(nodes['#trackingPreview'].innerHTML,/买入费率 0.0003 · 滑点（基点） 5/);
  fields.confirm.checked = true;
  fields.job.value = '1';
  fields.job.onchange();
  await nodes.form.onsubmit({preventDefault(){}});
  assert.equal(requests.length,0);
  fields.confirm.checked = true;
  const submission = nodes.form.onsubmit({preventDefault(){}});
  assert.equal(nodes['button[type=button]'].disabled,true);
  let prevented = false;
  dialog.oncancel({preventDefault(){prevented=true;}});
  assert.ok(prevented);
  await submission;
  assert.deepEqual(requests,[{path:'factor/candidates/3/track',body:{
    name:'模拟账户',start:'2025-03-05',screen_job:'b',factor_key:'custom_1',confirm:true,auto:false,snapshot:'s',
    rules:{window:20,excess:0.05,drawdown:0.1,execution:1000,fees:10},
  }}]);
  assert.equal(location.hash,'paper/9');
});
