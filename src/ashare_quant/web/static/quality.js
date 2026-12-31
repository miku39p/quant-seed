'use strict';

const qualityFields={open:'开盘价',high:'最高价',low:'最低价',close:'收盘价',volume:'成交量',amount:'成交额',factor:'复权因子'};
const qualityHelp={
  high:'最高价是这只股票当天成交过的最高价格。',
  low:'最低价是这只股票当天成交过的最低价格。',
  open:'开盘价是这只股票当天开盘时的价格。',
  close:'收盘价是这只股票当天收盘时的价格。',
  volume:'成交量是当天成交的股票数量。',
  amount:'成交额是当天所有成交的金额合计。'
};
const qualityLabels={
  inside_close:'覆盖期内的收盘价',outside_close:'覆盖期外的收盘价',
  range:'开盘价或收盘价越出高低价', empty:'没有成分股',size:'成分股数量偏离标称值',
  duplicate:'成分区间重叠',outside:'超出证券覆盖期',
  jump:'复权因子上升超 0.3%',fall:'复权因子下降超 0.3%'
};
const qualityTitle=(key,item,code)=>{
  if(key==='benchmark')return benchmarkName(code)+' 基准收盘价';
  const label=qualityFields[key]||qualityLabels[key];
  if(item?.missing==null)return label;
  return label+(item.missing===item.count?'缺失':item.missing?'缺失或数值异常':'数值异常');
};
const qualityCount=(item,single=false)=>{
  const prefix=item.missing===item.count?'缺失 ':item.missing!=null?'异常 ':'';
  return single?prefix+num(item.count)+' 个交易日':num(item.count)+' 个交易日';
};

function qualityReport(r){
  const items=r.issues;
  const count=key=>items[key]?.count||0;
  function line(key,neutral=false){
    const item=items[key],label=qualityTitle(key,item,r.benchmark);
    if(!item){
      const status=qualityFields[key]||['inside_close','outside_close','benchmark'].includes(key)?'未发现异常':'0 天';
      return `<div class="qualityLine"><span>${esc(label)}</span><small>${status}</small></div>`;
    }
    const byDay=['size','empty','benchmark'].includes(key);
    const total=byDay?qualityCount(item):num(item.samples.length)+' 只股票';
    const extra=item.missing==null||item.missing===item.count?'':
      `缺失 ${num(item.missing)} 条，数值异常 ${num(item.count-item.missing)} 条（零、负数或无穷大）。`;
    return `<details class="qualityIssue" data-issue="${key}"><summary><span>${esc(label)}</span>
      <span class="pill ${neutral?'queued':'incomplete'}">${total}</span></summary>
      ${qualityHelp[key]?`<p>${qualityHelp[key]}</p>`:''}
      ${byDay?'':`<p>涉及 ${num(item.days)} 个不同交易日，共 ${num(item.count)} 条记录。同一天多只股票分别计数。${extra}</p>`}
      <div class="qualityRows"></div></details>`;
  }
  const rate=r.expected?(r.valid_close*100/r.expected).toFixed(2)+'%':'—';
  const pool=r.minimum===r.maximum?num(r.minimum):num(r.minimum)+' – '+num(r.maximum);
  return `<section class="hero">
    <div class="row"><h2>${esc(opts.universes[r.universe])}</h2><span class="pill">${num(r.trading_days)} 个交易日</span></div>
    <p>${esc(r.actual_start)} 至 ${esc(r.actual_end)}</p>
    <div class="metrics">
      <div><small>收盘价覆盖率</small><strong>${rate}</strong></div>
      <div><small>收盘价缺失或异常</small><strong>${num(count('close'))} 条</strong></div>
      <div><small>区间内不同股票</small><strong>${num(r.stocks)}</strong></div>
      <div><small>每日成分数量</small><strong>${pool}</strong></div>
    </div></section>
    ${!r.expected?'<section class="error">所选区间没有历史成分，请调整日期或股票池。</section>':''}
    <div class="deck"><section><h2>行情完整性</h2>
      <p>每只股票每个交易日计一条。应有 ${num(r.expected)} 条记录，其中 ${num(r.valid_close)} 条收盘价可用。</p>
      <p>点开项目，再点股票查看具体日期。同一只股票同一天可能缺少多个字段，各项不能直接相加。</p>
      ${line('inside_close')}${line('outside_close')}
      ${line('open')}${line('high')}${line('low')}${line('range')}
      ${line('volume')}${line('amount')}
      <p>覆盖期取自本地证券清单。缺价原因需核对停复牌记录。</p>
    </section><div><section><h2>历史成分与基准</h2>
      <p>按每天的股票池清单统计，末日共 ${num(r.latest)} 只。</p>
      ${line('empty')}${r.universe==='csiall'?'':line('size',true)}
      ${line('duplicate')}${line('outside')}${line('benchmark')}
      <p>${r.has_previous?'基准检查含期初前一交易日。':'区间首日缺少前一交易日，无法直接回测。'}</p></section>
      <section><h2>复权因子</h2>
      ${line('factor')}${line('jump',true)}${line('fall')}
      <p>仅比较相邻有效交易日。变动可能来自分红、送转或数据修订，需查公告确认。</p>
    </section></div></div>
    <dialog class="qualityDialog" aria-labelledby="qualityCode">
      <div class="row"><div><h2 id="qualityCode"></h2><small></small></div><button>关闭</button></div>
      <div class="qualityBody" aria-live="polite"></div></dialog>`;
}

