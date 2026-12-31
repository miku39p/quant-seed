import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=readFileSync(new URL('../src/ashare_quant/web/static/benchmark.js',import.meta.url),'utf8');
function page(api){
  const nodes={benchmark:{isConnected:true},benchmarkError:{},benchmarkSource:{}};
  const ctx=vm.createContext({version:1,api,$:id=>nodes[id],choices:()=>'',opts:{
    default_benchmark:'SH000300',benchmarks:{SH000300:'沪深 300',SH000905:'中证 500'}
  }});
  vm.runInContext(source,ctx);
  const run={id:'test',options:{benchmark:'SH000300'}};
  const target={run,period:1,dates:['2025-01-02']};
  return {...ctx,...nodes,target};
}

test('original, alternate and original again each use fresh prices, shared across cases',async()=>{
  const requests=[];
  const p=page(async url=>{
    requests.push(url);
    return {dates:['2025-01-02'],returns:[requests.length/10],nav:[1+requests.length/10]};
  });
  const returns=[];
  await p.bindBenchmarks([p.target,p.target],([a,b])=>{
    assert.equal(a,b);
    returns.push(p.relativeMetrics({net_return:.1,benchmark_return:-1},a).benchmark_return);
  });
  for(const code of ['SH000905','SH000300']){
    p.benchmark.value=code;
    await p.benchmark.onchange();
  }
  assert.deepEqual(returns,[.1,.2,.3]);
  assert.deepEqual(requests,['SH000300','SH000905','SH000300'].map(code=>'runs/test/benchmark?code='+code+'&period=1'));
});

test('missing quotes leave strategy data intact, no archived returns or zero-filled chart',async()=>{
  let valid=false;
  const p=page(async()=>{
    if(!valid)throw Error('首次缺失于 2026-07-07');
    return {dates:p.target.dates,returns:[.15],nav:[1.15]};
  });
  let metrics;
  await p.bindBenchmarks([p.target],([view])=>{
    metrics=p.relativeMetrics({net_return:.25,benchmark_return:.4,excess_return:-.15},view);
  });
  assert.equal(metrics.net_return,.25);
  assert.equal(metrics.benchmark_return,null);
  assert.equal(metrics.excess_return,null);
  assert.match(p.benchmarkError.textContent,/2026-07-07/);
  assert.equal(p.benchmark.disabled,false);
  valid=true;
  p.benchmark.value='SH000905';
  await p.benchmark.onchange();
  assert.equal(metrics.benchmark_return,.15);
  valid=false;
  p.benchmark.value='SH000300';
  await p.benchmark.onchange();
  assert.equal(p.benchmark.value,'SH000905');
  assert.equal(metrics.benchmark_return,.15);
});

test('a snapshot change during comparison cannot mix index versions',async()=>{
  let snapshot=0;
  const p=page(async()=>({snapshot:++snapshot,returns:[1]}));
  const result=await p.loadBenchmarks([p.target,{run:{...p.target.run,id:'other'}}]);
  assert.match(result.error,/行情版本/);
  assert.equal(result.views,undefined);
});
