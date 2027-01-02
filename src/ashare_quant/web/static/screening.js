// Factor manager and job queue share the same persisted screening records.
const pending = task => ['queued','running','cancelling'].includes(task.status);
const endpoint = 'factor/screens';
const back = '<a class="back" href="#factor/screen">← 返回自动筛选</a>';
const counts = t => `共 ${t.total} 个 · 通过 ${t.passed} · 淘汰 ${t.rejected} · 失败 ${t.failed}`;
const screenTitle = t => t.research_day ? '每日研究 · ' + t.research_day : t.label;
const periodLabel = (p,i) => `第 ${i+1} 段 · ${esc(p.actual_start)} 至 ${esc(p.actual_end)}`;

function watch(current, path, render, onInitialError){
  let stopped=false, rendered=false, timer;
  const req=typeof createRequestScope==='function'?createRequestScope():null;
  dispose=()=>{stopped=true;clearTimeout(timer);req?.abortAll();};
  async function tick(background=false){
    if(stopped||current!==version)return;
    if(!document.hidden){
      try{
        const result=await api(path,undefined,undefined,{
          signal:req?.next('poll'),priority:background?'low':undefined
        });
        if(stopped||current!==version)return;
        rendered=true;
        render(result);
        if(!(Array.isArray(result)?result:[result]).some(pending))return;
      }catch(error){
        if(typeof isAbortError==='function'&&isAbortError(error))return;
        if(stopped||current!==version)return;
        if(!rendered&&onInitialError)onInitialError(error);
        notice(error.message);
        if(error.message.includes('找不到结果'))return;
      }
    }
    timer=setTimeout(()=>tick(true),2500);
  }
  return tick(false);
}

export function screenList(current,container){
  return watch(current,endpoint,records=>{
    container.innerHTML=records.length?`<div class="deck">${records.map(t=>`
      <a class="card screenCard" href="#factor/screen/${encodeURIComponent(t.id)}">
        <div class="row"><h3>${esc(screenTitle(t))}</h3>${pill(t.status)}</div>
        ${t.market_end ? `<p>行情截至 ${esc(t.market_end)}</p>` : ''}
        <p>${fmt(t.created*1000)} · ${esc(opts.universes[t.universe])} · ${t.holdout?'含样本外验证':'仅样本内'}</p>
        ${pending(t)?`<progress max="100" value="${t.progress}"></progress><p>${esc(t.stage)}</p>`:''}
        <div class="row list"><b>${counts(t)}</b><span>详情 →</span></div>
      </a>`).join('')}</div>`:
      managementEmpty('选择已有因子，依次检验、去重、分段回测并检查稳健性。','<a class="btn primary" href="#factor/screen/new">＋ 新建筛选</a>');
  },error=>{
    if(container.isConnected)container.innerHTML=`<section class="error" role="alert">${esc(error.message)}</section>`;
  });
}

const fields=[
  ['horizon','持有期（交易日）',5,1,60,1],
  ['coverage','最低样本覆盖率（%）',90,0,100],
  ['rank_ic','最低 Rank IC 均值',.02,-1,1],
  ['win_rate','最低 Rank IC 胜率（%）',52,0,100],
  ['correlation','高相关阈值',.7,.0001,1],
  ['wins','最低跑赢段数',1,0,512,1],
  ['drawdown','最大回撤上限（%）',20,0,100],
  ['stress_loss','压力测试最大降幅（百分点）',5,0,100],
];
const scale = key => ['coverage','win_rate','drawdown','stress_loss'].includes(key)?100:1;

function sourceInfo(c,o,count){
  return `<p>${esc(opts.universes[c.portfolio.universe])} · ¥${money(o.cash)} · 持股 ${count} 只 · 每 ${c.portfolio.interval} 日调仓 · 仓位 ${shareText(c.portfolio.exposure)} · 基准 ${esc(benchmarkName(o.benchmark))}</p>
    <p>信号风控 ${esc(c.signal_risk?.name||'无')} · 账户风控 ${esc(c.account_risk?.name||'无')}</p>
    <p>${Object.entries(costNames).map(([k,v])=>esc(v)+' '+esc(o[k])).join(' · ')}</p>`;
}