function bindQualityReport(output,r){
  const dialog=output.querySelector('dialog');
  const body=dialog.querySelector('.qualityBody');
  const query={snapshot:opts.snapshot,start:r.start,end:r.end,universe:r.universe,benchmark:r.benchmark};
  let request=0;
  dialog.querySelector('button').onclick=()=>dialog.close();
  async function show(key,s){
    const token=++request;
    const title=qualityTitle(key,r.issues[key],r.benchmark);
    dialog.querySelector('h2').textContent=opts.universes[s.code]||s.code;
    dialog.querySelector('small').textContent=title+' · '+num(s.count)+' 个交易日';
    body.innerHTML='<p>正在读取交易日明细…</p>';
    dialog.showModal();
    dialog.scrollTop=0;
    try{
      const {records}=await requestJSON('quality','POST',{...query,issue:key,code:s.code},{pageRead:true,key:'qualityDetail'});
      if(token!==request||!dialog.open)return;
      if(records.length!==s.count)throw Error('行情记录已变化，请重新检查。');
      const fullGap=records.filter(row=>row.fields&&['open','high','low','close','volume','amount'].every(k=>row.fields[k]==null)).length;
      body.innerHTML=`${fullGap?`<p class="qualityNote">其中 ${num(fullGap)} 天的开盘价、最高价、最低价、收盘价、成交量和成交额都没有记录。仅凭缺失数据无法确认是否停牌。</p>`:''}
        <div class="qualityDates"></div><button class="qualityMore" type="button">显示更多日期</button>`;
      const more=body.querySelector('button'),dates=body.querySelector('.qualityDates');
      let n=0;
      more.onclick=()=>{
        const next=records.slice(n,n+30);
        dates.insertAdjacentHTML('beforeend',next.map(row=>qualityDay(key,row)).join(''));
        n+=next.length;
        more.hidden=n>=records.length;
      };
      more.onclick();
    }catch(e){
      if(token===request)body.innerHTML=`<p class="error" role="alert">${esc(e.message)}</p>`;
    }
  }
  for(const section of output.querySelectorAll('.qualityIssue')){
    const key=section.dataset.issue,samples=r.issues[key].samples;
    const rows=section.querySelector('.qualityRows');
    let n=0;
    const more=document.createElement('button');
    more.className='qualityMore';
    section.append(more);
    function append(){
      for(const s of samples.slice(n,n+12)){
        const button=document.createElement('button');
        button.className='qualitySample';
        button.setAttribute('aria-haspopup','dialog');
        button.innerHTML=`<b>${esc(opts.universes[s.code]||s.code)}</b><span>${qualityCount(s,true)}</span>
          <small>${s.first===s.last?'':'首末日期 · '}${esc(s.first)}${s.first===s.last?'':' 至 '+esc(s.last)}</small><span>查看明细 ›</span>`;
        button.onclick=()=>show(key,s);
        rows.append(button);
        n++;
      }
      more.hidden=n>=samples.length;
      more.textContent='显示更多股票（剩余 '+num(samples.length-n)+' 只）';
    }
    section.ontoggle=()=>{if(section.open&&!n)append();};
    more.onclick=append;
  }
}

