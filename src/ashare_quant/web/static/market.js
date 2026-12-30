'use strict';

function marketSize(bytes){
  return bytes>=2**30?(bytes/2**30).toFixed(2)+' GiB':Math.ceil(bytes/2**20)+' MiB';
}

const autoLabels={success:'成功',failed:'失败',skipped:'已跳过',deferred:'已推迟'};

function showMarket(){
  const panel=$('market');
  panel.textContent='正在读取本地行情…';
  let seq=0,mounted=false,isPinned=false;
  let pillEl,infoEl,taskEl,toggleEl,scheduleInfoEl;
  let lastInfo='',lastTask='',lastSchedule='';

  function ensureLayout(){
    if(mounted&&panel.contains(toggleEl))return;
    panel.innerHTML=`<div class="row"><h2>日线行情</h2><span class="pill"></span></div>
      <div class="marketInfo"></div>
      <div class="marketControls">
        <div class="marketTask"></div>
        <div class="marketSchedule">
          <label class="switch"><input type="checkbox" id="autoUpdate"><span>每日自动更新</span></label>
          <div class="marketScheduleInfo"></div>
        </div>
      </div>`;
    pillEl=panel.querySelector('.pill');
    infoEl=panel.querySelector('.marketInfo');
    taskEl=panel.querySelector('.marketTask');
    toggleEl=panel.querySelector('#autoUpdate');
    scheduleInfoEl=panel.querySelector('.marketScheduleInfo');
    toggleEl.onchange=()=>{
      if(toggleEl.disabled)return;
      refresh({action:'schedule',enabled:toggleEl.checked});
    };
    taskEl.onclick=e=>{
      const button=e.target.closest('button[data-action]');
      if(!button||button.disabled)return;
      const action=button.dataset.action;
      if(action==='cleanup'&&!confirm('清理旧行情快照？仅保留最新行情，历史回测结果不受影响。'))return;
      refresh({action});
    };
    mounted=true;
    lastInfo=lastTask=lastSchedule='';
  }

  function updateDiskText(bytes){
    if(isPinned||bytes==null||!mounted)return;
    const el=panel.querySelector('#marketDiskFree');
    if(el)el.textContent=`磁盘可用 ${marketSize(bytes)}`;
  }

  marketSync=(diskBytes,isBusy,wasBusy)=>{
    if(!panel.isConnected){marketSync=null;return;}
    updateDiskText(diskBytes);
    if(isBusy||wasBusy)refresh();
  };

  async function refresh(body){
    if(!panel.isConnected)return;
    const id=++seq;
    if(body&&mounted){
      if(body.action==='schedule'){
        toggleEl.disabled=true;
      }else{
        for(const button of taskEl.querySelectorAll('button'))button.disabled=true;
        lastTask=''; // Restore controls even if a fast check returns identical markup.
      }
    }
    try{
      const data=body?.action==='schedule'
        ?await api('market',body)
        :(body&&await api('market',body),await api('market'));
      if(!panel.isConnected||id!==seq)return;
      const {local,versions,task,free,pinned,online,sources,pending_cleanup,schedule,disk}=data;
      if(local.last!==opts.last||local.version&&local.version!==opts.snapshot)return navigate();
      isPinned=Boolean(pinned);
      ensureLayout();
      const source=sources.find(s=>s.active);
      const expanded=infoEl.querySelector('details')?.open;
      const busy=['queued','running'].includes(task.state);
      const measured=busy&&task.progress>0;
      const failed=task.state==='failed';
      const latest=task.latest;
      const fresh=Boolean(latest&&local.last&&latest.target<=local.last);
      const message=pinned?'已用 --data 固定本地目录，网页更新已关闭。':
        !online?'更新服务未启动，请检查服务状态。':
        task.action==='check'&&task.state==='success'?'检查完成：'+task.stage:
        task.stage?(task.trigger==='auto'?'自动更新：':'')+task.stage:'';
      const when=t=>new Date(t).toLocaleString('zh-CN',{timeZone:schedule.timezone,month:'2-digit',day:'2-digit',
        hour:'2-digit',minute:'2-digit',hour12:false});
      const last=schedule.last_run;
      const shownFree=!pinned&&lastDiskBytes!=null?lastDiskBytes:free;

      pillEl.className=`pill ${failed?'incomplete':''}`;
      pillEl.textContent=pinned?'固定目录':!online?'服务离线':busy?'处理中':failed?'任务失败':
        !local.last?'待下载':!latest?'尚未检查':fresh?'已是最新':'有新版本';

      const infoHtml=`<div class="marketStats">
          <div><small>本地截止日</small><strong>${esc(local.last||'暂无行情')}</strong>
            <small>${local.days?num(local.days)+' 个交易日':'首次使用请下载'}</small></div>
          <div><small>远端截止日</small><strong>${esc(latest?.target||'—')}</strong>
            <small>${latest?(latest.version!==latest.target?'发布 '+esc(latest.version)+' · ':'')+'下载 '+marketSize(latest.size):'检查后显示'}</small></div>
        </div>
        <div class="row marketMeta"><small>${pinned?'本地目录':esc(source.name)+(source.mode==='full'?' · 全量':' · 增量')}</small>
          <small id="marketDiskFree">磁盘可用 ${marketSize(shownFree)}</small></div>
        <p class="marketDisk">预计更新所需空间 ${marketSize(disk.required_bytes)}${disk.estimated?'（按约 '+marketSize(disk.archive_bytes)+' 的行情包估算）':''}</p>
        ${disk.enough?'':`<p class="marketWarn" role="alert">${esc(disk.warning)}。请清理磁盘后再更新。</p>`}
        ${local.days?`<p>快照 ${esc(local.version)} · ${marketSize(local.size)}<br>交易日历 ${esc(local.first)} 至 ${esc(local.last)}</p>`:''}
        ${versions.length>1?`<details ${expanded?'open':''}><summary>本地有 ${versions.length} 个快照</summary>
          ${versions.map(tag=>`<p>${esc(tag)}${tag===local.version?' · 当前使用':''}</p>`).join('')}</details>`:''}`;
      if(infoHtml!==lastInfo){
        infoEl.innerHTML=infoHtml;
        lastInfo=infoHtml;
      }
      updateDiskText(lastDiskBytes);

      const taskHtml=`${message?`<p class="${failed||!online&&!pinned?'error':''}" role="status">${esc(message)}${measured?' · '+task.progress+'%':''}</p>`:''}
        ${busy?`<progress aria-label="行情更新进度" max="100"${measured?` value="${task.progress}"`:''}></progress>`:''}
        ${task.checked?`<p>上次检查 ${esc(fmt(task.checked))}</p>`:''}
        ${pinned?'':`<div class="marketActions">
          <button data-action="check" ${busy||!online?'disabled':''}>${failed&&task.action==='check'?'重新检查':'检查更新'}</button>
          <button data-action="update" class="primary" ${busy||!online||fresh?'disabled':''}>${failed&&task.action==='update'?'重试更新':local.days?'立即更新':'下载行情'}</button>
        </div>
        ${pending_cleanup&&!busy&&online?'<button data-action="cleanup" class="subtle">清理旧快照</button>':''}
        <p>更新成功后只保留最新行情。旧回测仍可查看，无法再核对原行情或切换基准。${busy?'可以离开此页，任务会继续运行。':''}</p>`}`;
      if(taskHtml!==lastTask){
        taskEl.innerHTML=taskHtml;
        lastTask=taskHtml;
      }

      toggleEl.checked=Boolean(schedule.enabled);
      toggleEl.disabled=Boolean(pinned);
      const scheduleHtml=`<p>${pinned?'已用 --data 固定本地目录，自动更新不可用。':
          `每天 ${esc(schedule.time)}（${esc(schedule.timezone)}），间隔 ${schedule.retry_interval_minutes} 分钟重试 ${schedule.retry_count} 次。`}</p>
        ${schedule.enabled&&schedule.next_run?`<p>下次计划更新 ${esc(when(schedule.next_run))}</p>`:''}
        ${last?`<p>最近自动更新 ${esc(when(last.time))} · ${esc(autoLabels[last.state]||last.state)}：${esc(last.stage)}</p>`:''}
        ${schedule.enabled&&!online&&!pinned?'<p class="error">更新服务未启动，自动更新不会执行。</p>':''}`;
      if(scheduleHtml!==lastSchedule){
        scheduleInfoEl.innerHTML=scheduleHtml;
        lastSchedule=scheduleHtml;
      }

      // A quick check can finish before /jobs ever sees it. Remember the busy
      // state so the next idle poll fetches the final /market result.
      if(busy&&online&&!marketBusy){
        marketBusy=true;
        schedulePoll();
      }
    }catch(e){
      if(!panel.isConnected||id!==seq)return;
      mounted=false;
      panel.innerHTML=`<p class="error" role="alert">${esc(e.message)}</p><button>刷新状态</button>`;
      panel.querySelector('button').onclick=()=>refresh();
    }
  }
  refresh();
}