function screeningSources(history){
  const sources=[];
  for(const r of history){
    if(r.batch||!['success','incomplete'].includes(r.status))continue;
    const title=runTitle(r), time=created(r.id);
    r.cases.forEach((c,index)=>{
      if(c.status!=='success'||c.config.strategies.length!==1)return;
      const signal=c.config.strategies[0];
      const strategy=opts.models[signal.name]?.title||'单策略';
      const name=r.cases.length>1?`${strategy} · ${signal.count} 只 · 方案 ${index+1}`:title;
      sources.push({value:r.id+'/'+c.key,label:`${name} · ${time}`,title,time,config:c.config,options:r.options});
    });
  }
  return sources;
}

function ideaNote(idea){
  if(!idea)return '';
  const origin=idea.source==='rule'?'本地规则':idea.demo?'本地演示':esc(idea.model);
  return `<div class="aiNote">
    <p><b>${origin} · ${idea.generated?'设计新因子':'从目录挑选'}</b>　${esc(idea.goal)}</p>
    <p>${esc(idea.reason)}</p><p>可能失效的情况　${esc(idea.failure)}</p>
  </div>`;
}

function duplicateText(dup,trialOverlaps){
  const parts=[];
  if(dup){
    const label=dup.kind==='exact'?`重复实验（已执行 ${dup.count} 次）`:`重叠区间复测（已有 ${dup.count} 次）`;
    const extra=dup.kind==='exact'&&(dup.reason||dup.status)?`（${esc(dup.reason||dup.status)}）`:'';
    parts.push(`${label}：<a href="#factor/screen/${esc(dup.job)}">${esc(dup.label)}</a>${extra}`);
  }
  if(trialOverlaps>0)parts.push(`实验记录中已有 ${trialOverlaps} 次同股票池重叠区间回测`);
  return parts.join(' · ');
}

