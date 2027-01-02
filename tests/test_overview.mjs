import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import {appContext} from './support/app.mjs';

const read = file=>readFile(new URL('../src/ashare_quant/web/static/'+file+'.js',import.meta.url),'utf8');
const overview=(await read('overview')).replace('export async','async');

function setup(data,hash='#research'){
  const location={hash};
  const ctx=appContext({location,history:{replaceState:(_,__,value)=>{location.hash=value;}},
    api:async path=>{assert.equal(path,'research/overview');return data;}});
  // The module has its own lexical bindings, including a local link() helper.
  vm.runInContext(`{ ${overview}
    Object.assign(globalThis,{researchPage,groups,preview,review});
  }`,ctx);
  return {ctx,get:ctx.$,location};
}

const data={created:100, reviews:[
  {kind:'alert',id:4,account_id:3,title:'跟踪 A',metric:'fees',value:16,threshold:5,day:'2025-02-12',replay:true},
  {kind:'daily',job:'x',title:'<b>研究</b>',snapshot:'2025-02-10',research_day:'2025-02-12',
    market_end:'2025-02-07',status:'failed',attempt:2}],
  candidates:[{id:1,source:'ai',lifecycle:'passed',created:'2025-02-01',title:'因子',screen_count:2,job:'abc'}],
  combinations:[{job:'c',snapshot:'2025-02-10',status:'passed',title:'组合',pool_size:3,winners:['动量','价值'],net_return:.01,drawdown:-.04}],
  accounts:[{id:3,job:'c',candidate_id:0,title:'跟踪 A',pending:1,days:1,window:20,day:'2025-02-12'}]};

test('overview links to exact alerts and daily reports and escapes names',async()=>{
  const {ctx,get}=setup(data);
  await ctx.researchPage(1);
  const html=get('page').innerHTML;
  for(const url of ['paper/3/alert-4','factor/daily/x','factor/candidates/1','factor/screen/abc','combinations/c','paper/3']){
    assert.ok(html.includes('href="#'+url+'"'));
  }
  assert.match(html,/1 条预警 · 1 份日报/);
  assert.match(html,/历史回放/);
  assert.match(html,/已跟踪/);
  assert.match(html,/待入库/);
  assert.match(html,/&lt;b&gt;研究/);
  assert.match(html,/研究日期 2025-02-12 · 行情截至 2025-02-07 · 第 2 次/);
  assert.doesNotMatch(html,/<b>研究|undefined|NaN/);
  assert.equal(ctx.groups({...data,accounts:[]}).combinations[0].status,'通过待跟踪');
  assert.match(ctx.groups({...data,combinations:[]}).accounts[0].links,/已移除/);
});

test('search, status and pagination survive navigation and clamp stale pages',async()=>{
  const many=Array.from({length:17},(_,i)=>({...data.candidates[0],id:i+1,title:'候选 A/B '+i,
    lifecycle:i===16?'failed':'passed'}));
  const {ctx,get,location}=setup({...data,candidates:many},'#research/candidates/page=9');
  await ctx.researchPage(1,'candidates');
  assert.match(get('overviewRows').innerHTML,/2 \/ 2/);
  get('overviewPrev').onclick();
  assert.match(get('overviewRows').innerHTML,/1 \/ 2/);
  get('overviewStatus').value='计算失败';
  get('overviewStatus').onchange();
  assert.match(get('overviewRows').innerHTML,/共 1 项/);
  get('overviewQuery').value='A/B 16';
  get('overviewQuery').oninput();
  assert.match(location.hash,/A%2FB/);
  await ctx.researchPage(1,'candidates');
  assert.match(get('overviewRows').innerHTML,/候选 A\/B 16/);
  assert.equal(get('overviewStatus').value,'计算失败');
  get('overviewQuery').value='不存在';
  get('overviewQuery').oninput();
  assert.match(get('overviewRows').innerHTML,/没有匹配/);
});

test('empty state, stale async response and daily report preview amid many alerts',async()=>{
  const {ctx,get}=setup({created:100,reviews:[],candidates:[],combinations:[],accounts:[]});
  await ctx.researchPage(0);
  assert.equal(get('page').innerHTML,undefined);
  await ctx.researchPage(1);
  assert.match(get('page').innerHTML,/没有待复核/);
  const reviews=[...Array(20).fill(data.reviews[0]),data.reviews[1]];
  const html=ctx.preview(ctx.groups({...data,reviews}));
  assert.match(html,/复核日报/);
  assert.match(html,/查看全部 21 项/);
});

test('a daily review from the overview stays on the exact report after saving',async()=>{
  const source=(await read('daily')).replace(/^import .*;\n/,'').replace('export function','function');
  const report={job:'r7',title:'低波动',status:'success',created:123,attempt:1,generated:0,
    research_day:'2025-02-12',market_end:'2025-02-07',items:[],windows:[],attempts:{},reviewed:null,trigger:'auto'};
  let click;
  const container={isConnected:true,querySelectorAll:()=>[],addEventListener:(_,fn)=>{click=fn;},removeEventListener(){}};
  const ctx=vm.createContext({version:1,dispose:null,URLSearchParams,clearTimeout,esc:String,pill:String,fmt:String,
    notice:msg=>{if(msg)assert.fail(msg);},api:async(path,body)=>{
      if(body){
        assert.deepEqual({...body},{action:'review',job:'r7',reviewed:true});
        report.reviewed=1234;
        return {};
      }
      assert.equal(new URLSearchParams(path.split('?')[1]).get('job'),'r7');
      return {reports:[report]};
    }});
  vm.runInContext(source,ctx);
  ctx.dailyPage(1,container,'r7');
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(container.innerHTML,/标为已复核/);
  assert.match(container.innerHTML,/研究日期 2025-02-12/);
  assert.match(container.innerHTML,/行情截至 2025-02-07/);
  await click({target:{closest:()=>({dataset:{action:'review',job:'r7'}})}});
  assert.match(container.innerHTML,/撤销复核/);
  assert.doesNotMatch(container.innerHTML,/编辑计划/);
  ctx.dispose();
});

