'use strict';

// The main form remains the base portfolio. Only explicit candidate lists vary.
function syncBatchForm(){
  const on=$('batchOn'), panel=$('batchSettings'), fields=$('gridFields');
  on.disabled=$('cases').children.length!==1;
  $('batchLimit').hidden=!on.disabled;
  if(on.disabled)on.checked=false;
  panel.hidden=!on.checked;
  $('periodPreview').hidden=on.checked;
  document.querySelector('[data-edit=addCase]').hidden=on.checked;
  $('reserveRow').hidden=$('periods').children.length<2;
  if($('reserveRow').hidden)$('holdout').checked=false;
  if(!on.checked)return;
  const saved=new Map([...fields.querySelectorAll('input')].map(el=>[el.dataset.identity,el.value]));
  const signals=[...$('cases').querySelectorAll('.signal')];
  function axis(id,title,el,identity=id){
    return `<label>${esc(title)}<input type="text" data-axis="${esc(id)}" data-identity="${esc(identity)}"
      autocomplete="off" placeholder="默认 ${esc(el.value)}" value="${esc(saved.get(identity))}"></label>`;
  }
  let html='';
  signals.forEach((signal,i)=>{
    const name=signal.querySelector('[name=model]').value,model=opts.models[name];
    const prefix=signals.length>1?(i+1)+' · '+(model?.title||name)+' ':'';
    for(const el of signal.querySelectorAll('[data-param]')){
      const key=el.dataset.param,meta=model?.parameters[key];
      if(['number','integer'].includes(meta?.type)){
        html+=axis(i+'.params.'+key,prefix+(meta.title||key),el,i+'.'+name+'.'+key);
      }
    }
    html+=axis(i+'.count',prefix+'持股数',signal.querySelector('[name=count]'),i+'.'+name+'.count');
  });
  fields.innerHTML=html+axis('interval','调仓间隔（交易日）',$('cases').querySelector('[name=interval]'));
  previewBatch();
}
function readBatch(){
  const grid={};
  let size=1;
  for(const el of $('gridFields').querySelectorAll('input')){
    if(!el.value.trim())continue;
    const values=el.value.trim().split(/[,，、\s]+/).map(v=>v===''?NaN:Number(v));
    if(!values.every(Number.isFinite)||new Set(values).size!==values.length)
      throw Error(el.parentElement.textContent.trim()+' 请填写不重复的数字');
    grid[el.dataset.axis]=values;
    size*=values.length;
  }
  if(size<2)throw Error('至少为一个参数填写多个值，例如 10，20，30。');
  if(size*$('periods').children.length>opts.max_batch_accounts)
    throw Error('一批最多 '+opts.max_batch_accounts+' 次回测，请减少候选值或区间。');
  return {grid,holdout:$('holdout').checked};
}
function previewBatch(){
  const box=$('batchPreview');
  try{
    const {grid,holdout}=readBatch();
    const size=Object.values(grid).reduce((n,v)=>n*v.length,1),count=$('periods').children.length;
    box.classList.remove('error');
    box.textContent=`${size} 组 × ${count} 段，共 ${size*count} 次回测。${holdout?'最后一段不参与排名。':''}依次执行，整批时限 ${opts.timeout_minutes} 分钟。`;
  }catch(e){
    box.classList.add('error');
    box.textContent=e.message;
  }
}

