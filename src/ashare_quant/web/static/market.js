'use strict';

function marketSize(bytes){
  return bytes>=2**30?(bytes/2**30).toFixed(2)+' GiB':Math.ceil(bytes/2**20)+' MiB';
}

function showMarket(){
  const panel=$('market');
  panel.textContent='正在读取本地行情…';
  async function refresh(action){
    if(!panel.isConnected)return;
    for(const button of panel.querySelectorAll('button'))button.disabled=true;
    try{
      if(action)await api('market',{action});
      const {local,versions,task,free,pinned,online,sources,pending_cleanup}=await api('market');
      if(!panel.isConnected)return;
      if(local.last!==opts.last||local.version&&local.version!==opts.snapshot)return navigate();
      const source=sources.find(s=>s.active);
      const expanded=panel.querySelector('details')?.open;
      const busy=['queued','running'].includes(task.state);
      const failed=task.state==='failed';
      const latest=task.latest;
      const fresh=latest&&local.last&&latest.version<=local.last;
      const message=pinned?'已用 --data 固定本地目录，网页更新已关闭。':
        !online?'更新服务未启动，请检查服务状态。':busy||failed||task.action==='update'||task.action==='cleanup'?task.stage:'';
      panel.innerHTML=`<div class="row"><h2>日线行情</h2>
        <span class="pill ${failed?'incomplete':''}">${pinned?'固定目录':!online?'服务离线':busy?'处理中':failed?'任务失败':
          !local.last?'待下载':!latest?'尚未检查':fresh?'已是最新':'有新版本'}</span></div>
        <div><div class="marketStats">
          <div><small>本地截止日</small><strong>${esc(local.last||'暂无行情')}</strong>
            <small>${local.days?num(local.days)+' 个交易日':'首次使用请下载'}</small></div>
          <div><small>远端版本</small><strong>${esc(latest?.version||'—')}</strong>
            <small>${latest?'下载 '+marketSize(latest.size):'检查后显示'}</small></div>
        </div>
        <div class="row marketMeta"><small>${pinned?'本地目录':esc(source.name)+(source.mode==='full'?' · 全量':' · 增量')}</small>
          <small>磁盘可用 ${marketSize(free)}</small></div>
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
        <p>更新成功后只保留最新行情。旧回测仍可查看，无法再核对原行情或切换基准。${busy?'可以离开此页，任务会继续运行。':''}</p>`}</div>`;
      for(const button of panel.querySelectorAll('button'))button.onclick=()=>{
        const action=button.dataset.action;
        if(action==='cleanup'&&!confirm('清理旧行情快照？仅保留最新行情，历史回测结果不受影响。'))return;
        refresh(action);
      };
      if(busy&&online)setTimeout(()=>refresh(),1200);
    }catch(e){
      panel.innerHTML=`<p class="error" role="alert">${esc(e.message)}</p><button>刷新状态</button>`;
      panel.querySelector('button').onclick=()=>refresh();
    }
  }
  refresh();
}
