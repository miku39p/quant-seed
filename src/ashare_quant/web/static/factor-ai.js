// Keep the latest proposals in this browser tab. Only an explicit save changes the factor library.
let last=null;
let pending=null;
const PRESETS={
  gemini:{name:'Google AI Studio',url:'https://generativelanguage.googleapis.com/v1beta/openai/'},
  // The full endpoint keeps the server from adding its default /v1 prefix.
  deepseek:{name:'DeepSeek',url:'https://api.deepseek.com/chat/completions'},
};

function presetFor(url){
  const base=(url||'').replace(/\/$/,'').replace(/\/chat\/completions$/,'');
  if(base+'/'===PRESETS.gemini.url)return 'gemini';
  if(base==='https://api.deepseek.com'||base==='https://api.deepseek.com/v1')return 'deepseek';
  return 'other';
}

export function selectedIdeas(){
  if(!last)return [];
  return last.items.filter(item=>item.checked&&item.key).map(item=>({
    key:item.key, idea:{model:last.model,demo:last.mode==='demo',source:last.mode==='demo'?'demo':'ai',
      goal:last.goal,reason:item.reason,failure:item.failure,generated:!!item.spec}
  }));
}

function candidateIdea(item){
  return {model:last.model,demo:last.mode==='demo',source:last.mode==='demo'?'demo':'ai',
    goal:last.goal,reason:item.reason,failure:item.failure,generated:true};
}

function suggestion(item,i){
  const id=`aiPick${i}`;
  const candId=item.candidate_id||item.existing_candidate?.id;
  const selectable=!!(item.key||item.spec);
  return `<article class="list aiSuggestion">
    <div class="row">
      ${selectable?`<label class="check"><input type="checkbox" id="${id}" data-ai-pick="${i}" ${item.checked?'checked':''}>
        <b>${esc(item.title)}</b></label>`:`<b>${esc(item.title)}</b>`}
      ${item.spec&&!candId?`<button type="button" class="subtle" data-save-candidate="${i}">加入候选管理</button>`:
        candId?`<a class="subtle" href="#factor/candidates/${candId}">已在候选管理${item.existing_candidate?.screen_count?` · 已筛 ${item.existing_candidate.screen_count} 次`:''}</a>`:''}
    </div>
    ${item.spec?`<p>原始值${item.spec.direction==='high'?'越高':'越低'}，评分越高。</p>`:''}
    <p>${esc(item.reason)}</p>
    <p><b>可能失效的情况</b>　${esc(item.failure)}</p>
    ${item.formula?`<details><summary>评分公式</summary><p>${esc(item.formula)}</p></details>`:''}
  </article>`;
}

