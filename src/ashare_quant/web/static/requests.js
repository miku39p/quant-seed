'use strict';

// Anonymous reads run concurrently. A named slot belongs to the latest request only.
const pageReads = new Map();

function cancelPageRead(key) {
  pageReads.get(key)?.abort();
  pageReads.delete(key);
}

function cancelPageReads() {
  for (const controller of pageReads.values()) controller.abort();
  pageReads.clear();
}

async function requestJSON(path, method = 'GET', body, {token, pageRead = method === 'GET', key = Symbol()} = {}) {
  const options = {method};
  if (method !== 'GET') {
    options.headers = {'Content-Type': 'application/json', 'X-Quant-Seed': '1'};
    if (token) options.headers['Idempotency-Key'] = token;
    options.body = JSON.stringify(body ?? {});
  }
  const controller = pageRead ? new AbortController() : null;
  if (controller) {
    cancelPageRead(key);
    pageReads.set(key, controller);
    options.signal = controller.signal;
  }
  try {
    const response = await fetch('/api/' + path, options);
    controller?.signal.throwIfAborted();
    if (!response.headers.get('Content-Type')?.includes('application/json')) {
      throw Error('连接中断或登录已过期，请刷新页面');
    }
    const data = await response.json();
    controller?.signal.throwIfAborted();
    if (!response.ok) throw Object.assign(Error(data.error || '请求失败'), {period: data.period});
    return data;
  } finally {
    if (controller && pageReads.get(key) === controller) pageReads.delete(key);
  }
}

function api(path, body, token, options) {
  return requestJSON(path, body === undefined ? 'GET' : 'POST', body, {...options, token});
}
