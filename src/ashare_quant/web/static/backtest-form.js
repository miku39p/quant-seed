'use strict';

const costNames={open_cost:'买入费率',close_cost:'卖出费率',min_cost:'最低费用（元）',
  slippage_bps:'滑点（基点）',min_slippage_ticks:'最小滑点档数',max_participation:'成交额上限比例'};
const defaultModel=()=>opts.models.momentum?'momentum':Object.keys(opts.models)[0];
function initialCase(){
  return {portfolio:{universe:'csi300',exposure:0.95,interval:20},
    strategies:[{name:defaultModel(),weight:1,count:10}]};
}
const option=(key,name,value)=>`<option value="${esc(key)}" ${key===value?'selected':''}>${esc(name)}</option>`;
const choices=(list,value)=>Object.entries(list).map(([k,v])=>option(k,v,value)).join('');
const input=(name,title,val,attrs='type="number" min="1"')=>
  `<label>${esc(title)}<input required name="${esc(name)}" value="${esc(val)}" ${attrs}></label>`;
const decimal='type="number" step="any" min="0"';
const ratio=decimal+' max="1"';
const button=(action,text)=>`<button type="button" data-edit="${action}">${text}</button>`;
function modelOptions(name){
  const missing=Object.hasOwn(opts.models,name)?'':option('',name+'（不可用，请重新选择）','');
  return missing+Object.entries(opts.models).map(([k,m])=>option(k,m.title,name)).join('');
}
function params(name,values={},model=opts.models[name]){
  if(!model)return '';
  return Object.entries(model.parameters).map(([key,p])=>{
    const supplied=Object.hasOwn(values,key);
    const items=p.enum??(p.type==='boolean'?[true,false]:null);
    const v=supplied?values[key]:p.default??items?.[0]??p.minimum??'';
    const attrs=`data-param="${esc(key)}" ${supplied?'data-keep':''} required`;
    let control;
    if(items){
      const choices=items.map(item=>option(String(item),item===true?'是':item===false?'否':item,String(v)));
      if(!items.some(item=>String(item)===String(v)))choices.unshift(option('','请重新选择',''));
      control=`<select ${attrs}>${choices.join('')}</select>`;
    }else{
      const limits=['minimum','maximum'].map(k=>p[k]==null?'':k.slice(0,3)+'="'+esc(p[k])+'"').join(' ');
      const type=p.type==='string'?'type="text"':`type="number" ${limits} step="${p.type==='integer'?1:'any'}"`;
      control=`<input ${attrs} ${type} value="${esc(v)}">`;
    }
    return `<label>${esc(p.title||key)}${control}${p.description?`<small>${esc(p.description)}</small>`:''}</label>`;
  }).join('');
}
function readParams(signal,model=opts.models[signal.querySelector('[name=model]').value]){
  return Object.fromEntries([...signal.querySelectorAll('[data-param]')].map(el=>{
    const key=el.dataset.param, type=model.parameters[key].type;
    return [key,type==='boolean'?el.value==='true':type==='string'?el.value:Number(el.value)];
  }));
}
function strategyMeta(name){
  const m=opts.models[name];
  if(!m)return '';
  return [m.style?'<span class="pill">'+esc(m.style)+'</span> ':'',esc(m.description||''),
    m.formula?'<br><strong>评分公式</strong> <code>'+esc(m.formula)+'</code>':'',
    m.logic?'<br>'+esc(m.logic):'',m.risk?'<br>风险提示：'+esc(m.risk):''].join('');
}
function signal(s){
  return `<div class="signal"><div class="row"><select aria-label="策略类型" name="model" data-missing="${esc(s.name)}" required>
    ${modelOptions(s.name)}</select>
    ${button('deleteSignal','移除')}</div>
    <p class="strategyHint">${strategyMeta(s.name)}</p><div class="fields">
    ${input('weight','基础权重（0 至 1）',s.weight,ratio)}${input('count','持股数',s.count)}
    <div class="params">${params(s.name,s.params)}</div></div></div>`;
}
function updateSignal(select,values){
  const el=select.closest('.signal'), name=select.value;
  el.querySelector('.strategyHint').innerHTML=strategyMeta(name);
  el.querySelector('.params').innerHTML=params(name,values);
}
let loadingModelsFor;
async function refreshModels(){
  if($('gridFields')||$('screenSource'))return; // The analysis form uses a fixed source portfolio.
  const current=version;
  if(loadingModelsFor===current)return;
  loadingModelsFor=current;
  let next;
  try{
    next=await api('models',undefined,undefined,{priority:'low',signal:pollRequests.next('models')});
  }catch(error){
    if(isAbortError(error))return;
    throw error;
  }finally{
    if(loadingModelsFor===current)loadingModelsFor=undefined;
  }
  if(current!==version)return;
  const previous=opts.models;
  Object.assign(opts,next);
  if(!$('form')){
    if($('noModels')&&opts.last&&Object.keys(next.models).length)return navigate();
    return;
  }
  $('modelWarnings').textContent=next.warnings.join(' ');
  if(JSON.stringify(previous)===JSON.stringify(next.models))return;
  for(const select of $('form').querySelectorAll('[name=model]')){
    const name=select.value||select.dataset.missing;
    select.innerHTML=modelOptions(name);
    if(!select.value){
      select.dataset.missing=name;
      continue;
    }
    if(JSON.stringify(previous[name])===JSON.stringify(next.models[name]))continue;
    const block=select.closest('.signal');
    const kept=Object.fromEntries([...block.querySelectorAll('[data-keep]')].map(el=>[el.dataset.param,el.value]));
    updateSignal(select,kept);
  }
  totals();
}
function portfolio(k,c){
  const p=c.portfolio;
  const sigSnap=c.signal_risk?esc(JSON.stringify(c.signal_risk)):'';
  const accSnap=c.account_risk?esc(JSON.stringify(c.account_risk)):'';
  return `<section class="case" data-signal-risk="${sigSnap}" data-account-risk="${accSnap}"><div class="row"><h2>账户方案</h2>${button('deleteCase','移除方案')}</div>
    <div class="fields">${input('key','方案名',k,'type="text" maxlength="64" pattern="[a-z][a-z0-9_]*"')}
    <label>股票池<select name="universe">${choices(opts.universes,p.universe)}</select></label>
    ${input('interval','调仓间隔（交易日）',p.interval)}
    ${input('exposure','仓位（0 至 1）',p.exposure,ratio)}
    <label>信号风控<select name="signal_risk">${riskSelectHtml('signal',c.signal_risk,opts.risk_presets)}</select></label>
    <label>账户风控<select name="account_risk">${riskSelectHtml('account',c.account_risk,opts.risk_presets)}</select></label></div>
    <div class="allocation" hidden>
      <div class="fields">
        <label>资金分配<select name="allocation">${choices(allocationMethods,p.allocation?.method||'fixed')}</select></label>
        ${input('allocationWindow','回看交易日（10–252）',p.allocation?.window??60,'type="number" min="10" max="252"')}
        ${input('strength','动态占比（1–95%）',p.allocation?.strength??80,'type="number" min="1" max="95"')}
      </div>
      <p class="allocationHint"></p>
    </div>
    <div class="signals">${c.strategies.map(signal).join('')}</div>
    <div class="row"><div class="tools">${button('addSignal','＋ 添加策略')}${button('equalWeights','平分权重')}</div><small class="sum"></small></div></section>`;
}
function totals(){
  const configs=[...document.querySelectorAll('.case')].map(el=>({
    portfolio:{universe:el.querySelector('[name=universe]').value},
    strategies:[...el.querySelectorAll('[name=model]')].map(select=>({name:select.value}))
  }));
  $('runName').placeholder=defaultRunName(configs);
  const addCase=$('form').querySelector('[data-edit=addCase]');
  addCase.disabled=configs.length>=opts.max_cases;
  addCase.textContent=addCase.disabled?`已达 ${opts.max_cases} 个方案上限`:'＋ 添加对比方案';
  document.querySelectorAll('.case').forEach((el,i)=>{
    const addSignal=el.querySelector('[data-edit=addSignal]');
    addSignal.disabled=configs[i].strategies.length>=opts.max_strategies;
    addSignal.textContent=addSignal.disabled?`已达 ${opts.max_strategies} 个策略上限`:'＋ 添加策略';
    const multi=configs[i].strategies.length>1;
    el.querySelector('[data-edit=equalWeights]').hidden=!multi;
    const controls=el.querySelector('.allocation');
    controls.hidden=!multi;
    const method=controls.querySelector('select').value;
    const dynamic=multi&&method!=='fixed';
    for(const field of controls.querySelectorAll('input')){
      field.disabled=!dynamic;
      field.closest('label').hidden=!dynamic;
    }
    const hint=controls.querySelector('.allocationHint');
    hint.hidden=!dynamic;
    hint.textContent=(method==='minimum_variance'?'用历史波动和相关性估算组合方差，选择方差最小的多头权重。':'按历史波动率的倒数分配，波动越低的策略占比越高。')+
      '动态占比以外的部分按下方基础权重分配。共同有效样本不足 80% 或波动接近零时，全部使用基础权重。';
    const sum=[...el.querySelectorAll('[name=weight]')].reduce((s,i)=>s+Number(i.value),0);
    const label=el.querySelector('.sum');
    label.textContent='权重合计 '+(sum*100).toFixed(2)+'%';
    label.classList.toggle('error',Math.abs(sum-1)>1e-9);
  });
}
function periodRow(start='',end='',removable=true){
  const attrs=`type="date" min="${esc(opts.first)}" max="${esc(opts.last)}"`;
  return `<div class="periodRow">
    ${removable?'<div class="row"><b></b><button type="button" class="subtle" data-edit="removePeriod">移除</button></div>':''}
    <div class="periodDates">${input('start','开始日期',start,attrs)}${input('end','结束日期',end,attrs)}</div>
    <div class="periodError" hidden><p class="error" role="alert"></p>
      <button type="button" class="subtle" data-edit="fixDates" hidden></button></div></div>`;
}
function readPeriods(){
  return [...$('periods').children].map(row=>({
    start:row.querySelector('[name=start]').value,end:row.querySelector('[name=end]').value
  }));
}
function showPeriodError(row,message='',fields=['start','end'],fix=''){
  const box=row.querySelector('.periodError'), action=box.querySelector('button');
  box.hidden=!message;
  box.querySelector('p').textContent=message;
  action.hidden=!fix;
  action.textContent=fix;
  for(const field of row.querySelectorAll('input')){
    if(message&&fields.includes(field.name))field.setAttribute('aria-invalid','true');
    else field.removeAttribute('aria-invalid');
  }
}
function checkPeriod(row,required){
  const start=row.querySelector('[name=start]'),end=row.querySelector('[name=end]');
  const a=start.value,b=end.value;
  if(a&&b&&a>b){
    showPeriodError(row,'开始日期不能晚于结束日期。',['start','end'],'交换日期');
  }else if((a&&a<opts.first)||(b&&b<opts.first)){
    showPeriodError(row,'行情从 '+opts.first+' 开始，请调整日期。',
      [start,end].filter(el=>el.value&&el.value<opts.first).map(el=>el.name));
  }else if(a>opts.last||b>opts.last){
    const fields=a>opts.last?['start','end']:['end'];
    showPeriodError(row,'行情只到 '+opts.last+'，请调整'+(a>opts.last?'起止':'结束')+'日期。',fields,
      a>opts.last?'':'改为行情截止日');
  }else if(required&&(!a||!b)){
    const missing=[start,end].filter(el=>!el.value);
    showPeriodError(row,'请选择'+(!a&&!b?'起止':!a?'开始':'结束')+'日期。',missing.map(el=>el.name));
  }else{
    showPeriodError(row);
    return true;
  }
  return false;
}
function checkPeriods(){
  const invalid=[...$('periods').children].filter(row=>!checkPeriod(row,true));
  if(invalid.length)invalid[0].scrollIntoView({block:'center'});
  return !invalid.length;
}
function periodPreview(){
  const rows=[...$('periods').children];
  rows.forEach((row,i)=>{
    if($('splitYears')){
      row.querySelector('.row').hidden=rows.length===1;
      row.querySelector('b').textContent='第 '+(i+1)+' 段';
      row.querySelector('[data-edit=removePeriod]').setAttribute('aria-label','移除第 '+(i+1)+' 段');
    }
    const id='periodError'+i;
    row.querySelector('.periodError p').id=id;
    for(const el of row.querySelectorAll('input'))el.setAttribute('aria-describedby',id);
    checkPeriod(row,$('form').dataset.checked==='1');
  });
  if($('splitYears')){
    $('splitYears').hidden=rows.length!==1;
    if($('screenSource'))$('form').dispatchEvent(new Event('periodchange'));
    else previewBatch();
  }
}
function splitYears(){
  if(!checkPeriods())return;
  const [{start,end}]=readPeriods();
  if(start.slice(0,4)===end.slice(0,4))throw Error('当前区间只覆盖一个自然年，请先把开始日期调到更早的年份');
  const periods=[];
  for(let y=+start.slice(0,4);y<=+end.slice(0,4);y++){
    const from=y+'-01-01', to=y+'-12-31';
    periods.push(periodRow(from<start?start:from,to>end?end:to));
  }
  $('periods').innerHTML=periods.join('');
}