export function renderAI(container,config){
  let disabled;
  const draft=pending??last;
  container.innerHTML=`<section class="aiResearch">
    <div class="row"><h2>AI 选因子</h2>
      <button type="button" id="configureAI" aria-haspopup="dialog">配置 AI</button></div>
    <p id="aiProvider"></p>
    <small id="aiConfigNotice" role="status"></small>
    <form id="aiForm">
      <div class="fields studyNames">
        <label>研究方式<select id="aiMode">
          ${choices({select:'从已有因子中挑选',generate:'设计新因子'},draft?.kind??'select')}
        </select></label>
        <label>候选数量<select id="aiCount">${[1,2,3,4,5].map(n=>option(String(n),n+' 个',String(draft?.count??3))).join('')}</select></label>
      </div>
      <label>研究方向<textarea id="aiGoal" rows="3" maxlength="500" required placeholder="例如，寻找市场下跌时波动较小、换手较低的因子">${esc(draft?.goal??'')}</textarea></label>
      <div class="tools">${['下跌时更抗跌','趋势上涨且有成交量配合','缩量后的反转机会'].map(t=>
        `<button type="button" class="subtle" data-example="${t}">${t}</button>`).join('')}</div>
      <p id="aiDisclosure"></p>
      <div class="row list"><small>候选仅代表研究假设，需用本地行情检验。</small>
        <button class="primary" id="askAI" type="submit">开始选因子</button></div>
    </form>
    <p id="aiError" class="error" role="alert"></p>
  </section><div id="aiOutput" aria-live="polite"></div>`;
  const form=$('aiForm'), output=$('aiOutput'), error=$('aiError');
  const controls=[...form.elements];
  const connected=()=>form.isConnected;
  function provider(){
    disabled=config.mode==='unconfigured';
    const demo=config.mode==='demo';
    $('aiProvider').classList.toggle('hint',demo||disabled);
    $('aiProvider').textContent=demo?'本地演示 · 当前展示预设示例，未连接真实模型。':disabled?
      '请点击「配置 AI」选择服务商、填写密钥并选择模型。':`${config.model} · ${PRESETS[presetFor(config.url)]?.name??config.url}`;
  }
  provider();
  $('configureAI').onclick=()=>configureAI(container,updated=>{
    config=opts.factor_ai=updated;
    provider();
    state();
    $('aiConfigNotice').textContent='配置已保存，下次请求使用新设置。';
  });
  function state(){
    const generate=$('aiMode').value==='generate';
    $('aiDisclosure').textContent=config.mode==='demo'||disabled?'':generate?
      '发送研究方向、数量和允许的行情字段及运算符。请勿填写密钥或个人信息。':
      '发送研究方向、数量和因子目录（含自定义因子名称与公式）。不发送持仓、行情或回测结果。';
    $('askAI').textContent=pending?'正在处理…':generate?'生成候选公式':'开始选因子';
    const saving=Boolean(last?.saving||last?.items.some(item=>item.saving));
    $('configureAI').disabled=!!pending||saving;
    controls.forEach(el=>el.disabled=disabled||!!pending||saving);
    output.querySelectorAll('[data-save-candidate]').forEach(el=>el.disabled=!!pending||saving);
    output.querySelectorAll('[data-ai-pick]').forEach(el=>el.disabled=!!pending||saving);
    if(output.querySelector('#aiTransfer'))selection();
  }
  function selection(){
    const n=last.items.filter(item=>item.checked&&(item.key||item.spec)).length;
    const saving=Boolean(last.saving||last.items.some(item=>item.saving));
    $('aiTransfer').disabled=!n||!!pending||saving;
    $('aiTransfer').textContent=n?`带入自动筛选（${n}）`:'带入自动筛选';
  }
  async function syncCandidateCount(){
    if(!$('candidateCount'))return;
    try{
      const rows=await api('factor/candidates');
      if($('candidateCount'))$('candidateCount').textContent=String(rows.length);
    }catch{}
  }
  function draw(){
    if(!last)return;
    output.innerHTML=`<section class="aiResearch">
      <div class="row"><h2>候选因子 · ${last.items.length} 个</h2>
        <small>${last.mode==='demo'?'本地演示':esc(last.model)}</small></div>
      <p>${esc(last.goal)}</p>
      ${last.skipped?`<p>已跳过 ${last.skipped} 个无效、重复或超量的建议。</p>`:''}
      ${last.kind==='generate'?'<p>新公式可先加入候选管理或直接带入自动筛选，通过人工确认后才会进入因子实验。</p>':''}
      ${last.items.map(suggestion).join('')}
      <div class="row list"><small>下一步可调整因子参数、回测区间和筛选规则。</small>
        <button class="primary" type="button" id="aiTransfer">带入自动筛选</button></div>
      <p id="aiSaveError" class="error" role="alert"></p>
    </section>`;
    state();
    $('aiTransfer').onclick=async()=>{
      const batch=last;
      const needSave=batch.items.filter(item=>item.checked&&item.spec&&!item.key);
      if(!needSave.length){location.hash='factor/screen/new/ai';return;}
      batch.saving=true;
      state();
      $('aiSaveError').textContent='';
      let saved=false, saveError='';
      try{
        const result=await api('factor/candidates',{items:needSave.map(item=>({spec:item.spec,idea:candidateIdea(item)}))});
        result.items.forEach((row,idx)=>{
          const resolvedKey=row.lifecycle==='admitted'&&row.factor_key?row.factor_key:row.key;
          needSave[idx].key=resolvedKey;
          needSave[idx].candidate_id=row.id;
          needSave[idx].existing_candidate={id:row.id,key:row.key,lifecycle:row.lifecycle,screen_count:row.screen_count,factor_key:row.factor_key};
        });
        saved=true;
        await syncCandidateCount();
      }catch(err){
        saveError=err.message;
      }finally{
        batch.saving=false;
        if(connected()){
          if(!saved){
            state();
            if(saveError)$('aiSaveError').textContent=saveError;
          }
        }else if($('aiForm')){
          $('aiForm').dispatchEvent(new Event('saved'));
          if(saveError&&$('aiSaveError'))$('aiSaveError').textContent=saveError;
        }
      }
      if(saved&&connected())location.hash='factor/screen/new/ai';
    };
  }
  form.onclick=e=>{
    if(e.target.dataset.example)$('aiGoal').value=e.target.dataset.example;
  };
  $('aiMode').onchange=state;
  output.onchange=e=>{
    const index=e.target.dataset.aiPick;
    if(index===undefined)return;
    last.items[index].checked=e.target.checked;
    selection();
  };
  output.onclick=async e=>{
    const button=e.target.closest('[data-save-candidate]');
    if(!button||button.disabled)return;
    const item=last.items[button.dataset.saveCandidate];
    item.saving=true;
    state();
    $('aiSaveError').textContent='';
    let saveError='';
    try{
      const saved=await api('factor/candidates',{spec:item.spec,idea:candidateIdea(item)});
      const resolvedKey=saved.lifecycle==='admitted'&&saved.factor_key?saved.factor_key:saved.key;
      item.key=resolvedKey;
      item.candidate_id=saved.id;
      item.checked=true;
      item.existing_candidate={id:saved.id,key:saved.key,lifecycle:saved.lifecycle,screen_count:saved.screen_count,factor_key:saved.factor_key};
      await syncCandidateCount();
    }catch(err){
      saveError=err.message;
    }finally{
      item.saving=false;
      if(connected()){
        if(item.candidate_id)draw();
        else state();
        if(saveError)$('aiSaveError').textContent=saveError;
      }else if($('aiForm')){
        $('aiForm').dispatchEvent(new Event('saved'));
        if(saveError&&$('aiSaveError'))$('aiSaveError').textContent=saveError;
      }
    }
  };
  form.addEventListener('saved',draw);
  async function finish(task){
    try{
      await task.promise;
      if(connected()){
        draw();
        output.scrollIntoView({block:'start'});
      }
    }catch(err){
      if(connected())error.textContent=err.message;
    }finally{
      if(pending===task)pending=null;
      if(connected())state();
    }
  }
  form.onsubmit=e=>{
    e.preventDefault();
    if(disabled||pending)return;
    const goal=$('aiGoal').value.trim(),kind=$('aiMode').value,count=Number($('aiCount').value);
    if(!goal){error.textContent='请填写研究方向';return;}
    error.textContent='';
    pending={goal,kind,count,promise:api('factor/ai',{mode:kind,prompt:goal,count,provider:config.url||''}).then(result=>{
      last={...result,goal,kind,count,items:result.items.map(t=>{
        const existing=t.existing_candidate;
        const existingKey=existing?.lifecycle==='admitted'&&existing?.factor_key?existing.factor_key:existing?.key;
        return {...t,key:t.key||existingKey,candidate_id:existing?.id,checked:true};
      })};
    })};
    state();
    finish(pending);
  };
  if(last)draw();else state();
  if(pending)finish(pending);
}