function formPage(history,previous,ideas=[],candidates=[]){
  const sources=screeningSources(history);
  if(previous?.plan.source==='standard:csi300'){
    const p=previous.plan;
    sources.unshift({value:p.source,label:p.source_name,title:p.source_name,time:'标准模板',
      config:{...p.case,strategies:[{count:p.counts[0]}]},options:{...p.trading,...p}});
  }
  if(!sources.length){
    page.innerHTML=back+'<section class="empty">请先完成一条单策略回测，用它提供持股数、资金和交易设置。<p><a href="#new">＋ 新建回测</a></p></section>';
    return;
  }
  const plan=previous?.plan, saved=plan?.rules;
  const periods=plan?.windows??[{start:sources[0].options.actual_start,end:sources[0].options.actual_end}];
  const missing=plan&&!sources.some(s=>s.value===plan.source);
  const screenModels={...opts.models};
  const proposed=new Map();
  for(const c of candidates){
    if(c.lifecycle!=='admitted'){
      screenModels[c.key]={title:'【候选】'+c.title,formula:c.formula,description:c.description,parameters:c.spec.parameters};
    }
    if(c.idea){
      proposed.set(c.key,c.idea);
      if(c.factor_key)proposed.set(c.factor_key,c.idea);
    }
  }
  const admittedByKey=new Map(), admittedById=new Map();
  for(const c of candidates){
    if(c.lifecycle==='admitted'&&c.factor_key&&screenModels[c.factor_key]){
      admittedByKey.set(c.key,c.factor_key);
      admittedById.set(c.id,c.factor_key);
    }
  }
  const preselected=[];
  const seenPre=new Set();
  for(const item of plan?.items??ideas){
    const mappedKey=admittedByKey.get(item.key)||admittedById.get(item.candidate_id)||item.key;
    if(seenPre.has(mappedKey))continue;
    seenPre.add(mappedKey);
    preselected.push({...item,key:mappedKey});
    if(item.idea)proposed.set(mappedKey,item.idea);
  }
  const skippedPre=ideas.length?preselected.filter(t=>!screenModels[t.key]).length:0;
  page.innerHTML=`${back}<h1>新建自动筛选</h1>
    <form id="form" novalidate>
      <section class="runSettings"><h2>研究设置</h2>
        <div class="fields studyNames"><label>研究名称<input id="screenName" maxlength="60" required value="${esc(previous?.label??'因子筛选 · '+opts.last)}"></label>
          <label class="screenSourceField">回测方案<select id="screenSource" required>${missing?'<option value="">原方案已删除，请重新选择</option>':''}${sources.map(s=>option(s.value,s.label,plan?.source)).join('')}</select></label></div>
        <p>仅列出已完成的单策略方案。每个候选独立替换原策略，共用以下设置和当前行情 ${esc(opts.snapshot)}。</p>
        <div id="sourceInfo"></div>
      </section>
      <section><h2>候选因子</h2><p>选择 1 至 ${CORR_MAX_SIGNALS} 个内置、自定义或未入库候选因子。默认使用各自的参数，可展开调整。</p>
        ${ideas.length?`<p class="hint">已带入${ideas[0].idea?.demo?'本地演示':''}候选。展开可查看理由。${skippedPre?'已跳过删除的因子。':''}</p>`:''}
        ${plan?'<p class="hint">复用时使用当前因子公式，已删除的因子将跳过。请核对参数和验证区间。</p>':''}
        ${factorPicker(Object.entries(screenModels))}
        <div id="screenParams"></div>
      </section>
      <section>${periodFields(periods)}
        <p>区间按时间先后排列，各段独立空仓开始。添加第二段后可预留样本外验证。单因子检验只使用本段内可以完成买入和卖出的信号。</p>
        <div class="list" id="screenReserve"><label class="check"><input type="checkbox" id="holdout" ${saved?.holdout?'checked':''}>最后一段仅作样本外验证</label>
        <p>预留未参与研究的后续行情。通过样本内筛选后自动锁定原持股数并揭示结果，要求跑赢基准且回撤不超限。</p></div>
      </section>
      <section><h2>筛选规则</h2>
        <p>每段的覆盖率、Rank IC 和胜率都要达标。排名相关性的绝对值达到阈值时，优先保留各段平均 Rank IC 更高的因子。</p>
        <div class="fields screenFields">${fields.map(([key,title,value,min,max,step])=>input(key,title,saved?+(saved[key]*scale(key)).toFixed(8):value,
          `type="number" min="${min}" max="${max}" step="${step??'any'}"`)).join('')}</div>
        <p>回测按样本内跑赢段数和各段最大回撤筛选。手续费、滑点分别翻倍，任一段净收益降幅超限就淘汰。</p>
        <label class="check list"><input id="neighbors" type="checkbox" ${saved?.neighbors?'checked':''}>加测相邻持股数</label>
        <p>持股数分别减一和加一，跳过零只。要求超过一半的相邻组合平均净收益为正。</p>
      </section>
      <div id="dupSummary" class="dupNotice" hidden></div>
      <label class="check" id="skipDupWrap" hidden><input type="checkbox" id="skipDuplicates">提交时自动跳过完全重复候选</label>
      <p class="error" id="submitError" role="alert"></p>
      <div class="row submit"><small id="batchPreview"></small><button class="primary" type="submit">开始筛选</button></div>
    </form>`;
  const form=$('form'), submit=form.querySelector('[type=submit]');
  const source=()=>sources.find(s=>s.value===$('screenSource').value);
  const settings=new Map();
  let checkTimer, checkSeq=0, exactKeys=new Set();
  const checkReq=typeof createRequestScope==='function'?createRequestScope():null;
  function periodsValidSilent(){
    const rows=[...$('periods').children];
    return rows.length>0&&rows.every(row=>{
      const a=row.querySelector('[name=start]').value, b=row.querySelector('[name=end]').value;
      return a&&b&&a<=b&&a>=opts.first&&b<=opts.last;
    });
  }
  function buildPayload(){
    const rules=Object.fromEntries(fields.map(([key])=>[key,Number(form.elements[key].value)/scale(key)]));
    rules.holdout=$('holdout').checked;
    rules.neighbors=$('neighbors').checked;
    const items=[...settings].map(([key,node])=>{
      const idea=proposed.get(key);
      return idea?{key,params:readParams(node,screenModels[key]),idea}:{key,params:readParams(node,screenModels[key])};
    });
    return {name:$('screenName').value.trim(),source:source().value,periods:readPeriods(),items,rules,snapshot:opts.snapshot};
  }
  function clearDupUI(){
    ++checkSeq;
    checkReq?.abort('check');
    exactKeys=new Set();
    $('dupSummary').hidden=true;
    $('dupSummary').innerHTML='';
    $('skipDupWrap').hidden=true;
    $('skipDuplicates').checked=false;
    for(const node of settings.values()){
      const el=node.querySelector('[data-dup]');
      if(el){el.hidden=true;el.innerHTML='';}
    }
  }
  function scheduleCheck(){
    clearTimeout(checkTimer);
    clearDupUI();
    if(!settings.size||!source()||!periodsValidSilent()||!form.checkValidity())return;
    checkTimer=setTimeout(async()=>{
      const seq=++checkSeq;
      try{
        const signal=checkReq?.next('check');
        const res=await (signal?api(endpoint+'/check',buildPayload(),undefined,{signal}):api(endpoint+'/check',buildPayload()));
        if(seq!==checkSeq||!form.isConnected)return;
        exactKeys=new Set();
        for(const item of res.items){
          if(item.duplicate?.kind==='exact')exactKeys.add(item.key);
          const el=settings.get(item.key)?.querySelector('[data-dup]');
          if(!el)continue;
          const text=duplicateText(item.duplicate,item.trial_overlaps);
          el.hidden=!text;
          el.innerHTML=text;
        }
        if(res.exact_count>0){
          $('dupSummary').hidden=false;
          $('dupSummary').innerHTML=`<span>检测到 ${res.exact_count} 个完全重复实验${res.overlap_count?`，另有 ${res.overlap_count} 个重叠区间复测`:''}。</span>
            <button type="button" class="subtle" id="dropDuplicates">剔除重复候选</button>`;
          $('skipDupWrap').hidden=false;
          $('dropDuplicates').onclick=()=>{
            for(const box of $('corrPicker').querySelectorAll('input[type=checkbox]')){
              if(exactKeys.has(box.dataset.key))box.checked=false;
            }
            picker.updateSelection();
          };
        }else if(res.overlap_count>0){
          $('dupSummary').hidden=false;
          $('dupSummary').innerHTML=`<span>检测到 ${res.overlap_count} 个重叠区间复测，可展开候选查看详情。</span>`;
          $('skipDupWrap').hidden=true;
          $('skipDuplicates').checked=false;
        }else{
          $('dupSummary').hidden=true;
          $('dupSummary').innerHTML='';
          $('skipDupWrap').hidden=true;
          $('skipDuplicates').checked=false;
        }
      }catch(err){
        if(typeof isAbortError==='function'&&isAbortError(err))return;
        if(seq===checkSeq&&form.isConnected)clearDupUI();
      }
    },300);
  }
  function preview(){
    const s=source(), count=s?.config.strategies[0].count;
    $('sourceInfo').innerHTML=s?`<p><b>${esc(s.title)}</b> · 创建于 ${esc(s.time)}</p>
      <p>原回测区间 ${esc(s.options.actual_start)} 至 ${esc(s.options.actual_end)}</p>`+
      sourceInfo(s.config,s.options,count):'';
    const n=$('periods').children.length;
    $('screenReserve').hidden=n<2;
    $('holdout').disabled=n<2;
    if(n<2)$('holdout').checked=false;
    const sample=n-Number($('holdout').checked);
    form.elements.wins.max=sample;
    const variants=$('neighbors').checked?(count===1?2:3):1;
    const total=settings.size*(n*variants+2*sample);
    $('batchPreview').textContent=`${settings.size} 个因子 · ${sample} 段样本内 · 最多 ${total} 次回测（含压力测试）`;
    submit.disabled=!settings.size||total>opts.max_batch_accounts||form.dataset.submitting==='1';
    $('batchPreview').classList.toggle('error',total>opts.max_batch_accounts);
    if(total>opts.max_batch_accounts)$('batchPreview').textContent+=`，超过 ${opts.max_batch_accounts} 次上限`;
  }
  const picker=bindFactorPicker(preselected.map(x=>x.key),keys=>{
    for(const [key,node] of settings)if(!keys.includes(key)){node.remove();settings.delete(key);}
    for(const key of keys){
      if(settings.has(key))continue;
      const node=document.createElement('details'), model=screenModels[key];
      node.className='list';
      node.innerHTML=`<summary>${esc(model.title||key)}</summary><p>${esc(model.formula||model.description)}</p>
        ${ideaNote(proposed.get(key))}
        <div class="dupHint" data-dup="${esc(key)}" hidden></div>
        <div class="fields">${params(key,preselected.find(t=>t.key===key)?.params??{},model)}</div>`;
      settings.set(key,node);
      $('screenParams').append(node);
    }
    preview();
    scheduleCheck();
  });
  const stopPicker=dispose;
  dispose=()=>{stopPicker?.();clearTimeout(checkTimer);checkReq?.abortAll();};
  form.addEventListener('periodchange',()=>{preview();scheduleCheck();});
  periodPreview();
  form.oninput=e=>{
    $('submitError').textContent='';
    e.target.removeAttribute('aria-invalid');
    e.target.parentElement.querySelector('.fieldError')?.remove();
    if(e.target.type==='date')checkPeriod(e.target.closest('.periodRow'),form.dataset.checked==='1');
    preview();
    if(!['skipDuplicates','corrSearch'].includes(e.target.id))scheduleCheck();
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    form.dataset.checked='1';
    if(submit.disabled||!checkPeriods()||!checkFields(form))return;
    const payload={...buildPayload(),skip_duplicates:Boolean($('skipDuplicates').checked)};
    form.dataset.submitting='1';
    submit.disabled=true;
    try{
      const {id}=await enqueue(payload,form,endpoint);
      if(form.isConnected)location.hash='factor/screen/'+id;
    }catch(err){
      if(!form.isConnected)return;
      form.dataset.submitting='0';preview();
      const row=$('periods').children[err.period-1];
      if(row)showPeriodError(row,err.message);
      else $('submitError').textContent=err.message;
      (row||$('submitError')).scrollIntoView({block:'center'});
    }
  };
}

