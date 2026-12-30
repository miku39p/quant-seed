import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const app = new vm.Script(await readFile(new URL('../../src/ashare_quant/web/static/app.js', import.meta.url), 'utf8'),
  {filename:'app.js'});

// Load the complete deferred script, leaving DOMContentLoaded for the browser.
export function appContext({opts={}, ...overrides}={}) {
  const nodes=new Map();
  function getElementById(id){
    if(!nodes.has(id))nodes.set(id,{addEventListener(){},querySelectorAll:()=>[],scrollIntoView(){}});
    return nodes.get(id);
  }
  const listeners={};
  const document={getElementById,addEventListener(type,fn){listeners[type]=fn;}};
  const ctx=vm.createContext({document,window:{addEventListener(){}},listeners,
    location:{},URLSearchParams});
  app.runInContext(ctx);
  Object.assign(ctx,overrides,{initialOptions:opts});
  vm.runInContext('opts=initialOptions; version=1; globalThis.$=$;',ctx);
  return ctx;
}
