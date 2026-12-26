// Exercise provider selection without sending credentials to any external service.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('../src/ashare_quant/web/static/factor-ai.js', import.meta.url));
const {renderAI} = await import('data:text/javascript;base64,' + source.toString('base64'));
const gemini = 'https://generativelanguage.googleapis.com/v1beta/openai/';
const deepseek = 'https://api.deepseek.com/chat/completions';

async function setup(url = '', locked = false) {
  const nodes = {}, requests = [];
  const $ = id => nodes[id] ??= {
    value: '', elements: [], classList: {toggle() {}}, isConnected: true,
    addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
    replaceChildren() {}, add() {}, focus() {},
    reportValidity() { return this.disabled || !this.required || !!this.value; },
  };
  const form = {elements: ['aiService', 'aiUrl', 'aiKey', 'aiFetchModels', 'aiModelList',
    'aiModelName', 'aiModelToggle', 'aiCancel', 'aiSaveConfig'].map($)};
  $('aiUrl').required = true;
  const dialog = {
    setAttribute() {}, querySelector: () => form, isConnected: true, remove() {},
    showModal() { this.open = true; }, close() { this.open = false; this.onclose(); },
  };
  Object.assign(globalThis, {
    $, esc: String, option: () => '', choices: () => '', opts: {},
    document: {createElement: () => dialog}, Option: class {},
    api: async (path, body) => {
      if (!body) return {url, has_key: !!url, model: url ? 'saved' : '', locked};
      requests.push({path, body});
      if (path === 'factor/ai/models') return {models: ['test-model']};
      return {mode: 'live', url: body.url, model: body.model};
    },
  });
  renderAI({append() {}}, {mode: 'unconfigured'});
  await $('configureAI').onclick();
  return {nodes, requests, dialog, save: () => form.onsubmit({preventDefault() {}})};
}

test('first setup uses the Google AI Studio endpoint for listing and saving', async () => {
  const {nodes, requests, dialog, save} = await setup();
  assert.equal(nodes.aiService.value, 'gemini');
  assert.ok(nodes.aiCustomUrl.hidden && nodes.aiUrl.disabled);
  assert.ok(!dialog.innerHTML.includes(gemini));
  assert.ok(!dialog.innerHTML.includes('aiPresetUrl'));
  nodes.aiKey.value = 'test-key';
  nodes.aiKey.oninput();
  await nodes.aiFetchModels.onclick();
  await save();
  assert.equal(nodes.aiProvider.textContent, 'test-model · Google AI Studio');
  assert.deepEqual(requests, [
    {path: 'factor/ai/models', body: {url: gemini, key: 'test-key'}},
    {path: 'factor/ai/config', body: {url: gemini, key: 'test-key', model: 'test-model'}},
  ]);
});

test('DeepSeek lists and saves models without reusing Gemini credentials', async () => {
  const {nodes, requests, dialog, save} = await setup(gemini);
  assert.match(dialog.innerHTML, /<option value="deepseek">DeepSeek<\/option>/);
  assert.ok(!dialog.innerHTML.includes(deepseek));
  nodes.aiKey.value = 'gemini-key';
  nodes.aiService.value = 'deepseek';
  nodes.aiService.onchange();
  assert.ok(nodes.aiCustomUrl.hidden && nodes.aiUrl.disabled);
  assert.equal(nodes.aiKey.value, '');
  assert.equal(nodes.aiModelList.value, '');
  await nodes.aiFetchModels.onclick();
  assert.equal(requests.length, 0);
  nodes.aiKey.value = 'deepseek-key';
  nodes.aiKey.oninput();
  await nodes.aiFetchModels.onclick();
  await save();
  assert.equal(nodes.aiProvider.textContent, 'test-model · DeepSeek');
  assert.deepEqual(requests, [
    {path: 'factor/ai/models', body: {url: deepseek, key: 'deepseek-key'}},
    {path: 'factor/ai/config', body: {url: deepseek, key: 'deepseek-key', model: 'test-model'}},
  ]);
});

test('existing DeepSeek endpoints retain the exact saved address', async () => {
  for (const url of [deepseek, 'https://api.deepseek.com', 'https://api.deepseek.com/v1/']) {
    const {nodes, requests} = await setup(url);
    assert.equal(nodes.aiService.value, 'deepseek');
    assert.equal(nodes.aiKey.required, false);
    await nodes.aiFetchModels.onclick();
    assert.deepEqual(requests[0].body, {url, key: ''});
  }
  const {nodes} = await setup('https://api.deepseek.com.example.org/v1');
  assert.equal(nodes.aiService.value, 'other');
});

test('saved Gemini URLs reuse credentials only at their original address', async () => {
  for (const url of [gemini, gemini.slice(0, -1), gemini + 'chat/completions']) {
    const {nodes, requests} = await setup(url);
    assert.equal(nodes.aiService.value, 'gemini');
    assert.equal(nodes.aiKey.required, false);
    await nodes.aiFetchModels.onclick();
    assert.deepEqual(requests[0].body, {url, key: ''});
    nodes.aiKey.value = 'unsaved';
    nodes.aiService.value = 'other';
    nodes.aiService.onchange();
    assert.equal(nodes.aiKey.value, '');
    assert.equal(nodes.aiModelList.value, '');
    assert.ok(nodes.aiKey.required && !nodes.aiUrl.disabled && !nodes.aiCustomUrl.hidden);
    nodes.aiUrl.value = 'https://other.example/v1';
    nodes.aiUrl.oninput();
    await nodes.aiFetchModels.onclick();
    assert.equal(requests.length, 1);
  }
});

test('custom endpoints stay editable and switching back restores the saved model', async () => {
  const url = 'https://gateway.example/v1';
  const {nodes, requests, save} = await setup(url);
  assert.equal(nodes.aiService.value, 'other');
  assert.equal(nodes.aiUrl.value, url);
  nodes.aiService.value = 'gemini';
  nodes.aiService.onchange();
  assert.ok(nodes.aiKey.required);
  nodes.aiKey.value = 'unsaved';
  nodes.aiService.value = 'other';
  nodes.aiService.onchange();
  await save();
  assert.deepEqual(requests[0].body, {url, key: '', model: 'saved'});
});

test('environment overrides keep provider selection locked', async () => {
  const {nodes} = await setup(gemini, true);
  assert.ok(nodes.aiService.disabled && nodes.aiKey.disabled && nodes.aiSaveConfig.disabled);
});

test('model listing errors preserve the saved selection and manual entry remains available', async () => {
  const {nodes} = await setup(gemini);
  const message = 'HTTP 402 · Insufficient credits';
  globalThis.api = async () => { throw Error(message); };
  await nodes.aiFetchModels.onclick();
  assert.equal(nodes.aiConfigMessage.textContent, message);
  assert.equal(nodes.aiModelList.value, 'saved');
  assert.equal(nodes.aiModelList.hidden, false);
  assert.equal(nodes.aiModelList.disabled, false);
  nodes.aiModelToggle.onclick();
  assert.equal(nodes.aiModelName.value, 'saved');
});