async function configureAI(container,onSave){
  const dialog=document.createElement('dialog');
  dialog.id='aiConfig';
  dialog.setAttribute('aria-labelledby','aiConfigTitle');
  dialog.innerHTML=`<form autocomplete="off">
    <h2 id="aiConfigTitle">配置 AI</h2>
    <label>服务商<select id="aiService">
      <option value="gemini">Gemini（Google AI Studio）</option>
      <option value="deepseek">DeepSeek</option>
      <option value="other">其他（OpenAI 兼容接口）</option>
    </select></label>
    <label id="aiCustomUrl" hidden>API 地址<input id="aiUrl" type="url" maxlength="2048" required placeholder="https://api.example.com/v1" autocapitalize="none" spellcheck="false"></label>
    <label>API Key<input id="aiKey" type="password" maxlength="4096" autocomplete="new-password" spellcheck="false"></label>
    <small id="aiKeyHelp"></small>
    <div class="row list"><b>模型</b>
      <button type="button" id="aiFetchModels">获取模型</button></div>
    <select aria-label="选择模型" id="aiModelList" required></select>
    <input aria-label="模型名称" id="aiModelName" maxlength="100" placeholder="填写完整模型名" autocapitalize="none" spellcheck="false" hidden>
    <button type="button" class="subtle" id="aiModelToggle">手动填写</button>
    <p id="aiConfigMessage" role="status"></p>
    <p>获取模型时会将密钥发送给所选服务商。配置保存在服务器上。</p>
    <div class="row list"><button type="button" id="aiCancel">取消</button>
      <button type="submit" class="primary" id="aiSaveConfig">保存配置</button></div>
  </form>`;
  container.append(dialog);
  const form=dialog.querySelector('form'), url=$('aiUrl'), key=$('aiKey');
  const service=$('aiService'), custom=$('aiCustomUrl');
  const list=$('aiModelList'), manual=$('aiModelName'), toggle=$('aiModelToggle');
  const fetchModels=$('aiFetchModels'), save=$('aiSaveConfig'), message=$('aiConfigMessage');
  const cancel=$('aiCancel'), help=$('aiKeyHelp');
  let initial, busy=false, typing=false;
  const urls={gemini:PRESETS.gemini.url,deepseek:PRESETS.deepseek.url};
  const endpoint=()=>urls[service.value]??url.value.trim();
  const active=()=>dialog.isConnected&&dialog.open;
  const tell=(text,error=false)=>{
    message.textContent=text;
    message.classList.toggle('error',error);
  };
  function update(loading=false){
    busy=loading;
    for(const el of form.elements)el.disabled=el!==cancel&&(busy||!initial||initial.locked);
    custom.hidden=service.value!=='other';
    url.disabled||=custom.hidden;
    list.hidden=typing;
    manual.hidden=!typing;
    list.disabled||=typing;
    manual.disabled||=!typing;
    manual.required=typing;
    toggle.textContent=typing?'从列表选择':'手动填写';
    const keep=initial?.has_key&&endpoint()===initial.url;
    key.required=!keep;
    key.placeholder=keep?'已设置，留空沿用':'请输入 API Key';
    help.textContent=keep?'只换模型时无需重新填写。':initial?.has_key?'更换地址后需重新填写密钥。':'密钥保存后不会回显。';
  }
  function choicesFor(models,selected){
    list.replaceChildren(new Option('请选择模型',''));
    for(const name of models)list.add(new Option(name,name));
    list.value=models.includes(selected)?selected:'';
  }
  cancel.onclick=()=>dialog.close();
  dialog.onclose=()=>{key.value='';dialog.remove();};
  dialog.oncancel=e=>{if(cancel.disabled)e.preventDefault();};
  update(true);
  tell('正在读取配置…');
  dialog.showModal();
  try{
    initial=await api('factor/ai/config');
    if(!active())return;
    // Preserve the exact saved URL so the server can reuse its key.
    const saved=presetFor(initial.url);
    if(saved!=='other')urls[saved]=initial.url;
    service.value=!initial.url&&!initial.locked?'gemini':saved;
    url.value=saved==='other'?initial.url:'';
    choicesFor(initial.model?[initial.model]:[],initial.model);
    tell(initial.locked?'系统环境变量已接管 AI 配置，请在服务端调整。':'',initial.locked);
    update();
    if(!initial.locked)(initial.has_key?fetchModels:custom.hidden?key:url).focus();
  }catch(err){
    tell(err.message,true);
    return;
  }
  function resetModels(){
    const current=endpoint()===initial.url?initial.model:'';
    choicesFor(current?[current]:[],current);
    tell('');
  }
  function changeEndpoint(){
    key.value='';
    manual.value='';
    resetModels();
    update();
  }
  service.onchange=()=>{
    typing=false;
    changeEndpoint();
  };
  url.oninput=changeEndpoint;
  key.oninput=resetModels;
  toggle.onclick=()=>{
    typing=!typing;
    if(typing&&!manual.value)manual.value=list.value;
    update();
    (typing?manual:list).focus();
  };
  const credentials=()=>({url:endpoint(),key:key.value.trim()});
  fetchModels.onclick=async()=>{
    if(busy||!url.reportValidity()||!key.reportValidity())return;
    update(true);
    tell('正在获取模型…');
    try{
      const {models}=await api('factor/ai/models',credentials());
      if(!active())return;
      choicesFor(models,typing?manual.value:list.value);
      if(models.length===1)list.value=models[0];
      typing=false;
      tell(`共 ${models.length} 个模型，请选择支持对话的模型。`);
    }catch(err){
      tell(err.message,true);
    }finally{
      if(active()){
        update();
        (typing?manual:list).focus();
      }
    }
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    if(busy||!initial||initial.locked)return;
    update(true);
    cancel.disabled=true;
    save.textContent='保存中…';
    tell('');
    try{
      const updated=await api('factor/ai/config',{...credentials(),model:typing?manual.value.trim():list.value});
      if(active()){
        dialog.close();
        onSave(updated);
      }
    }catch(err){
      tell(err.message,true);
    }finally{
      cancel.disabled=false;
      save.textContent='保存配置';
      update();
    }
  };
}
