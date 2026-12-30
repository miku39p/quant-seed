'use strict';

// Selections belong to the tab. Archived metrics remain available without a snapshot.
const originalBenchmark=r=>r.options.benchmark??opts.default_benchmark;
const selectedBenchmarks=new Map();
function activeBenchmark(r){
  if(selectedBenchmarks.has(r.id))return selectedBenchmarks.get(r.id);
  let code;
  try{code=sessionStorage.getItem('benchmark/'+r.id);}catch{}
  return Object.hasOwn(opts.benchmarks,code)?code:originalBenchmark(r);
}
const benchmarkName=code=>opts.benchmarks[code??opts.default_benchmark]??code;
function reportURL(r,key='',download=false){
  const file=key?'cases/'+encodeURIComponent(key)+'/report.html':'comparison.html';
  const params=new URLSearchParams();
  const code=activeBenchmark(r);
  if(code!==originalBenchmark(r))params.set('benchmark',code);
  if(download)params.set('download','1');
  const query=params.toString();
  return '/reports/'+encodeURIComponent(r.id)+'/'+file+(query?'?'+query:'');
}
function benchmarkPicker(){
  return `<div class="benchmarkBar">
    <label>对比基准<select id="benchmark" disabled>${choices(opts.benchmarks,opts.default_benchmark)}</select></label>
    <div id="relative" aria-live="polite"></div>
    <p id="benchmarkError" class="error" role="alert" hidden></p>
  </div>`;
}
function relativeMetrics(metrics,view,period=1){
  if(!view||metrics.net_return==null)return metrics;
  const value=view.returns[period-1];
  return {...metrics,benchmark_return:value,excess_return:metrics.net_return-value};
}
function sameDates(a,b){
  return a.length===b.length&&a.every((v,i)=>v===b[i]);
}

// Fetch one summary per run, or one curve per distinct visible period.
// Only apply a change once every displayed account has passed validation.
async function bindBenchmarks(targets,render){
  const selector=$('benchmark'), error=$('benchmarkError'), current=version;
  const valid=()=>current===version&&selector.isConnected;
  const archived=targets.map(t=>originalBenchmark(t.run));
  const stored=targets.map(t=>activeBenchmark(t.run));
  let codes=archived;
  function show(codes,views){
    const mixed=new Set(codes).size>1;
    selector.innerHTML=(mixed?'<option value="" disabled>各自基准</option>':'')+choices(opts.benchmarks);
    selector.value=mixed?'':codes[0];
    selector.disabled=false;
    render(views,codes);
  }
  async function change(next,initial=false){
    error.hidden=true;
    selector.disabled=true;
    const requests=new Map();
    let views;
    try{
      views=await Promise.all(targets.map(async({run,period,dates},i)=>{
        if(next[i]===archived[i])return null;
        const url='runs/'+run.id+'/benchmark?code='+next[i]+(dates?'&period='+(period||1):'');
        if(!requests.has(url))requests.set(url,api(url));
        const view=await requests.get(url);
        if(dates&&!sameDates(view.dates,dates))throw Error('基准与账户交易日不一致');
        return view;
      }));
    }catch(e){
      if(!valid())return;
      error.hidden=false;
      error.textContent=e.message+(initial?' 已恢复归档基准。':' 已保留原基准。');
      if(!initial){
        selector.value=new Set(codes).size===1?codes[0]:'';
        selector.disabled=false;
        return;
      }
      next=archived;
      views=targets.map(()=>null);
    }
    if(!valid())return;
    codes=next;
    targets.forEach(({run},i)=>{
      selectedBenchmarks.set(run.id,codes[i]);
      try{
        if(codes[i]===archived[i])sessionStorage.removeItem('benchmark/'+run.id);
        else sessionStorage.setItem('benchmark/'+run.id,codes[i]);
      }catch{}
    });
    show(codes,views);
  }
  selector.onchange=()=>change(targets.map(()=>selector.value));
  return change(stored,true);
}
