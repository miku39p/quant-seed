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