function candidate(item,plan,task){
  const {windows}=plan;
  const title={passed:'通过',rejected:'淘汰',failed:'计算失败',interrupted:'已中断'}[item.status]||item.stage;
  const paramsText=Object.entries(item.params).map(([k,v])=>esc(item.labels[k]||k)+' '+esc(v)).join(' · ');
  const dupHtml=duplicateText(item.duplicate,item.trial_overlaps);
  const st=item.candidate_state;
  return `<details class="list screenResult" data-key="${esc(item.key)}">
    <summary>${esc(item.title)}　<span class="pill ${item.status==='failed'?'failed':''}">${esc(title)}</span>
      <small>${item.score!=null?'平均 Rank IC '+factorFmt(item.score)+' · ':''}${item.wins!=null?`${item.returns.length} 段中跑赢 ${item.wins} 段 · `:''}${esc(item.reason||'')}</small>
    </summary>
    <p>${esc(item.formula)}${paramsText?'　'+paramsText:''}</p>
    ${ideaNote(item.idea)}
    ${dupHtml?`<p class="dupHint">${dupHtml}</p>`:''}
    ${st?`<div class="tools list">
      <a href="#factor/candidates/${encodeURIComponent(st.id)}">候选追溯 →</a>
      ${st.admitted?`<span>已入库：<a href="#factor/lab/${st.factor_id}">${esc(st.factor_key)}</a></span>`:
        !pending(task)?`<button type="button" class="subtle" data-admit-candidate="${esc(st.id)}" ${st.active_job?'disabled':''}>确认入库</button>`:''}
    </div>`:''}
    ${item.tests?.length?table(['单因子检验','有效日','样本覆盖率','Rank IC','Rank IC 胜率'],item.tests.map((t,i)=>
      [periodLabel(windows[i],i),t.days,shareText(t.coverage),factorFmt(t.rank_ic),shareText(t.win_rate)])):''}
    ${(item.correlations??[]).map(c=>`<p>与${esc(c.peer)}的各段排名相关性　${c.values.map(v=>factorFmt(v)).join(' · ')}</p>`).join('')}
    ${item.benchmark_error?`<p class="error">${esc(item.benchmark_error)}</p>`:''}
    ${item.returns?table(['样本内回测','净收益','基准收益','最大回撤'],item.returns.map((m,i)=>
      [periodLabel(windows[i],i),colored(m.net_return),colored(m.benchmark_return),pct(m.max_drawdown)])):''}
    ${item.stress_loss!=null?`<p>压力测试最大降幅 ${money(item.stress_loss*100)} 个百分点</p>`:''}
    ${item.neighbors?`<p>相邻组合平均净收益　${item.neighbors.map((v,i)=>plan.counts[i+1]+' 只 '+pct(v)).join(' · ')}</p>`:''}
    ${item.validation?`<h3 class="title">样本外验证</h3><p>${periodLabel(windows.at(-1),windows.length-1)}</p>
      <p>净收益 ${colored(item.validation.net_return)} · 基准 ${colored(item.validation.benchmark_return)} · 回撤 ${pct(item.validation.max_drawdown)}</p>
      ${item.unknown_source?'<p class="hint">原方案已清理，无法核对验证日期。</p>':''}
      ${item.prior?`<p class="hint">已有 ${item.prior} 次实验涉及验证段，样本可能不独立。</p>`:''}`:''}
    ${item.removed?'<p>稳健性报告已清理，保留筛选时的指标。</p>':item.run?`<p><a href="#batch/${encodeURIComponent(item.run)}">查看稳健性报告 →</a></p>`:''}
  </details>`;
}

