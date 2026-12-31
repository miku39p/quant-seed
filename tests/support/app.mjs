import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const scripts = await Promise.all(['management','http','backtest-views','comparison','backtest-form','account-view','app'].map(async name=>{
  const filename=name+'.js';
  const file=new URL('../../src/ashare_quant/web/static/'+filename,import.meta.url);
  return new vm.Script(await readFile(file,'utf8'),{filename});
}));

export function appContext({opts={}, ...overrides}={}) {
  const nodes=new Map();
  function getElementById(id){
    if(!nodes.has(id))nodes.set(id,{addEventListener(){},querySelectorAll:()=>[],scrollIntoView(){}});
    return nodes.get(id);
  }
  const listeners={};
  const document={getElementById,addEventListener(type,fn){listeners[type]=fn;}};
  const ctx=vm.createContext({document,window:{addEventListener(){}},listeners,
    location:{},URLSearchParams,AbortController,AbortSignal});
  for(const script of scripts)script.runInContext(ctx);
  Object.assign(ctx,overrides,{initialOptions:opts});
  vm.runInContext('opts=initialOptions; version=1; globalThis.$=$;',ctx);
  return ctx;
}
