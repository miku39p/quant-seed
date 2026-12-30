import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';
import {appContext} from './support/app.mjs';

const market = new vm.Script(await readFile(
  new URL('../src/ashare_quant/web/static/market.js',import.meta.url),'utf8'),{filename:'market.js'});
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const running={action:'check',state:'running',stage:'检查 GitHub 发布版本',progress:0};
const success={action:'check',state:'success',stage:'发现新版本',progress:100,
  checked:'2026-12-30T14:00:00Z',latest:{version:'2026-12-29',target:'2026-12-29',size:1024}};

async function setup(initial={}){
  const data={local:{last:'2026-12-28'},versions:[],online:true,free:2**32,
    sources:[{name:'GitHub',active:true,mode:'full'}],schedule:{},disk:{enough:true,required_bytes:1024},
    task:initial};
  const timers=new Map(),posts=[];
  let reads=0;
  const ctx=appContext({opts:{last:data.local.last},
    setTimeout(fn,ms){timers.set(fn,ms);return fn;},clearTimeout(fn){timers.delete(fn);},
    async api(path,body){
      if(path==='jobs')return {jobs:[],market_busy:data.queueBusy??['running','queued'].includes(data.task.state)};
      assert.equal(path,'market');
      if(body){posts.push(body.action);return data.task;}
      reads++;
      return data;
    }});
  market.runInContext(ctx);
  const panel=ctx.$('market'),pill={},info={},toggle={};
  const task={
    set innerHTML(html){
      this.html=html;
      this.check={dataset:{action:'check'},disabled:/data-action="check" disabled/.test(html)};
    },
    querySelectorAll(){return [this.check];}
  };
  const nodes={'.pill':pill,'.marketInfo':info,'.marketTask':task,'#autoUpdate':toggle,'.marketScheduleInfo':{}};
  info.querySelector=()=>null;
  Object.assign(panel,{isConnected:true,contains:el=>el===toggle,querySelector:key=>nodes[key]});
  await ctx.poll();
  ctx.showMarket();
  await settle();
  return {data,task,pill,info,panel,posts,get reads(){return reads;},
    async check(){
      task.onclick({target:{closest:()=>task.check}});
      await settle();
    },
    async tick(delay){
      assert.equal(timers.size,1);
      const [[fn,ms]]=timers;
      assert.equal(ms,delay);
      timers.delete(fn);
      await fn();
      await settle();
    }};
}

test('a check finishing before jobs ever reports busy still refreshes the result',async()=>{
  const view=await setup();
  view.data.queueBusy=false;
  view.data.task=running;
  await view.check();
  assert.equal(view.pill.textContent,'处理中');
  assert.equal(view.task.check.disabled,true);
  view.data.task=success;
  await view.tick(2000);
  assert.equal(view.pill.textContent,'有新版本');
  assert.match(view.info.innerHTML,/2026-12-29/);
  assert.match(view.task.html,/发现新版本/);
  assert.doesNotMatch(view.task.html,/<progress/);
  assert.equal(view.task.check.disabled,false);
  assert.deepEqual(view.posts,['check']);
  const reads=view.reads;
  await view.tick(60000);
  assert.equal(view.reads,reads);
});

test('unknown progress shows no percentage, downloads retain measured progress',async()=>{
  const view=await setup();
  view.data.task=running;
  await view.check();
  assert.match(view.task.html,/检查 GitHub 发布版本/);
  assert.doesNotMatch(view.task.html,/0%|<progress[^>]*value=/);
  view.data.task={action:'update',state:'running',stage:'下载行情包',progress:42};
  await view.tick(2000);
  assert.match(view.task.html,/42%/);
  assert.match(view.task.html,/<progress[^>]*value="42"/);
  view.data.task={action:'update',state:'failed',stage:'下载失败'};
  await view.tick(2000);
  assert.equal(view.pill.textContent,'任务失败');
  assert.match(view.task.html,/下载失败/);
  assert.doesNotMatch(view.task.html,/<progress/);
});

test('an immediate identical check result re-enables the buttons',async()=>{
  const view=await setup(success);
  await view.check();
  assert.equal(view.task.check.disabled,false);
  assert.deepEqual(view.posts,['check']);
});

test('a quick failed check offers a retry and stops showing the previous result',async()=>{
  const view=await setup(success);
  view.data.task={...running,state:'queued',stage:'等待更新进程'};
  await view.check();
  view.data.task={...success,state:'failed',stage:'GitHub 请求超时'};
  await view.tick(2000);
  assert.equal(view.pill.textContent,'任务失败');
  assert.match(view.task.html,/GitHub 请求超时/);
  assert.match(view.task.html,/重新检查/);
  assert.doesNotMatch(view.task.html,/检查完成|<progress/);
  assert.equal(view.task.check.disabled,false);
});

test('leaving the data page stops market reads when the check completes',async()=>{
  const view=await setup();
  view.data.task=running;
  await view.check();
  view.panel.isConnected=false;
  view.data.task=success;
  const reads=view.reads;
  await view.tick(2000);
  assert.equal(view.reads,reads);
  await view.tick(60000);
  assert.equal(view.reads,reads);
});
