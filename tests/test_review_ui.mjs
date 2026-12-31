import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import {appContext} from './support/app.mjs';

const read = name=>readFile(new URL('../src/ashare_quant/web/static/'+name+'.js',import.meta.url),'utf8');

test('signals tolerate missing prices and the clipboard receives separate lines',async()=>{
  const nodes={};
  let copied;
  const ctx=vm.createContext({$:id=>nodes[id]??={},esc:String,num:String,setTimeout(){},
    navigator:{clipboard:{writeText:text=>{copied=text;}}}});
  vm.runInContext(await read('signals'),ctx);
  const row={rank:1,instrument:'A',target_weight:1,status:'缺失',reference_price:null};
  ctx.renderPureSignalResult({coverage:{},summary:{selected_count:1},targets:[row],
    candidates:[{...row,instrument:'B'}],strategies:[]},'测试');
  await nodes.sigCopyBtn.onclick();
  assert.match(copied,/\n#1 A  参考价 —/);
  assert.match(nodes.sigResult.innerHTML,/<b>B<\/b><\/td><td>—/);
});

test('archive checkboxes reach the delegated handler',async()=>{
  const ctx=vm.createContext({});
  vm.runInContext(await read('management'),ctx);
  const checked={checked:true}, container={contains:element=>element===checked};
  let target;
  ctx.managementDelegate(container,(_,input)=>target=input);
  container.onclick({target:{closest:selector=>selector.includes('input')?checked:null}});
  assert.equal(target,checked);
});

test('lab parameters are scoped to their card and blank bounds stay absent',async()=>{
  const params={lookback:{default:5,minimum:1,maximum:20}};
  const fields={title:'回看',desc:'',type:'integer',default:'7',min:'',max:''};
  const card={querySelector:selector=>({value:fields[selector.slice(16,-1)]})};
  const input={dataset:{labParamName:'lookback'},closest:()=>card};
  const ctx=vm.createContext({$:()=>null,params,notice(){},document:{querySelectorAll:()=>[input]}});
  vm.runInContext(await read('factor-charts'),ctx);
  vm.runInContext(await read('factor-lab'),ctx);
  vm.runInContext(await read('factor'),ctx);
  vm.runInContext("labState.draft={tree:{kind:'param',name:'lookback'},parameters:params}",ctx);
  const draft=ctx.labCollectDraft();
  assert.equal(params.lookback.default,7);
  assert.ok(!('minimum' in params.lookback) && !('maximum' in params.lookback));
  ctx.labRenameParam(draft,'lookback','bad"key');
  assert.equal(draft.tree.name,'lookback');
  ctx.labRenameParam(draft,'lookback','constructor');
  assert.equal(params.constructor.default,7);
});

test('startup loads options before polling and rendering the initial route',async()=>{
  const calls=[];
  const ctx=appContext({
    api:async path=>{calls.push(path);return {snapshot:'today'};},
    poll:async()=>calls.push('poll'),
    navigate:async()=>calls.push('navigate')
  });
  assert.deepEqual(calls,[]);
  await ctx.listeners.DOMContentLoaded();
  assert.deepEqual(calls,['options','poll','navigate']);
  assert.equal(vm.runInContext('opts.snapshot',ctx),'today');
  assert.equal(typeof ctx.listeners.visibilitychange,'function');
});
