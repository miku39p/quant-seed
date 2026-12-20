'use strict';

function marketSize(bytes){
  return bytes>=2**30?(bytes/2**30).toFixed(2)+' GiB':Math.ceil(bytes/2**20)+' MiB';
}

const autoLabels={success:'成功',failed:'失败',skipped:'已跳过',deferred:'已推迟'};

function showMarket(){
  const panel=$('market');
  panel.textContent='正在读取本地行情…';
  async function refresh(body){
    if(!panel.isConnected)return;
    for(const control of panel.querySelectorAll('button,input'))control.disabled=true;
    try{
      if(body)await api('market',body);
      const {local,versions,task,validation:savedValidation,free,pinned,online,sources,pending_cleanup,schedule,disk}=await api('market');
      if(!panel.isConnected)return;
      if(local.last!==opts.last||local.version&&local.version!==opts.snapshot)return navigate();
      const source=sources.find(s=>s.active);
      const selectableSources=sources.filter(s=>s.selectable!==false);
      const expanded=panel.querySelector('details')?.open;
      const busy=['queued','running'].includes(task.state);
      const failed=task.state==='failed';
      const validation=task.validation||(failed&&task.action==='update'?null:savedValidation);
      const latest=task.latest;
      const fresh=Boolean(latest&&local.last&&latest.target<=local.last);
      const latestMeta=latest?((latest.version!==latest.target?'发布 '+esc(latest.version)+' · ':'')
        +(source?.mode==='incremental'?(latest.size?'预计增量 '+marketSize(latest.size):'增量更新'):'下载 '+marketSize(latest.size))):'检查后显示';
      const message=pinned?'已用 --data 固定本地目录，网页更新已关闭。':
        !online?'更新服务未启动，请检查服务状态。':busy||failed||task.action==='update'||task.action==='cleanup'?
          (task.trigger==='auto'?'自动更新：':'')+task.stage:'';
      const when=t=>new Date(t).toLocaleString('zh-CN',{timeZone:schedule.timezone,month:'2-digit',day:'2-digit',
        hour:'2-digit',minute:'2-digit',hour12:false});
      const last=schedule.last_run;
      panel.innerHTML=`<div class="row"><h2>日线行情</h2>
        <span class="pill ${failed?'incomplete':''}">${pinned?'固定目录':!online?'服务离线':busy?'处理中':failed?'任务失败':
          !local.last?'待下载':!latest?'尚未检查':fresh?'已是最新':'有新版本'}</span></div>
        <div><div class="marketStats">
          <div><small>本地截止日</small><strong>${esc(local.last||'暂无行情')}</strong>
            <small>${local.days?num(local.days)+' 个交易日':'首次使用请下载'}</small></div>
          <div><small>远端截止日</small><strong>${esc(latest?.target||'—')}</strong>
            <small>${latestMeta}</small></div>
        </div>
        <div class="row marketMeta"><small>${pinned?'本地目录':esc(source?.name||'未配置')+(source?.mode==='full'?' · 全量':source?.mode==='dual'?' · 双来源':' · 增量')}</small>
          <small>磁盘可用 ${marketSize(free)}</small></div>
        ${pinned?'':`<div class="marketSources"><small>行情来源</small><div class="sourceChoices">${selectableSources.map(item=>
          `<label><input class="marketSource" type="checkbox" value="${esc(item.id)}" ${item.selected?'checked':''} ${busy?'disabled':''}>${esc(item.name)}</label>`).join('')}</div>
          <small>勾选多个来源时，Tushare 生成增量候选，GitHub 等全量来源负责校验。</small></div>`}
        ${source?.mode==='dual'?`<p class="marketValidation">双来源校验：${validation?validation.status==='passed'?'已通过':validation.status==='failed'?'未通过':'未执行':'更新时执行'}${validation?` · ${num(validation.overlap_days)} 个重叠交易日 · ${num(validation.compared)} 个字段`:'。GitHub 用于校验，Tushare 用于增量'}${validation?.samples?.[0]?`<br>首个差异 ${esc(validation.samples[0].code)} · ${esc(validation.samples[0].field)} · ${esc(validation.samples[0].date)}`:''}</p>`:''}
        <p class="marketDisk">预计更新所需空间 ${marketSize(disk.required_bytes)}${disk.estimated?'（按约 '+marketSize(disk.archive_bytes)+' 的行情包估算）':''}</p>
        ${disk.enough?'':`<p class="marketWarn" role="alert">${esc(disk.warning)}。请清理磁盘后再更新。</p>`}
        ${local.days?`<p>快照 ${esc(local.version)} · ${marketSize(local.size)}<br>交易日历 ${esc(local.first)} 至 ${esc(local.last)}</p>`:''}
        ${versions.length>1?`<details ${expanded?'open':''}><summary>本地有 ${versions.length} 个快照</summary>
          ${versions.map(tag=>`<p>${esc(tag)}${tag===local.version?' · 当前使用':''}</p>`).join('')}</details>`:''}
        </div><div class="marketControls">
        ${message?`<p class="${failed||!online&&!pinned?'error':''}" role="status">${esc(message)}${busy?' · '+task.progress+'%':''}</p>`:''}
        ${busy?`<progress aria-label="行情更新进度" max="100" value="${task.progress}"></progress>`:''}
        ${task.checked?`<p>上次检查 ${esc(fmt(task.checked))}</p>`:''}
        ${pinned?'':`<div class="marketActions">
          <button data-action="check" ${busy||!online?'disabled':''}>${failed&&task.action==='check'?'重新检查':'检查更新'}</button>
          <button data-action="update" class="primary" ${busy||!online||fresh?'disabled':''}>${failed&&task.action==='update'?'重试更新':local.days?'立即更新':'下载行情'}</button>
        </div>
        ${pending_cleanup&&!busy&&online?'<button data-action="cleanup" class="subtle">清理旧快照</button>':''}
        <p>更新成功后只保留最新行情。旧回测仍可查看，无法再核对原行情或切换基准。${busy?'可以离开此页，任务会继续运行。':''}</p>`}
        <div class="marketSchedule">
          <label class="switch"><input type="checkbox" id="autoUpdate" ${schedule.enabled?'checked':''} ${pinned?'disabled':''}>
            <span>每日自动更新</span></label>
          <p>${pinned?'已用 --data 固定本地目录，自动更新不可用。':
            `每天 ${esc(schedule.time)}（${esc(schedule.timezone)}），间隔 ${schedule.retry_interval_minutes} 分钟重试 ${schedule.retry_count} 次。`}</p>
          ${schedule.enabled&&schedule.next_run?`<p>下次计划更新 ${esc(when(schedule.next_run))}</p>`:''}
          ${last?`<p>最近自动更新 ${esc(when(last.time))} · ${esc(autoLabels[last.state]||last.state)}：${esc(last.stage)}</p>`:''}
          ${schedule.enabled&&!online&&!pinned?'<p class="error">更新服务未启动，自动更新不会执行。</p>':''}
        </div></div>`;
      for(const button of panel.querySelectorAll('button'))button.onclick=()=>{
        const action=button.dataset.action;
        if(action==='cleanup'&&!confirm('清理旧行情快照？仅保留最新行情，历史回测结果不受影响。'))return;
        refresh({action});
      };
      const toggle=panel.querySelector('#autoUpdate');
      if(!pinned)toggle.onchange=()=>refresh({action:'schedule',enabled:toggle.checked});
      for(const input of panel.querySelectorAll('.marketSource'))input.onchange=()=>{
        const providers=[...panel.querySelectorAll('.marketSource:checked')].map(item=>item.value);
        if(!providers.length){input.checked=true;return;}
        refresh({action:'sources',providers});
      };
      if(busy&&online)setTimeout(()=>refresh(),1200);
    }catch(e){
      panel.innerHTML=`<p class="error" role="alert">${esc(e.message)}</p><button>刷新状态</button>`;
      panel.querySelector('button').onclick=()=>refresh();
    }
  }
  refresh();
}