function detail(task,current){
  const p=task.plan;
  const opened=new Set([...page.querySelectorAll('details[open]')].map(el=>el.dataset.key));
  const ordered=['passed','running','waiting','pending','rejected','failed','interrupted'];
  const items=task.items.length?task.items:p.items.map(item=>({...item,status:'pending',stage:'未执行'}));
  items.sort((a,b)=>ordered.indexOf(a.status)-ordered.indexOf(b.status));
  page.innerHTML=`${back}<section class="hero">
    <div class="row"><h1>${esc(screenTitle(task))}</h1>${pill(task.status)}</div>
    ${task.market_end ? `<p>行情截至 ${esc(task.market_end)}</p>` : ''}
    <p>${esc(opts.universes[task.universe])} · ${esc(p.source_name)} · ${task.holdout?'含样本外验证':'仅样本内'}</p>
    <h3 class="title">${counts(task)}</h3>
    ${pending(task)?`<progress max="100" value="${task.progress}"></progress><p>${esc(task.stage)} · ${task.progress}%</p>`:''}
    </section>
    ${task.error?`<p class="hint">${esc(task.error)}</p>`:''}
    <section class="batchBody">
      <div class="row"><h2>筛选结果</h2>${['queued','running'].includes(task.status)?`<button class="danger subtle" data-cancel="${esc(task.id)}">取消任务</button>`:
        `<a href="#factor/screen/new/${encodeURIComponent(task.id)}">复用设置</a>`}</div>
      ${task.status==='success'&&!task.passed?'<p>没有因子通过全部规则。展开下方各项可查看原因。</p>':''}
      ${items.map(t=>candidate(t,p,task)).join('')}
    </section>
    <section><details data-key="settings"><summary>研究设置与筛选规则</summary>
      <p>行情版本 ${esc(p.snapshot)} · ${fmt(task.created*1000)}</p>
      ${sourceInfo(p.case,{...p.trading,...p},p.counts[0])}
      ${p.windows.map((w,i)=>`<p>${periodLabel(w,i)} · ${w.signal_end?'单因子信号截至 '+esc(w.signal_end):'样本外验证'}</p>`).join('')}
      ${fields.map(([k,label])=>`<p>${label}　${num(p.rules[k]*scale(k))}</p>`).join('')}
      <p>相邻持股数检查　${p.rules.neighbors?'开启':'关闭'}</p></details></section>`;
  for(const el of page.querySelectorAll('details'))el.open=opened.has(el.dataset.key);
  page.querySelector('.batchBody').onclick=async e=>{
    const btn=e.target.closest('[data-admit-candidate]');
    if(!btn||btn.disabled)return;
    const cid=Number(btn.dataset.admitCandidate);
    const state=items.find(t=>t.candidate_state?.id===cid)?.candidate_state;
    if(!state)return;
    btn.disabled=true;
    try{
      const {openAdmitDialog}=await import('./candidates.js');
      if(current!==version||!btn.isConnected)return;
      openAdmitDialog(state,()=>api(endpoint+'/'+encodeURIComponent(task.id)).then(updated=>{
        if(current===version)detail(updated,current);
      }),task.id);
    }finally{
      if(btn.isConnected)btn.disabled=false;
    }
  };
}

