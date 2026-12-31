'use strict';

// Only the selected index code belongs to the tab. Prices always come from the active market.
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
    <small id="benchmarkSource" hidden></small>
    <div id="relative" aria-live="polite"></div>
    <p id="benchmarkError" class="error" role="alert" hidden></p>
  </div>`;
}
function relativeMetrics(metrics,view,period=1){
  const value=view?.returns[period-1]??null;
  const excess=value==null||metrics.net_return==null?null:metrics.net_return-value;
  return {...metrics,benchmark_return:value,excess_return:excess};
}
function sameDates(a,b){
  return a.length===b.length&&a.every((v,i)=>v===b[i]);
}

// Share requests within a single render only. A later selection may see updated quotes.
async function loadBenchmarks(targets,codes=targets.map(t=>activeBenchmark(t.run))){
  const requests=new Map();
  try{
    const views=await Promise.all(targets.map(({run,period},i)=>{
      const url='runs/'+run.id+'/benchmark?code='+codes[i]+(period?'&period='+period:'');
      if(!requests.has(url))requests.set(url,api(url));
      return requests.get(url);
    }));
    if(new Set(views.map(v=>v.snapshot)).size>1)throw Error('行情版本已更新，请刷新后重试。');
    return {codes,views};
  }catch(e){
    return {codes,error:e.message};
  }
}

async function bindBenchmarks(targets,render,initial){
  const selector=$('benchmark'), error=$('benchmarkError'), current=version;
  let shown;
  function apply({codes,views,error:message}){
    if(current!==version||!selector.isConnected)return;
    selector.disabled=false;
    if(views&&targets.some(({dates},i)=>dates&&!sameDates(views[i].dates,dates))){
      message='基准与账户交易日不一致。';
    }
    error.hidden=!message;
    if(message){
      error.textContent=message+(shown?' 已保留上次显示。':' 暂无基准数据，请更换基准。');
      if(shown){
        selector.value=new Set(shown).size===1?shown[0]:'';
        return;
      }
      views=targets.map(()=>null);
    }else{
      shown=codes;
      targets.forEach(({run},i)=>{
        selectedBenchmarks.set(run.id,codes[i]);
        try{
          if(codes[i]===originalBenchmark(run))sessionStorage.removeItem('benchmark/'+run.id);
          else sessionStorage.setItem('benchmark/'+run.id,codes[i]);
        }catch{}
      });
    }
    const source=$('benchmarkSource');
    source.hidden=!views[0];
    source.textContent=views[0]?'基准行情 '+views[0].snapshot:'';
    const mixed=new Set(codes).size>1;
    selector.innerHTML=(mixed?'<option value="" disabled>各自基准</option>':'')+choices(opts.benchmarks);
    selector.value=mixed?'':codes[0];
    render(views,codes);
  }
  selector.onchange=async()=>{
    error.hidden=true;
    selector.disabled=true;
    apply(await loadBenchmarks(targets,targets.map(()=>selector.value)));
  };
  apply(initial??await loadBenchmarks(targets));
}
