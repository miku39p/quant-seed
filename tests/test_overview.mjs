import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const read = file=>readFile(new URL('../src/ashare_quant/web/static/'+file+'.js',import.meta.url),'utf8');
const app=await read('app'), overview=(await read('overview')).replace('export async','async');

function setup(data,hash='#research'){
  const nodes={}, location={hash};
  const get=id=>nodes[id]??={scrollIntoView(){}};
  const ctx=vm.createContext({document:{getElementById:get},version:1,location,URLSearchParams,
    history:{replaceState:(_,__,value)=>{location.hash=value;}},money:String,
    api:async path=>{assert.equal(path,'research/overview');return data;}});
  vm.runInContext(app.slice(0,app.indexOf('const created ='))+overview,ctx);
  return {ctx,get,location};
}

const data={created:100, reviews:[
  {kind:'alert',id:4,account_id:3,title:'跟踪 A',metric:'fees',value:16,threshold:5,day:'2025-02-12',replay:true},
  {kind:'daily',job:'x',title:'<b>研究</b>',snapshot:'2025-02-10',status:'failed',attempt:2}],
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
    items:[],windows:[],attempts:{},reviewed:null,trigger:'auto'};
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
  await click({target:{closest:()=>({dataset:{action:'review',job:'r7'}})}});
  assert.match(container.innerHTML,/撤销复核/);
  assert.doesNotMatch(container.innerHTML,/编辑计划/);
  ctx.dispose();
});
