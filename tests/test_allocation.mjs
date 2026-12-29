import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../src/ashare_quant/web/static/attribution.js', import.meta.url),'utf8');
const app = await readFile(new URL('../src/ashare_quant/web/static/app.js', import.meta.url),'utf8');
const config = JSON.parse(await readFile(new URL('../configs/strategies/allocation.json',import.meta.url),'utf8')).cases;
const ctx = vm.createContext({opts:{models:{},universes:{csi300:"沪深 300"}},esc:String,num:String,corrColor:()=>'',riskSelectHtml:()=>''});
vm.runInContext(source + app.slice(app.indexOf('const option='),app.indexOf('function totals()')),ctx);

test('comparison inherits controls, starts with a fixed baseline and removes allocation from solo accounts',()=>{
  const c={key:'mix',config:structuredClone(config.minimum_variance),run:{options:{cash:150000,slippage_bps:5}}};
  c.config.portfolio.allocation.window=45;
  c.config.account_risk={name:'保留风控'};
  let form;
  ctx.buildForm=value=>{form=value;};
  ctx.allocationForm(c);
  assert.equal(form.cases.length,3);
  assert.equal(form.options.slippage_bps,5);
  for(const {key,config:spec} of form.cases){
    assert.equal(spec.account_risk.name,'保留风控');
    if(key==='fixed')assert.equal(spec.portfolio.allocation,undefined);
    else{
      assert.equal(spec.portfolio.allocation.window,45);
      assert.equal(spec.portfolio.allocation.method,key);
      const html=ctx.portfolio(key,spec);
      assert.ok(html.includes('value="'+key+'" selected'));
      assert.match(html,/name="allocationWindow" value="45"/);
    }
  }
  const [combined,...solo]=ctx.independentCases(c);
  assert.equal(combined.config.portfolio.allocation.method,'minimum_variance');
  for(const s of solo){
    assert.equal(s.config.strategies[0].weight,1);
    assert.equal(s.config.portfolio.allocation,undefined);
  }
});

test('attribution panel defaults to latest rebalance, labels fallback and undefined correlation',()=>{
  ctx.table=(_head,rows)=>JSON.stringify(rows);
  const specs=config.fixed.strategies;
  const first={trade_date:'2025-01-03',signal_date:'2025-01-02',exposure:.95,weights:[.6,.4],
    fallback:'样本不足',observations:0};
  const last={...first,trade_date:'2025-02-10',weights:[.55,.45],observations:60,fallback:null,
    correlation:[[1,-.7],[-.7,1]],volatility:[.25,.3]};
  const html=ctx.allocationPanel([first,last],specs);
  assert.match(html,/value="1" selected>2025-02-10/);
  assert.match(html,/回退 1 次/);
  assert.match(html,/55.00%/);
  assert.match(html,/-0.70/);
  assert.match(ctx.allocationDetail(first,specs),/样本不足/);
  assert.match(ctx.allocationMatrix([[1,null],[null,null]],specs),/—/);
  const detail={},picker={value:'0'};
  const box={querySelector:s=>s==='.allocationDetail'?detail:picker,querySelectorAll:()=>[]};
  const noop=()=>'';
  Object.assign(ctx,{money:String,pct:String,pnlMetrics:noop,pnlAmount:String,comparisonPanel:noop,mountChart:noop});
  ctx.showAttribution({id:'run/mix',config:config.minimum_variance,metrics:{net_return:0}},{
    strategies:specs.map((s,index)=>({index,curve:[0],stocks:[]})),dates:['2025-01-03'],
    allocations:[first,last],pnl_correlation:[[null,null],[null,null]]
  },box);
  picker.onchange();
  assert.match(detail.innerHTML,/样本不足/);
  picker.value='1';
  picker.onchange();
  assert.match(detail.innerHTML,/55.00%/);
  assert.doesNotMatch(detail.innerHTML,/样本不足/);
});

test('submit sends numeric allocation settings only for dynamic multi-strategy accounts', async()=>{
  const fields={key:'mix',universe:'csi300',exposure:'0.95',interval:'20',allocation:'minimum_variance',
    allocationWindow:'45',strength:'75',signal_risk:'',account_risk:''};
  const lookup=values=>selector=>({value:values[selector.slice(6,-1)]});
  const signals=config.fixed.strategies.map(s=>({querySelector:lookup({...s,model:s.name}),querySelectorAll:()=>[]}));
  const section={querySelector:lookup(fields),querySelectorAll:()=>signals};
  const form={isConnected:true,dataset:{},querySelector:()=>({}),querySelectorAll:()=>[section]};
  let posted;
  const submit=vm.createContext({
    location:{},notice(){},$:()=>({}),opts:{models:{momentum:{},double_ma:{}}},
    FormData:class{get(k){return k==='name'?'test':'100000';}},
    checkFields:()=>true,checkPeriods:()=>true,readPeriods:()=>[{}],costNames:{},
    enqueue:async data=>{posted=data.config.cases.mix.portfolio;}
  });
  vm.runInContext(app.slice(app.indexOf('function readParams('),app.indexOf('function strategyMeta('))+
    app.slice(app.indexOf('async function postForm('),app.indexOf('async function enqueue(')),submit);
  const post=()=>submit.postForm({preventDefault(){},target:form});
  await post();
  assert.deepEqual({...posted.allocation},{method:'minimum_variance',strength:75,window:45});
  fields.allocation='fixed';
  await post();
  assert.equal(posted.allocation,undefined);
  fields.allocation='inverse_volatility';
  signals.pop();
  await post();
  assert.equal(posted.allocation,undefined);
});