function qualityDay(key,row){
  const value=v=>v==null?'缺失':typeof v==='number'?String(Number(v.toPrecision(7))):v;
  function reason(name,v){
    if(v==null)return name+'缺失';
    return name+'为 '+value(v)+(typeof v==='number'?'，应大于 0':'，数值异常');
  }
  function explain(){
    const q=row.fields;
    if(key==='benchmark')return reason('基准收盘价',row.close);
    if(key==='size'||key==='empty')return '实际有 '+num(row.members)+' 只成分股';
    if(key==='jump'||key==='fall')return '因子变化 '+pct(q.factor/row.previous_factor-1);
    if(key==='range')return '开盘价或收盘价越出高低价';
    if(key==='duplicate'||key==='outside')return qualityLabels[key];
    const field=qualityFields[key]?key:'close';
    return reason(qualityFields[field],q[field]);
  }
  return `<div class="qualityDay"><div class="row"><b>${esc(row.date)}</b><span>${esc(explain())}</span></div>
    ${row.outside&&key!=='outside'?'<p>这一天超出本地证券清单的覆盖期。</p>':''}
    ${row.fields?`<details><summary>查看当天行情</summary>
      <p>价格和成交数据取自本地行情文件，价格为复权价。</p>
      <dl>${Object.entries(qualityFields).map(([k,name])=>`<div><dt>${name}</dt><dd>${esc(value(row.fields[k]))}</dd></div>`).join('')}
      ${row.previous_factor!=null?`<div><dt>前日复权因子</dt><dd>${esc(value(row.previous_factor))}</dd></div>`:''}</dl>
    </details>`:''}</div>`;
}

function auditReport(c,r){
  return `<section><div class="row"><h2>核对结果</h2>
    <span class="pill ${r.errors?'failed':''}">${r.errors?num(r.errors)+' 处不一致':'未发现不一致'}</span></div>
    <p>${esc(runTitle(c.run))} · ${esc(accountName(c))}<br>${accountRange(c)}</p>
    ${r.samples.map(s=>`<div class="list"><b class="error">${esc(s.message)}</b><p>${esc(s.code)} ${esc(s.date)}</p></div>`).join('')}
    ${r.errors>r.samples.length?`<p>只显示前 ${r.samples.length} 处。</p>`:''}
    <div class="list"><div class="row"><h3>归档基准净值</h3><b>${num(r.benchmark_days)} 个交易日</b></div>
    <p>按${esc(benchmarkName(r.benchmark))} 的收盘价逐日核对，从期初前一交易日收盘起算。</p></div>
    <div class="list"><div class="row"><h3>信号日期与历史成分</h3><b>${num(r.targets)} 条选股</b></div>
    <p>核对调仓前一交易日的成分资格、收盘价和复权因子。</p></div>
    <div class="list"><div class="row"><h3>开盘交易限制</h3><b>${num(r.orders)} 笔委托</b></div>
    <p>有成交 ${num(r.fills)} 笔。按模型应因涨跌停限制 ${num(r.limits)} 笔，因报价或因子无效限制 ${num(r.missing)} 笔。</p></div>
    <div class="list"><div class="row"><h3>分红与送转</h3><b>${num(r.actions)} 条推算</b></div>
    <p>对照前一日持仓和复权因子，检查有无漏记，复算股数、现金分红和零碎股折现。</p></div>
    <div class="list">${link(c,'查看每日账户 →')}</div></section>
    <p>仅检查归档与本地模型的一致性。未核对交易所逐日停牌、涨跌停记录或分红公告，也无法排除自定义策略从外部读取未来数据。</p>`;
}

