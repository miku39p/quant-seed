'use strict';

function batchValue(config,key){
  if(key==='interval')return config.portfolio.interval;
  const [i,,param]=key.split('.');
  return param===undefined?config.strategies[i].count:config.strategies[i].params[param];
}
function batchStats(parts){
  if(parts.some(p=>p.status!=='success'))return null;
  const metrics=parts.map(p=>p.metrics);
  const hasBenchmark=metrics.every(m=>m.excess_return!=null);
  const avg=k=>metrics.reduce((s,m)=>s+m[k],0)/metrics.length;
  return {
    wins:hasBenchmark?metrics.filter(m=>m.excess_return>0).length:null,
    floor:Math.min(...metrics.map(m=>m.net_return)),
    dd:Math.min(...metrics.map(m=>m.max_drawdown)),
    mean:avg('net_return'),excess:hasBenchmark?avg('excess_return'):null,
    sharpe:metrics.every(m=>m.sharpe_ratio!=null)?avg('sharpe_ratio'):null
  };
}
function batchCountLabel(total,control){
  return control?`（${total-1} 组候选 + 1 组原方案对照）`:`${total} 组`;
}

function batchPeriod(r,i){
  const p=r.options.periods[i];
  return `第 ${i+1} 段 · ${p.actual_start} 至 ${p.actual_end}`;
}
function batchParameter(batch,key,value){
  const label=batch.labels[key],v=esc(value);
  if(key==='interval')return `每 ${v} 日调仓`;
  if(label==='持股数')return `持股 ${v} 只`;
  if(label==='回看天数')return `回看 ${v} 日`;
  return esc(label)+' '+v;
}
function benchmarkGap(gap,name){
  if(gap==null)return '暂无基准数据';
  if(gap===0)return `与${esc(name)}持平`;
  const points=Math.abs(gap)*100;
  return `${gap>0?'跑赢':'跑输'}${esc(name)} ${points<.01?'不足 0.01':money(points)} 个百分点`;
}