test('account states, both errors, candidate links and percentage alerts',()=>{
  const {ctx}=setup(data);
  const a={...data.accounts[0],candidate_id:1,pending:0,replay:0};
  const all=ctx.groups({...data,accounts:[
    a,{...a,id:4,days:20,replay:1},{...a,id:5,error:'行情缺失',comparison_error:'账目不符'}
  ]});
  assert.deepEqual(Array.from(all.accounts,r=>r.status),['观察中','跟踪中','异常']);
  assert.doesNotMatch(all.accounts[0].detail,/历史回放/);
  assert.match(all.accounts[1].detail,/历史回放/);
  assert.match(all.accounts[2].extra,/行情缺失.*账目不符/);
  assert.match(all.accounts[0].links,/#factor\/candidates\/1/);
  assert.match(all.candidates[0].links,/#paper\/3/);
  assert.doesNotMatch(all.candidates[0].links,/　/);
  for(const [metric,label] of [['excess','超额收益'],['drawdown','最大回撤']]){
    const alert=ctx.review({...data.reviews[0],metric,value:-.075,threshold:-.05});
    assert.ok(alert.detail.includes(label+' -7.50% · 阈值 -5.00%'));
    assert.doesNotMatch(alert.detail,/¥/);
  }
});

test('running states show progress and empty results explain why no winner is listed',()=>{
  const {ctx}=setup(data);
  const c={...data.combinations[0],status:'running',stage:'样本外验证',progress:92,net_return:null};
  const all=ctx.groups({...data,candidates:[{...data.candidates[0],lifecycle:'running'}],
    combinations:[c,{...c,status:'empty',winners:[],stage:'已完成'}],
    accounts:[data.accounts[0],{...data.accounts[0],id:8}]});
  assert.equal(all.candidates[0].tone,'running');
  const [active,empty]=all.combinations;
  assert.equal(active.tone,'running');
  assert.match(active.detail,/动量.*样本外验证.*92%/);
  assert.doesNotMatch(active.links,/　/);
  assert.match(empty.detail,/无符合条件的组合/);
  assert.doesNotMatch(empty.detail,/已完成/);
});

test('invalid tabs return to the dashboard and refresh fetches the current state',async()=>{
  const state={...data};
  const {ctx,get}=setup(state);
  ctx.navigate=()=>ctx.researchPage(1);
  await ctx.researchPage(1,'constructor');
  assert.match(get('page').innerHTML,/复核日报/);
  state.reviews=[];
  await get('refreshResearch').onclick();
  assert.match(get('page').innerHTML,/没有待复核/);
  assert.doesNotMatch(get('page').innerHTML,/复核日报/);
});

test('a direct report skips requests while hidden and handles a missing report when visible',async()=>{
  const source=(await read('daily')).replace(/^import .*;\n/,'').replace('export function','function');
  const report={job:'r8',status:'running',created:1,attempt:1,items:[],windows:[],attempts:{},progress:5};
  const container={isConnected:true,querySelectorAll:()=>[],addEventListener(){},removeEventListener(){}};
  let timer,requests=0;
  const ctx=vm.createContext({version:1,dispose:null,URLSearchParams,document:{hidden:false},
    clearTimeout:()=>{timer=null;},setTimeout:fn=>{timer=fn;return 1;},esc:String,pill:String,fmt:String,
    notice:assert.fail,api:async()=>({reports:++requests===1?[report]:[]})});
  vm.runInContext(source,ctx);
  ctx.dailyPage(1,container,'r8');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(requests,1);
  ctx.document.hidden=true;
  timer();
  timer();
  assert.equal(requests,1);
  ctx.document.hidden=false;
  timer();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(requests,2);
  assert.match(container.innerHTML,/找不到这份日报/);
  assert.equal(timer,null);
  ctx.dispose();
});

test('screening cards distinguish a research date from the quote cutoff',async()=>{
  const source=(await read('screening')).replace(/export \{[^}]+\};?\s*$/, '').replace(/export (async )?function/g, '$1function');
  const container={isConnected:true};
  const ctx=vm.createContext({version:1,dispose:null,document:{hidden:false},esc:String,pill:String,fmt:String,
    opts:{universes:{csi300:'沪深 300'}},notice:assert.fail,api:async()=>[
      {id:'a',label:'每日研究 · 2025-03-05',research_day:'2025-03-07',market_end:'2025-03-05',status:'success'},
      {id:'b',label:'手动筛选',status:'success'}
    ]});
  vm.runInContext(source,ctx);
  await ctx.screenList(1,container);
  assert.match(container.innerHTML,/每日研究 · 2025-03-07/);
  assert.match(container.innerHTML,/行情截至 2025-03-05/);
  assert.match(container.innerHTML,/手动筛选/);
});