function qualityPage(id){
  const heroHtml=`<section class="hero">
      <div class="row">
        <div>
          <h1>数据管理</h1>
          <p>检查并更新本地日线行情快照，支持行情完整性排查与历史回测一致性核对。</p>
        </div>
      </div>
    </section>`;
  if(!opts.last){
    page.innerHTML=heroHtml+'<section id="market"></section>';
    showMarket();
    return;
  }
  const list=cases(), current=find(id);
  const start=opts.last<'2020-01-01'?opts.first:opts.first>'2020-01-01'?opts.first:'2020-01-01';
  const dateInput=(key,label,value)=>`<label>${label}<input name="${key}" type="date" required
    min="${esc(opts.first)}" max="${esc(opts.last)}" value="${esc(value)}"></label>`;
  page.innerHTML=`${heroHtml}
    <section id="market"></section>
    <div id="accountTabs" role="group" aria-label="数据检查">
      <button aria-pressed="${!id}">行情检查</button><button aria-pressed="${!!id}">回测核对</button></div>
    <section id="qualitySettings"><form id="qualityForm" ${id?'hidden':''} novalidate>
      <div class="fields"><label>股票池<select name="universe">${choices(opts.universes,'csi300')}</select></label>
      <label>检查基准<select name="benchmark">${choices(opts.benchmarks,opts.default_benchmark)}</select></label>
      ${dateInput('start','开始日期',start)}${dateInput('end','结束日期',opts.last)}
      <button class="primary">开始检查</button></div></form>
      <form id="auditForm" ${id?'':'hidden'}>
      ${list.length?`<div class="auditChoice"><label>选择回测方案和区间<select name="account">
        ${list.map(c=>option(c.id,accountName(c)+' · '+runTitle(c.run),id)).join('')}
        </select></label><button class="primary">核对回测</button></div><p id="auditRange"></p>`:'<h3>暂无可核对的账户</h3>'}
        <p>只读核对已有明细。批量测试仅保留汇总，需先复跑所选组合。</p></form>
    </section><div id="qualityOutput" aria-live="polite"></div>`;
  showMarket();
  const output=$('qualityOutput'), form=$('qualityForm'), audit=$('auditForm');
  const tabs=[...$('accountTabs').querySelectorAll('button')];
  const run=async (view,request,render)=>{
    for(const el of [...view.elements,...tabs])el.disabled=true;
    output.innerHTML='<section class="empty">正在读取本地数据，请稍候…</section>';
    try{
      const result=await request();
      if(!output.isConnected)return;
      output.innerHTML=render(result);
      if(view===form)bindQualityReport(output,result);
    }
    catch(e){output.innerHTML=`<section class="error" role="alert">${esc(e.message)}</section>`;}
    finally{for(const el of [...view.elements,...tabs])el.disabled=false;}
  };
  tabs.forEach((tab,i)=>tab.onclick=()=>{
    if(tab.getAttribute('aria-pressed')==='true')return;
    tabs.forEach(t=>t.setAttribute('aria-pressed',String(t===tab)));
    form.hidden=!!i;audit.hidden=!i;
    output.innerHTML='';
    window.history.replaceState(null,'',i&&list.length?'#data/'+audit.elements.account.value:'#data');
  });
  form.onsubmit=e=>{
    e.preventDefault();
    const body=Object.fromEntries(new FormData(form));
    return run(form,()=>requestJSON('quality','POST',{...body,snapshot:opts.snapshot},{pageRead:true}),qualityReport);
  };
  form.oninput=()=>output.innerHTML='';
  if(list.length){
    const picker=audit.elements.account;
    const showRange=()=>{const c=find(picker.value);$('auditRange').innerHTML=esc(opts.universes[c.config.portfolio.universe])+' · '+accountRange(c)+'<br>归档基准 '+esc(benchmarkName(c.run.options.benchmark))+' · 创建于 '+created(c.run.id);};
    showRange();
    picker.onchange=()=>{
      showRange();output.innerHTML='';
      window.history.replaceState(null,'','#data/'+picker.value);
    };
    audit.onsubmit=e=>{
      e.preventDefault();
      const c=find(picker.value);
      return run(audit,()=>api('runs/'+c.id+'/audit'),r=>auditReport(c,r));
    };
  }
  if(id&&!current)output.innerHTML='<section class="error">找不到指定账户，请重新选择。</section>';
  else if(current)audit.requestSubmit();
}
