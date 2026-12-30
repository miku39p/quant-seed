import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const read = name=>readFile(new URL('../src/ashare_quant/web/static/'+name+'.js',import.meta.url),'utf8');
const source=(await read('combinations')).replace('export async','async');
const app=await read('app');
const template={case:{portfolio:{universe:'csi300',interval:20,exposure:.95}},cash:60000,benchmark:'SH000300',trading:{}};
const members=[1,2,3].map(id=>({id,title:'策略'+id,key:'custom_'+id,job:'job'+id,count:5,ref:'ref'+id,
  end:'2025-01-01',warmup:2,expression:'Mean($close, 3)'}));
const group={template,members};
const days=['2024-12-25','2024-12-26','2024-12-27','2024-12-30','2024-12-31','2025-01-02',
  '2025-01-03','2025-01-06','2025-01-07','2025-01-08'];

function context(){
  const nodes={};
  const $=id=>nodes[id]??={};
  const ctx=vm.createContext({version:1,page:{},$,location:{},num:String,esc:String,fmt:String,money:String,
    riskSummaryText:()=>'',pill:String,colored:String,pct:String,table:(_titles,rows)=>JSON.stringify(rows),
    chart:()=>'<svg></svg>',opts:{first:'2024-01-02',last:'2026-01-02',snapshot:'s',universes:{},benchmarks:{}}});
  vm.runInContext(app.slice(app.indexOf('const option='),app.indexOf('function modelOptions('))+source,ctx);
  return ctx;
}

test('short snapshots reserve warmup, prior signal, three training and two validation sessions',()=>{
  const ctx=context();
  const p=ctx.defaultPeriods(days,members);
  assert.deepEqual({...p},{trainStart:days[3],trainEnd:days[5],testStart:days[6],testEnd:days[9]});
  const longer=[members[0],{...members[1],warmup:4}];
  assert.equal(ctx.defaultPeriods(days,longer).trainStart,days[5]);
  assert.equal(ctx.defaultPeriods(days.slice(0,-1),longer),null);
  assert.equal(ctx.defaultPeriods(days,[members[0],{...members[1],end:days[8]}]),null);
  const late=ctx.defaultPeriods(days,[members[0],{...members[1],end:days[6]}]);
  assert.equal(late.testStart,days[7]);
  assert.equal(late.trainEnd,days[6]);
  assert.equal(ctx.defaultPeriods(days,members.map(m=>({...m,warmup:0}))).trainStart,days[1]);
});

test('pool selection, dates, caps and percentage conversions are submitted as displayed',async()=>{
  const ctx=context(), $=ctx.$;
  assert.match(ctx.home([],[]),/暂时无法生成组合/);
  assert.match(ctx.home([group],[]),/提交组合研究/);
  const f={namedItem:key=>f[key]};
  for(const [k,value] of Object.entries({name:'组合',group:'0',limit:'10',size:'2',method:'minimum_variance',
    correlation:'.75',cap:'65',trainStart:'',trainEnd:'',testStart:'',testEnd:'2026-01-02',
    min_return:'5',max_drawdown:'15'}))f[k]={value};
  for(let i=0;i<3;i++)$('member'+i).checked=i!==1;
  const button={};
  const form=$('comboForm');
  Object.assign(form,{elements:f,querySelector:()=>button});
  ctx.bindForm(1,[group],days);
  assert.equal(button.disabled,false);
  assert.equal(f.trainStart.value,days[3]);
  assert.equal(f.trainStart.min,days[1]);
  f.testEnd.value=days[8];
  form.oninput({target:{type:'date'}});
  $('pool').onchange();
  assert.equal(f.testEnd.value,days[8]);
  assert.match($('comboHint').textContent,/30%/);
  f.cap.value=50;
  form.oninput({target:f.cap});
  assert.equal(button.disabled,true);
  f.cap.value=65;
  form.oninput({target:f.cap});
  let sent;
  ctx.enqueue=async body=>{sent=body;return {id:'a'};};
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual([...sent.members],['ref1','ref3']);
  assert.equal(sent.periods[0].start,days[3]);
  assert.equal(sent.periods[1].end,days[8]);
  assert.equal(sent.rules.max_drawdown,.15);
  assert.equal(sent.rules.min_return,.05);
  assert.equal(ctx.location.hash,'combinations/a');
});

test('promotion requires successful validation and a completed job, and no client weight override',async()=>{
  const ctx=context();
  const metrics={net_return:.12,max_drawdown:-.03,sharpe_ratio:1,average_daily_turnover:.05};
  const result={ranking:[{ids:[1,2],weights:[.5,.5],metrics,correlation:.7,score:100}],solo:[],excluded:[],
    failed:[],pairs:[],validation:{passed:false,metrics,dates:['2025-01-01','2025-01-02']}};
  const report={status:'success',plan:{...group,rules:{method:'equal',min_return:0,max_drawdown:.2},
    windows:[{}, {actual_end:'2025-01-02'}]},result};
  assert.doesNotMatch(ctx.reportView(report),/id="comboTrack"/);
  result.validation.passed=true;
  report.status='running';
  assert.doesNotMatch(ctx.reportView(report),/id="comboTrack"/);
  report.status='success';
  assert.match(ctx.reportView(report),/name="confirm" required/);
  let request;
  ctx.api=async (url,body)=>{request={url,body};return {id:8};};
  ctx.FormData=class {
    get(k){return {name:'开户',start:'2025-02-05',window:'20',excess:'5',drawdown:'10',execution:'1000',fees:'100'}[k];}
    has(k){return k==='confirm';}
  };
  const form=ctx.$('comboTrack');
  form.querySelector=()=>({});
  ctx.bindTracking(1,'report');
  await form.onsubmit({preventDefault(){}});
  assert.equal(request.url,'combinations/report/track');
  assert.equal(request.body.rules.drawdown,.1);
  assert.equal(request.body.auto,false);
  assert.deepEqual(Object.keys(request.body).sort(),['auto','confirm','name','rules','snapshot','start']);
  assert.equal(ctx.location.hash,'paper/8');
});

test('invalid group sizes and input edits during submission cannot trigger duplicate jobs',async()=>{
  const ctx=context(), form=ctx.$('comboForm'), button={};
  const values={group:0,method:'equal',size:2,cap:100,limit:20,correlation:.8,min_return:0,max_drawdown:25,
    trainStart:'',trainEnd:'',testStart:'',testEnd:'',name:'组合'};
  const fields=Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value}]));
  form.elements={...fields,namedItem:key=>fields[key]};
  form.querySelector=()=>button;
  members.forEach((_,i)=>ctx.$('member'+i).checked=true);
  let release, calls=0;
  ctx.enqueue=()=>{calls++;return new Promise(resolve=>release=resolve);};
  ctx.bindForm(1,[group],days);
  const event={preventDefault(){},target:fields.size};
  for (const value of ['',1,2.5]){
    fields.size.value=value;
    await form.onsubmit(event);
    assert.equal(button.disabled,true);
  }
  fields.size.value=2;
  const job=form.onsubmit(event);
  form.oninput(event);
  assert.equal(button.disabled,true);
  await form.onsubmit(event);
  assert.equal(calls,1);
  release({id:'saved'});
  await job;
});