function periodFields(periods){
  return `<div class="row periodHeader"><h2>时间区间分析</h2>
      <button type="button" class="subtle" id="splitYears" data-edit="splitYears">按自然年拆分</button></div>
    <div id="periods">${periods.map(p=>periodRow(p.start,p.end)).join('')}</div>
    <button type="button" class="subtle" data-edit="addPeriod">＋ 添加区间</button>`;
}
function buildForm(r){
  if(!opts.last||!Object.keys(opts.models).length){
    page.innerHTML=`<section id="noModels">请先在 <a href="#data">数据管理</a> 下载行情，并确认服务器上已有策略。${esc(opts.warnings?.join(' '))}</section>`;
    return;
  }
  if(r?.cases.length>opts.max_cases){
    page.innerHTML=`<h1>选择要复用的方案</h1><section>
      <p>原回测有 ${r.cases.length} 个方案，每次可选 1 至 ${opts.max_cases} 个。原记录会保留。</p>
      ${r.cases.map(c=>`<label class="check"><input type="checkbox">${esc(c.key)}</label>`).join('')}
      <button class="primary" id="reuseCases" disabled>继续新建回测</button></section>`;
    const boxes=[...page.querySelectorAll('input')], next=$('reuseCases');
    for(const box of boxes)box.onchange=()=>{
      const count=boxes.filter(b=>b.checked).length;
      next.disabled=!count;
      for(const b of boxes)b.disabled=!b.checked&&count>=opts.max_cases;
    };
    next.onclick=()=>buildForm({...r,cases:r.cases.filter((_,i)=>boxes[i].checked)});
    return;
  }
  const o=r?.options??{};
  const yearStart=opts.last.slice(0,4)+'-01-01';
  const dates=o.periods?.[0]??o;
  const start=dates.start??(opts.first>yearStart?opts.first:yearStart);
  page.innerHTML=`<a class="back" href="#history">← 返回回测管理</a><h1>新建回测</h1><p>行情快照 ${esc(opts.snapshot)} · ${esc(opts.first)} 至 ${esc(opts.last)}</p>
    <p class="error" id="modelWarnings">${esc(opts.warnings?.join(' '))}</p>
    <form id="form" novalidate><section class="runSettings"><h2>回测设置</h2>
    <label class="nameField">回测名称 <small>留空自动命名</small>
      <input type="text" name="name" id="runName" maxlength="80" value="${esc(r?.retryName)}" autocomplete="off">
    </label>
    <div class="cashField">${input('cash','每户初始资金（元）',o.cash??1000000,decimal)}</div>
    <div id="periods">${periodRow(start,dates.end??opts.last,false)}</div>
    ${o.periods?.length>1?'<small>已带入第 1 段日期。多段对比请使用「稳健性分析」。</small>':''}
    <p>每次最多 ${opts.max_cases} 个方案，各自独立运行。每个方案最多 ${opts.max_strategies} 个策略，权重合计需为 100%。</p>
    ${r?'<p>使用当前行情快照与交易规则。</p>':''}</section>
    <div id="cases"></div><div class="tools title">${button('addCase','＋ 添加对比方案')}</div>
    <details class="panel"><summary>交易成本与成交设置</summary><div class="fields cost">
    ${Object.entries(costNames).map(([k,label])=>input(k,label,o[k]??opts.trading[k],k==='min_slippage_ticks'?'type="number" min="0"':decimal)).join('')}
    </div><p>费率使用小数，0.0005 表示 0.05%。成交额上限比例为 0 时关闭。</p></details>
    <p class="error" id="submitError" role="alert"></p>
    <div class="row submit"><small>按提交顺序执行，关闭网页后回测会继续。</small>
    <button class="primary" type="submit">开始回测 →</button></div></form>`;
  const entries=r?r.cases.map(c=>[c.key,c.config]):[['case1',initialCase()]];
  $('cases').innerHTML=entries.map(([k,c])=>portfolio(k,c)).join('');
  if($('cases'))totals();
  periodPreview();
  $('form').oninput=$('form').onchange=e=>{
    $('submitError').textContent='';
    if(e.target.type==='date'){
      checkPeriod(e.target.closest('.periodRow'),e.target.form.dataset.checked==='1');
      return;
    }
    e.target.removeAttribute('aria-invalid');
    e.target.parentElement.querySelector('.fieldError')?.remove();
    if(e.target.hasAttribute('data-param'))e.target.dataset.keep='';
    if(e.type==='change'&&e.target.name==='model')updateSignal(e.target);
    totals();
  };
  $('form').onsubmit=postForm;
}
function edit(b){
  $('submitError').textContent='';
  const el=b.closest('.case');
  const group=document.querySelectorAll('.case');
  switch(b.dataset.edit){
    case 'fixDates':{
      const row=b.closest('.periodRow');
      const start=row.querySelector('[name=start]'),end=row.querySelector('[name=end]');
      if(start.value&&end.value&&start.value>end.value)[start.value,end.value]=[end.value,start.value];
      else if(end.value>opts.last)end.value=opts.last;
      checkPeriod(row,true);
      return;
    }
    case 'addPeriod':
      $('periods').insertAdjacentHTML('beforeend',periodRow());
      break;
    case 'removePeriod':
      if($('periods').children.length>1)b.closest('.periodRow').remove();
      break;
    case 'splitYears':splitYears();break;
    case 'addCase':{
      let i=group.length+1;
      while([...document.getElementsByName('key')].some(n=>n.value==='case'+i))i++;
      $('cases').insertAdjacentHTML('beforeend',portfolio('case'+i,initialCase()));
      break;
    }
    case 'deleteCase':
      if(group.length===1)throw Error('至少保留一个方案');
      el.remove();break;
    case 'equalWeights':{
      const fields=el.querySelectorAll('[name=weight]');
      for(const field of fields)field.value=1/fields.length;
      break;
    }
    case 'addSignal':{
      el.querySelector('.signals').insertAdjacentHTML('beforeend',signal({name:defaultModel(),weight:0,count:10}));
      break;
    }
    case 'deleteSignal':
      if(el.querySelectorAll('.signal').length===1)throw Error('至少保留一个策略');
      b.closest('.signal').remove();
  }
  if($('cases'))totals();
  periodPreview();
}
// Validate explicitly so mobile browsers cannot suppress submit without showing the reason.
function checkFields(form){
  const field=form.querySelector('input:invalid,select:invalid');
  if(!field)return true;
  const panel=field.closest('details');
  if(panel)panel.open=true;
  const v=field.validity;
  const message=v.badInput?'请输入有效数值。':v.valueMissing?'请填写或选择此项。':
    v.patternMismatch?'方案名请以小写字母开头，只用小写字母、数字和下划线。':
    v.rangeUnderflow?'不能小于 '+field.min+'。':v.rangeOverflow?'不能大于 '+field.max+'。':
    v.stepMismatch?'请输入整数。':field.validationMessage;
  field.setAttribute('aria-invalid','true');
  const error=field.parentElement.querySelector('.fieldError')||document.createElement('p');
  error.className='fieldError error';
  error.setAttribute('role','alert');
  error.textContent=message;
  field.after(error);
  field.scrollIntoView({block:'center'});
  return false;
}
async function postForm(event){
  event.preventDefault();
  const form=event.target, submit=form.querySelector('[type=submit]');
  if(submit.disabled)return;
  notice();
  $('submitError').textContent='';
  form.dataset.checked='1';
  if(!checkPeriods()||!checkFields(form))return;
  submit.disabled=true;
  submit.textContent="正在提交…";
  try{
    const fd=new FormData(form);
    const config={version:1,cases:Object.create(null)};
    for(const el of form.querySelectorAll('.case')){
      const value=k=>el.querySelector('[name='+k+']').value;
      const key=value('key');
      if(Object.hasOwn(config.cases,key))throw Error('方案名重复，请修改');
      const portfolio={universe:value('universe'),interval:+value('interval'),exposure:+value('exposure')};
      const strategies=[...el.querySelectorAll('.signal')].map(s=>{
        const val=k=>s.querySelector('[name='+k+']').value;
        const params=readParams(s);
        return {name:val('model'),weight:+val('weight'),count:+val('count'),params};
      });
      if(strategies.length>1&&value('allocation')!=='fixed'){
        portfolio.allocation={method:value('allocation'),window:+value('allocationWindow'),strength:+value('strength')};
      }
      const caseObj={portfolio,strategies};
      const sigVal=value('signal_risk');
      if(sigVal==='__snapshot__' && el.dataset.signalRisk) caseObj.signal_risk=JSON.parse(el.dataset.signalRisk);
      else if(sigVal) caseObj.signal_risk={preset_id:Number(sigVal)};
      const accVal=value('account_risk');
      if(accVal==='__snapshot__' && el.dataset.accountRisk) caseObj.account_risk=JSON.parse(el.dataset.accountRisk);
      else if(accVal) caseObj.account_risk={preset_id:Number(accVal)};
      config.cases[key]=caseObj;
    }
    const trading=Object.fromEntries(Object.keys(costNames).map(k=>[k,Number(fd.get(k))]));
    const name=fd.get('name').trim()||$('runName').placeholder;
    await enqueue({name,config,snapshot:opts.snapshot,...readPeriods()[0],cash:+fd.get('cash'),trading},form);
    if(form.isConnected)location.hash='jobs';
  }catch(e){
    if(!form.isConnected)return;
    submit.disabled=false;
    submit.textContent="开始回测 →";
    const row=$('periods').children[e.period-1];
    if(row){
      showPeriodError(row,e.message);
      row.scrollIntoView({block:'center'});
    }else{
      $('submitError').textContent=e.message||'提交失败，请重试';
      $('submitError').scrollIntoView({block:'nearest'});
    }
  }
}
function requestId(){
  if(crypto.randomUUID)return crypto.randomUUID();
  const bytes=crypto.getRandomValues(new Uint8Array(16));
  bytes[6]=(bytes[6]&15)|64;
  bytes[8]=(bytes[8]&63)|128;
  return Array.from(bytes,(n,i)=>([4,6,8,10].includes(i)?'-':'')+n.toString(16).padStart(2,'0')).join('');
}
async function enqueue(payload,el,endpoint='jobs'){
  const raw=JSON.stringify(payload);
  if(el.lastPayload!==raw){
    el.lastPayload=raw;
    el.requestKey=requestId();
  }
  return api(endpoint,payload,el.requestKey);
}