async function loadCandidates(){
  if(!opts.candidates)return [];
  const rows=await api('factor/candidates');
  // Read options after candidates: any admission visible in rows is then also present in opts.models.
  if(rows.some(c=>c.lifecycle==='admitted'&&c.factor_key&&!opts.models[c.factor_key]))opts=await api('options');
  return rows;
}

export async function screenPage(current,id,reuse){
  if(id==='new'){
    const candPromise=loadCandidates();
    if(reuse==='ai'&&opts.factor_ai){
      const {selectedIdeas}=await import('./factor-ai.js');
      const ideas=selectedIdeas();
      if(!ideas.length){
        if(current===version)page.innerHTML=back+'<section class="empty">请回到 <a href="#factor/ai">AI 选因子</a> 重新勾选候选。</section>';
        return;
      }
      const [history,candidates]=await Promise.all([api('runs'),candPromise]);
      if(current===version)formPage(history,null,ideas,candidates);
      return;
    }
    if(reuse==='candidates'&&opts.candidates){
      const {selectedCandidates}=await import('./candidates.js');
      const ideas=selectedCandidates();
      if(!ideas.length){
        if(current===version)page.innerHTML=back+'<section class="empty">请回到 <a href="#factor/candidates">候选管理</a> 重新勾选候选。</section>';
        return;
      }
      const [history,candidates]=await Promise.all([api('runs'),candPromise]);
      if(current===version)formPage(history,null,ideas,candidates);
      return;
    }
    const [history,previous,candidates]=await Promise.all([api('runs'),reuse?api(endpoint+'/'+encodeURIComponent(reuse)):null,candPromise]);
    if(current===version)formPage(history,previous,[],candidates);
  }else{
    return watch(current,endpoint+'/'+encodeURIComponent(id),task=>detail(task,current),error=>{
      page.innerHTML=`${back}<section class="error" role="alert">${esc(error.message)}</section>`;
    });
  }
}

export {fields, scale, screeningSources, sourceInfo};