function batchResults(r,groups,analysis){
  const {grid,labels:titles,holdout,completed,failed}=r.batch, periods=r.options.periods;
  const length=periods.length-Number(holdout);
  const dims=Object.keys(grid),vary=dims.filter(k=>grid[k].length>1);
  const title=g=>g.key===r.batch.control?'原方案对照 · '+parameters(g):parameters(g);
  const parameters=g=>!dims.length?'原方案':dims.map(k=>batchParameter(r.batch,k,batchValue(g.config,k))).join(' · ');
  const orders={wins:'跑赢基准段数最多',floor:'最差区间收益最高',dd:'最大回撤最小',mean:'平均净收益最高',excess:'平均超额最高',sharpe:'平均夏普最高'};
  const scoreNames={floor:'最差段净收益',dd:'最深回撤',mean:'平均净收益',excess:'平均超额收益',sharpe:'平均夏普'};
  const measures={mean:'净收益',excess:'超额收益',dd:'最大回撤',sharpe:'夏普比率'};
  const winCount=v=>v==null?'暂无基准数据':length===1?(v?'跑赢基准':'未跑赢基准'):`${length} 段中跑赢 ${v} 段`;
  function rankValue(k,v){
    if(k==='wins')return winCount(v);
    const value=v==null?'—':k==='sharpe'?num(v):k==='excess'?money(v*100)+' 个百分点':pct(v);
    return scoreNames[k]+' '+value;
  }
  const original=groups;
  let candidates;
  const chosen=new Set();
  let index=0,expanded=null,view='overview';
  const size=5;
  const success=groups.filter(g=>g.parts.slice(0,length).every(p=>p.status==='success')).length;
  page.innerHTML=`<div class="row"><h1>稳健性报告</h1><a href="#history/robust">全部报告</a></div>
    <section class="batchHero"><div class="row"><h2>${esc(runTitle(r))}</h2>${pill(r.status)}</div>
    ${r.batch.study?`<p>研究假设　${esc(r.batch.study)}</p>`:''}
    ${benchmarkPicker()}<p>${batchCountLabel(groups.length,r.batch.control)} × ${periods.length} 段 · 成功 ${completed} / ${groups.length*periods.length} 次${failed?' · 失败 '+failed+' 次':''}${r.batch.stress_count?' · 压力测试 '+r.batch.stress_count+' 次':''}</p>
    <details><summary>查看区间与参数</summary>
      ${periods.map((p,i)=>`<p>${esc(batchPeriod(r,i))} · ${p.trading_days} 个交易日${i>=length?' · 样本外验证':''}</p>`).join('')}
      ${dims.map(k=>`<p>${esc(titles[k])}　${esc(grid[k].join('、'))}</p>`).join('')}
      <p>初始资金 ${num(r.options.cash)} 元 · 每段独立空仓开始</p>
    </details>
    <div class="tools"><button class="subtle" data-copy="${r.id}">复用分析设置</button>
      <a href="#run/${r.id}">管理报告</a><a href="#trials/${r.id}">实验记录</a></div></section>
    <div class="batchTabs"><button data-panel="overview" aria-pressed="true">综合评价</button>
    <button data-panel="rank" aria-pressed="false">参数排行</button>
    <button ${vary.length?"":"hidden"} data-panel="map" aria-pressed="false">热力图</button>
    <button data-panel="compare" aria-pressed="false" id="batchCompare">对比 (0)</button></div>
    <section id="overviewPanel" class="batchBody"></section>
    <section id="rankPanel" class="batchBody" hidden>
      <div class="row"><h2>参数排行</h2><select aria-label="排序" id="batchOrder">${choices(orders,length===1?'mean':'wins')}</select></div>
      <p id="rankRule"></p>
      <div class="tools"><label class="check"><input id="beatAll" type="checkbox">每段都跑赢基准</label>
      <label class="check"><input id="lowRisk" type="checkbox">各段回撤 ≤ 15%</label></div>
      <div id="rankControl"></div>
      <p id="rankInfo" aria-live="polite"></p>
      <div id="batchList"></div><div class="row batchPager">
      <button id="batchPrev">上一页</button><small id="batchPage"></small><button id="batchNext">下一页</button></div>
    </section>
    <section id="mapPanel" class="batchBody" hidden></section>
    <section id="comparePanel" class="batchBody" hidden></section>
    <p class="batchNote">按 ${length} 个区间等权统计，收益不拼接。${holdout?'最后一段仅在综合评价中锁定参数后查看，不参与排名、筛选和热力图，也不带入普通回测。':''}
    ${success<groups.length?'排名区间未全部成功的组合列在末尾，不参与排名。':''}</p>`;
  function pick(g){
    return `<label class="check"><input type="checkbox" data-group="${g.key}" ${chosen.has(g.key)?'checked':''}>对比</label>`;
  }
  function details(g){
    const benchmark=benchmarkName(activeBenchmark(r));
    return `<div class="groupDetails">${g.parts.slice(0,length).map((p,i)=>{
      const m=p.metrics;
      const block=`<div class="groupPeriod"><small>${esc(batchPeriod(r,i))}</small>
        ${m?`<div class="row periodGap"><b>${benchmarkGap(m.excess_return,benchmark)}</b><small>${periods[i].trading_days} 个交易日</small></div>
        <div class="batchStats">
          <div><small>净收益</small>${colored(m.net_return)}</div>
          <div><small>${esc(benchmark)} 收益</small>${colored(m.benchmark_return)}</div>
          <div><small>最大回撤</small><b>${pct(m.max_drawdown)}</b></div>
          <div><small>夏普比率</small><b>${num(m.sharpe_ratio)}</b></div></div>
          ${p.diagnostics?.top_profit?`<small>最大盈利股 ${esc(p.diagnostics.top_profit)} · 占盈利股利润 ${shareText(p.diagnostics.profit_share)}</small>`:''}`:
          `<p class="error">${esc(p.error||labels[p.status])}</p>`}</div>`;
      return block;
    }).join('')}<div class="row"><button class="subtle" data-rerun="${g.key}">带入普通回测 →</button>${pick(g)}</div></div>`;
  }
  function renderRank(){
    const order=$('batchOrder').value;
    const control=groups.find(g=>g.key===r.batch.control);
    const benchmark=benchmarkName(activeBenchmark(r));
    $('rankRule').textContent=`每段净收益超过同期${benchmark} 的涨跌幅，就算跑赢。${holdout?'样本外验证段不参与排名。':''}`;
    if(control)$('rankControl').innerHTML=`<details class="list"><summary>${title(control)}
      <small>${control.stats?`平均净收益 ${pct(control.stats.mean)} · ${winCount(control.stats.wins)}`:'未完成'} · 不参与排名</small></summary>${details(control)}</details>`;
    const rows=candidates.filter(g=>(!$('beatAll').checked||g.stats?.wins===length)&&
      (!$('lowRisk').checked||g.stats?.dd>=-.15));
    const score=(g,k)=>g.stats?.[k]??-Infinity;
    rows.sort((a,b)=>score(b,order)-score(a,order)||score(b,'floor')-score(a,'floor')||score(b,'dd')-score(a,'dd'));
    const pages=Math.max(1,Math.ceil(rows.length/size));
    $('batchPrev').disabled=index===0;
    $('batchNext').disabled=index+1>=pages;
    $('batchPage').textContent=`第 ${index+1} / ${pages} 页`;
    const count=groups.length===1?'仅原方案':rows.length===candidates.length?`共 ${rows.length} 组候选`:`共 ${candidates.length} 组候选，符合条件的有 ${rows.length} 组`;
    const tied=length>1&&rows.length>1&&rows.every(g=>g.stats&&g.stats.wins===rows[0].stats.wins);
    const rule=order==='wins'&&rows.length>1
      ?`${tied?`各组成绩相同，均为 ${winCount(rows[0].stats.wins)}。`:''}跑赢段数相同，先比最差一段的净收益，再比谁的回撤更小。`:'';
    $('rankInfo').textContent=count+'。'+rule;
    const secondary=(length===1?['wins','dd']:['wins','floor','dd']).filter(k=>k!==order);
    $('batchList').innerHTML=rows.slice(index*size,index*size+size).map((g,i)=>{
      const s=g.stats,open=g.key===expanded;
      return `<div class="rankRow"><button data-expand="${g.key}" aria-expanded="${open}">
        <span>${s?index*size+i+1+'. ':''}${title(g)}</span><span aria-hidden="true">${open?'⌃':'⌄'}</span>
        <strong>${s?rankValue(order,s[order]):'未完成'}</strong>
        ${s?`<small>${secondary.map(k=>`<span>${rankValue(k,s[k])}</span>`).join('')}</small>`:''}
        </button>${open?details(g):''}</div>`;
    }).join('')||'<p class="empty">没有符合条件的组合</p>';
  }
  for(const el of [$('beatAll'),$('lowRisk'),$('batchOrder')])el.onchange=()=>{index=0;expanded=null;renderRank();};
  for(const [id,step] of [['batchPrev',-1],['batchNext',1]])$(id).onclick=()=>{
    index+=step;expanded=null;renderRank();$('rankPanel').scrollIntoView({block:'start'});
  };
  $('batchList').onclick=e=>{
    const key=e.target.closest('[data-expand]')?.dataset.expand;
    if(key){expanded=expanded===key?null:key;renderRank();}
  };
  function renderCompare(){
    const list=groups.filter(g=>chosen.has(g.key));
    $('comparePanel').innerHTML='<h2>参数对比</h2>'+(!list.length?'<p>展开排行榜中的组合或点击热力图格子，勾选「对比」。</p>':
      list.map(g=>`<div class="list"><b>${title(g)}</b>${details(g)}</div>`).join(''));
  }
  const selectedAxes=[vary[0],vary.includes('interval')&&vary[0]!=='interval'?'interval':vary[1]];
  const fixed=new Map(vary.map(k=>[k,grid[k][0]]));
  let segment='all',metric='mean',xOffset=0,cell=null;
  const sorted=k=>[...grid[k]].sort((a,b)=>a-b);
  function renderMap(){
    const [x,y]=selectedAxes;
    const rest=vary.filter(k=>k!==x&&k!==y);
    const allX=sorted(x),xs=allX.slice(xOffset,xOffset+4),ys=y?sorted(y):[null];
    const rows=candidates.filter(g=>rest.every(k=>batchValue(g.config,k)===fixed.get(k)));
    function score(g){
      if(segment!=='all')return batchStats([g.parts[Number(segment)]])?.[metric];
      if(metric==='dd'&&g.stats){
        return g.parts.slice(0,length).reduce((sum,p)=>sum+p.metrics.max_drawdown,0)/length;
      }
      return g.stats?.[metric];
    }
    const max=Math.max(.00001,...rows.map(g=>Math.abs(score(g)??0)));
    const lookup=new Map(rows.map(g=>[[batchValue(g.config,x),y?batchValue(g.config,y):null].join('/'),g]));
    const axis=(label,k,n)=>`<label>${label}<select data-axis-index="${n}">
      ${vary.map(v=>option(v,titles[v],k)).join('')}</select></label>`;
    const selectedGroup=rows.find(g=>g.key===cell);
    const periodOptions=periods.slice(0,length).map((p,i)=>option(String(i),batchPeriod(r,i),segment)).join('');
    $('mapPanel').innerHTML=`<div class="row"><h2>参数热力图</h2>
      <select id="heatMetric" aria-label="热力图指标">${choices(measures,metric)}</select></div>
      <label class="heatRange">回测区间<select id="heatSegment">
        ${length>1?option('all',length+' 段等权平均',segment):''}${periodOptions}</select></label>
      <div class="fields heatFields">
      ${y?axis('横轴',x,0)+axis('纵轴',y,1):''}
      ${rest.map(k=>`<label>固定${esc(titles[k])}<select data-fixed="${esc(k)}">
        ${sorted(k).map(v=>option(v,v,fixed.get(k))).join('')}</select></label>`).join('')}</div>
      <div class="row"><small>${y?esc(titles[y])+' ↓　':''}${esc(titles[x])} →</small>
      <small>${metric==='excess'?'单位为百分点':metric==='sharpe'?'夏普比率':'单位为 %'}</small></div>
      <div class="heatGrid" style="--cols:${xs.length}">
      <span></span>${xs.map(v=>`<b>${esc(v)}</b>`).join('')}
      ${ys.map(v=>`<b>${esc(v??'值')}</b>`+xs.map(u=>{
        const g=lookup.get([u,v].join('/'));
        if(!g)return '<span>—</span>';
        const val=score(g);
        const value=val==null?'—':money(val*(metric==='sharpe'?1:100),2);
        const tone=val==null||val===0?'':val>0?'hot':'cold';
        const intensity=val==null?0:Math.round(8+Math.abs(val)/max*33);
        return `<button class="${tone}" style="--depth:${intensity}%" data-cell="${esc(g.key)}"
          aria-pressed="${cell===g.key}" aria-label="${title(g)}，${measures[metric]} ${value}">${value}</button>`;
      }).join('')).join('')}</div>
      ${allX.length>4?`<div class="row"><button class="subtle" data-shift="-4" ${xOffset===0?'disabled':''}>上一组列</button>
       <small>${xOffset+1}–${xOffset+xs.length} / ${allX.length} 列</small>
       <button class="subtle" data-shift="4" ${xOffset+xs.length>=allX.length?'disabled':''}>下一组列</button></div>`:''}
      <p>红色为正，绿色为负。颜色越深，当前图内绝对值越大。— 表示无可用指标。点格子查看参数和各段结果。</p>
      ${selectedGroup?`<div class="list" id="cellInfo"><b>${title(selectedGroup)}</b>${details(selectedGroup)}</div>`:''}`;
  }
  $('mapPanel').onchange=e=>{
    const el=e.target;
    if(el.id==='heatMetric')metric=el.value;
    else if(el.id==='heatSegment')segment=el.value;
    else if(el.dataset.fixed)fixed.set(el.dataset.fixed,Number(el.value));
    else if(el.dataset.axisIndex!=null){
      const n=+el.dataset.axisIndex;
      if(selectedAxes[1-n]===el.value)selectedAxes[1-n]=selectedAxes[n];
      selectedAxes[n]=el.value;
      xOffset=0;
    }else return;
    cell=null;renderMap();
  };
  $('mapPanel').onclick=e=>{
    const b=e.target.closest('button');
    if(b?.dataset.shift){xOffset+=Number(b.dataset.shift);cell=null;renderMap();}
    if(b?.dataset.cell){
      cell=b.dataset.cell===cell?null:b.dataset.cell;
      renderMap();
      $('cellInfo')?.scrollIntoView({block:'nearest'});
    }
  };
  page.querySelector('.batchTabs').onclick=e=>{
    if(!candidates||!e.target.dataset.panel)return;
    view=e.target.dataset.panel;
    for(const b of page.querySelectorAll('[data-panel]')){
      b.setAttribute('aria-pressed',b.dataset.panel===view);
      $(b.dataset.panel+'Panel').hidden=b.dataset.panel!==view;
    }
    if(view==='rank')renderRank();
    else if(view==='map')renderMap();
    else if(view==='compare')renderCompare();
  };
  for(const panel of page.querySelectorAll('.batchBody')){
    panel.addEventListener('change',e=>{
      const el=e.target,key=el.dataset.group;
      if(!key)return;
      if(el.checked&&chosen.size>=opts.max_cases){el.checked=false;notice(`最多同时比较 ${opts.max_cases} 组`);return;}
      if(el.checked)chosen.add(key);else chosen.delete(key);
      $('batchCompare').textContent='对比 ('+chosen.size+')';
      if(view==='compare')renderCompare();
    });
    panel.addEventListener('click',e=>{
      const key=e.target.closest('[data-rerun]')?.dataset.rerun;
      if(key)location.hash='new/'+r.id+'/'+key;
    });
  }
  return bindBenchmarks([{run:r}],([benchmark])=>{
    $('beatAll').disabled=!benchmark;
    if(!benchmark){
      $('beatAll').checked=false;
      $('batchOrder').value='mean';
    }
    groups=original.map(g=>{
      const parts=g.parts.map((p,i)=>p.metrics?{...p,metrics:relativeMetrics(p.metrics,benchmark,i+1)}:p);
      return {...g,parts,stats:batchStats(parts.slice(0,length))};
    });
    candidates=groups.filter(g=>g.key!==r.batch.control);
    const base=groups.length===1?groups[0]:groups.find(g=>g.key===r.batch.baseline);
    if(!$('overviewPanel').hasChildNodes()){
      $('overviewPanel').innerHTML=studyOverview(r,candidates,analysis,base);
      bindValidation(r,groups,analysis,title);
    }
    $('periodResults').innerHTML=studyPeriods(r,candidates,base,parameters);
    index=0;
    renderRank();
    if(view==='map')renderMap();
    if(view==='compare')renderCompare();
  });
}