function batchValue(config,key){
  if(key==='interval')return config.portfolio.interval;
  const [i,,param]=key.split('.');
  return param===undefined?config.strategies[i].count:config.strategies[i].params[param];
}
function batchStats(parts){
  if(parts.some(p=>p.status!=='success'))return null;
  const metrics=parts.map(p=>p.metrics);
  const avg=k=>metrics.reduce((s,m)=>s+m[k],0)/metrics.length;
  return {
    wins:metrics.filter(m=>m.excess_return>0).length,
    floor:Math.min(...metrics.map(m=>m.net_return)),
    dd:Math.min(...metrics.map(m=>m.max_drawdown)),
    mean:avg('net_return'),excess:avg('excess_return'),
    sharpe:metrics.every(m=>m.sharpe_ratio!=null)?avg('sharpe_ratio'):null
  };
}
function batchResults(r,groups){
  const {grid,labels:titles,holdout,completed,failed}=r.batch, periods=r.options.periods;
  const length=periods.length-Number(holdout);
  const dims=Object.keys(grid),vary=dims.filter(k=>grid[k].length>1);
  const title=g=>dims.map(k=>{
    const v=esc(batchValue(g.config,k));
    if(k==='interval')return '每'+v+'日调仓';
    if(titles[k]==='持股数')return v+'只';
    if(titles[k]==='回看天数')return '回看'+v+'日';
    return esc(titles[k])+' '+v;
  }).join(' · ');
  const periodName=i=>`第 ${i+1} 段 · ${esc(periods[i].actual_start)} 至 ${esc(periods[i].actual_end)}`;
  const orders={wins:'跑赢段数最多',floor:'最差区间收益最高',dd:'最大回撤最小',mean:'平均净收益最高',excess:'平均超额最高',sharpe:'平均夏普最高'};
  const measures={mean:'净收益',excess:'超额收益',dd:'最大回撤',sharpe:'夏普比率'};
  const fmtValue=(k,v)=>v==null?'—':k==='wins'?v+' / '+length+' 段':k==='sharpe'?num(v):
    k==='excess'?money(v*100)+' 个百分点':pct(v);
  const original=groups;
  const chosen=new Set();
  let index=0,expanded=null,view='rank';
  const size=5;
  const success=groups.filter(g=>g.parts.slice(0,length).every(p=>p.status==='success')).length;
  page.innerHTML=`<div class="row"><h1>批量测试</h1><a href="#history">历史回测</a></div>
    <section class="batchHero"><div class="row"><h2>${esc(runTitle(r))}</h2>${pill(r.status)}</div>
    ${benchmarkPicker()}<p>${groups.length} 组参数 × ${periods.length} 段 · 成功 ${completed} / ${groups.length*periods.length} 次${failed?' · 失败 '+failed+' 次':''}</p>
    <details><summary>查看区间与参数</summary>
      ${periods.map((p,i)=>`<p>${periodName(i)} · ${p.trading_days} 个交易日${i>=length?' · 样本外验证':''}</p>`).join('')}
      ${dims.map(k=>`<p>${esc(titles[k])}　${esc(grid[k].join('、'))}</p>`).join('')}
      <p>初始资金 ${num(r.options.cash)} 元 · 每段独立空仓开始</p>
    </details>
    <div class="tools"><button class="subtle" data-copy="${r.id}">复用批量设置</button>
      <a href="#run/${r.id}">管理回测</a></div></section>
    <div class="batchTabs"><button data-panel="rank" aria-pressed="true">参数排行</button>
    <button data-panel="map" aria-pressed="false">热力图</button>
    <button data-panel="compare" aria-pressed="false" id="batchCompare">对比 (0)</button></div>
    <section id="rankPanel" class="batchBody">
      <div class="row"><h2>参数排行</h2><select aria-label="排序" id="batchOrder">${choices(orders,length===1?'mean':'wins')}</select></div>
      <div class="tools"><label class="check"><input id="beatAll" type="checkbox">每段都跑赢</label>
      <label class="check"><input id="lowRisk" type="checkbox">各段回撤 ≤ 15%</label></div>
      <p id="rankInfo" aria-live="polite"></p>
      <div id="batchList"></div><div class="row batchPager">
      <button id="batchPrev">上一页</button><small id="batchPage"></small><button id="batchNext">下一页</button></div>
    </section>
    <section id="mapPanel" class="batchBody" hidden></section>
    <section id="comparePanel" class="batchBody" hidden></section>
    <p class="batchNote">按 ${length} 个区间等权统计，收益不拼接。${holdout?'最后一段仅在明细中展示，不参与排名、筛选和热力图。':''}
    ${success<groups.length?'排名区间未全部成功的组合列在末尾，不参与排名。':''}</p>`;
  function pick(g){
    return `<label class="check"><input type="checkbox" data-group="${g.key}" ${chosen.has(g.key)?'checked':''}>对比</label>`;
  }
  function details(g){
    return `<div class="groupDetails">${g.parts.map((p,i)=>{
      const m=p.metrics;
      const block=`<div class="groupPeriod"><small>${periodName(i)} · ${periods[i].trading_days} 个交易日</small>
        ${m?`<div class="batchStats">
          <div><small>净收益</small>${colored(m.net_return)}</div>
          <div><small>${esc(benchmarkName(activeBenchmark(r)))}</small>${colored(m.benchmark_return)}</div>
          <div><small>最大回撤</small><b>${pct(m.max_drawdown)}</b></div>
          <div><small>夏普</small><b>${num(m.sharpe_ratio)}</b></div></div>`:
          `<p class="error">${esc(p.error||labels[p.status])}</p>`}</div>`;
      return i<length?block:`<details class="validation"><summary>查看样本外验证结果</summary>${block}</details>`;
    }).join('')}<div class="row"><button class="subtle" data-rerun="${g.key}">带入普通回测 →</button>${pick(g)}</div></div>`;
  }
  function renderRank(){
    const order=$('batchOrder').value;
    const rows=groups.filter(g=>(!$('beatAll').checked||g.stats?.wins===length)&&
      (!$('lowRisk').checked||g.stats?.dd>=-.15));
    const score=(g,k)=>g.stats?.[k]??-Infinity;
    rows.sort((a,b)=>score(b,order)-score(a,order)||score(b,'floor')-score(a,'floor')||score(b,'dd')-score(a,'dd'));
    const pages=Math.max(1,Math.ceil(rows.length/size));
    $('batchPrev').disabled=index===0;
    $('batchNext').disabled=index+1>=pages;
    $('batchPage').textContent=`第 ${index+1} / ${pages} 页`;
    $('rankInfo').textContent=`${rows.length} / ${groups.length} 组 · ${orders[order]}${holdout?' · 已排除验证段':''}`;
    $('batchList').innerHTML=rows.slice(index*size,index*size+size).map((g,i)=>{
      const s=g.stats,open=g.key===expanded;
      return `<div class="rankRow"><button data-expand="${g.key}" aria-expanded="${open}">
        <span>${s?index*size+i+1+'. ':''}${title(g)}</span><strong>${s?fmtValue(order,s[order]):'未完成'} ${open?'⌃':'⌄'}</strong>
        ${s?`<small>最差区间 ${pct(s.floor)}　最深回撤 ${pct(s.dd)}</small>`:''}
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
    const rows=groups.filter(g=>rest.every(k=>batchValue(g.config,k)===fixed.get(k)));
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
    const periodOptions=periods.slice(0,length).map((p,i)=>option(String(i),periodName(i),segment)).join('');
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
        const g=lookup.get([u,v].join('/')),val=score(g);
        const value=val==null?'—':money(val*(metric==='sharpe'?1:100),2);
        const tone=val==null||val===0?'':val>0?'hot':'cold';
        const intensity=val==null?0:Math.round(8+Math.abs(val)/max*33);
        return `<button class="${tone}" style="--depth:${intensity}%" data-cell="${g.key}"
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
    if(!e.target.dataset.panel)return;
    view=e.target.dataset.panel;
    for(const b of page.querySelectorAll('[data-panel]')){
      b.setAttribute('aria-pressed',b.dataset.panel===view);
      $(b.dataset.panel+'Panel').hidden=b.dataset.panel!==view;
    }
    if(view==='rank')renderRank();
    else if(view==='map')renderMap();
    else renderCompare();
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
    groups=original.map(g=>{
      const parts=g.parts.map((p,i)=>p.metrics?{...p,metrics:relativeMetrics(p.metrics,benchmark,i+1)}:p);
      return {...g,parts,stats:batchStats(parts.slice(0,length))};
    });
    index=0;
    renderRank();
    if(view==='map')renderMap();
    if(view==='compare')renderCompare();
  });
}
