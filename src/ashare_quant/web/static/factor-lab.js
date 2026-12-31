'use strict';

const labState = {catalog: null, draft: null, editingId: null, preview: ''};

function labHelp(text) {
  return text ? `<small class="strategyHint">${esc(text)}</small>` : '';
}

function labParamText(parameters) {
  const entries = Object.entries(parameters || {});
  return entries.length
    ? entries.map(([name, item]) => `${item.title || name}=${item.default}`).join(' · ')
    : '无可调参数';
}

function labFactorCard(cat, item) {
  const direction = cat.directions[item.direction]?.title || item.direction;
  const params = Object.keys(item.parameters || {});
  return `<section class="experiment" data-lab-card="${item.id}">
    <div class="runHeader">
      <div class="runTop">
        <h2 class="runName" title="${esc(item.title)}">${esc(item.title)}</h2>
        <button type="button" class="subtle renameRun" data-lab-edit="${item.id}" aria-label="编辑 ${esc(item.title)}">${PENCIL_SVG}</button>
      </div>
      <div class="runDates">${item.description ? esc(item.description) : '&nbsp;'}</div>
      <div class="runMeta"><small>${esc(direction)}</small><small>保存于 ${esc(archiveTime(item.updated || item.created))}</small><span class="pill">${params.length} 个参数</span></div>
    </div>
    <div class="swipe" data-lab="${item.id}">
      <button type="button" class="removeCase" data-lab-delete="${item.id}" tabindex="-1" aria-hidden="true">删除</button>
      <div class="swipeSurface">
        <a class="caseLink" href="#factor/lab/${item.id}">
          <div class="caseTitle">
            <h3>${esc(item.formula)}</h3>
            <small>${esc(labParamText(item.parameters))}</small>
          </div>
          <span aria-hidden="true">›</span>
        </a>
        <div class="caseTools">
          <a href="#factor/new/single" data-lab-test="${esc(item.key)}">去检验</a>
          <button type="button" class="subtle star" aria-pressed="${item.favorite}" data-lab-fav="${item.id}">${item.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
          <button type="button" class="subtle caseMore" aria-label="删除 ${esc(item.title)}" data-lab-more="${item.id}">•••</button>
        </div>
      </div>
    </div>
  </section>`;
}

function confirmLabDelete(item, done) {
  const dialog = $('caseOptions');
  const blocked = item.favorite ? '请先取消收藏，再删除这个因子。' : '';
  dialog.innerHTML = `<h2 id="optionTitle">删除自定义因子？</h2>
    <p>${esc(item.title)}</p>
    <p>${esc(item.key)} · ${esc(item.formula)}</p>
    <p class="deleteInfo">${blocked || '已完成的检验记录仍会保留。删除后无法恢复。'}</p>
    <p role="alert" class="error" id="deleteError"></p>
    <div class="row"><button id="dismiss" autofocus>取消</button>
      ${blocked ? '' : '<button class="confirmDelete" id="removeResult">确认删除</button>'}</div>`;
  $('dismiss').onclick = () => dialog.close();
  const action = $('removeResult');
  if (action) action.onclick = async () => {
    action.disabled = true;
    try {
      await factorApi('factor/lab/' + item.id, 'DELETE', {});
      dialog.close();
      done();
    } catch (error) {
      if (dialog.open) { $('deleteError').textContent = error.message; action.disabled = false; }
      else notice(error.message);
    }
  };
  dialog.showModal();
}

function labClone(value) {
  return JSON.parse(JSON.stringify(value));
}

function labDefaultDraft(cat) {
  return {
    title: '',
    description: '',
    direction: 'high',
    tree: labClone(cat.default_tree),
    parameters: labClone(cat.default_parameters),
  };
}

function labNodeAt(tree, path) {
  return path.reduce((node, index) => node.args[index], tree);
}

function labSetNode(draft, path, node) {
  if (!path.length) {
    draft.tree = node;
    return;
  }
  labNodeAt(draft.tree, path.slice(0, -1)).args[path[path.length - 1]] = node;
}

function labEnsureParam(draft, cat, name, type) {
  if (Object.hasOwn(draft.parameters, name)) return name;
  if (name === 'lookback' && cat.default_parameters.lookback) {
    draft.parameters.lookback = labClone(cat.default_parameters.lookback);
    return 'lookback';
  }
  draft.parameters[name] = {
    title: name,
    description: '',
    type,
    minimum: type === 'integer' ? 1 : 0,
    maximum: type === 'integer' ? 250 : 1,
    default: type === 'integer' ? 20 : 0.5,
  };
  return name;
}

function labDefaultArg(arg, draft, cat) {
  if (arg.kind === 'window' || arg.kind === 'lag') {
    const name = Object.keys(draft.parameters).find(key => draft.parameters[key].type === 'integer')
      || labEnsureParam(draft, cat, 'lookback', 'integer');
    return {kind: 'param', name};
  }
  if (arg.kind === 'quantile') return {kind: 'number', value: 0.5};
  return {kind: 'field', name: '$close'};
}

function labDefaultNode(kind, draft, cat, expect) {
  if (expect !== 'expr') {
    if (kind === 'param') {
      const type = expect === 'quantile' ? 'number' : 'integer';
      const name = Object.keys(draft.parameters).find(key => draft.parameters[key].type === type)
        || labEnsureParam(draft, cat, type === 'integer' ? 'lookback' : 'quantile', type);
      return {kind: 'param', name};
    }
    return {kind: 'number', value: expect === 'quantile' ? 0.5 : 20};
  }
  if (kind === 'field') return {kind: 'field', name: '$close'};
  if (kind === 'number') return {kind: 'number', value: 1};
  if (kind === 'param') {
    const name = Object.keys(draft.parameters)[0] || labEnsureParam(draft, cat, 'lookback', 'integer');
    return {kind: 'param', name};
  }
  const tree = labClone(cat.default_tree);
  labEnsureParam(draft, cat, 'lookback', 'integer');
  return tree;
}

function labKindOptions(expect) {
  return expect === 'expr' ? ['field', 'number', 'param', 'call'] : ['number', 'param'];
}

function labOperatorOptions(cat, selected) {
  const groups = {};
  for (const [name, item] of Object.entries(cat.operators)) {
    (groups[item.group] ||= []).push([name, item]);
  }
  return Object.entries(groups).map(([group, items]) =>
    `<optgroup label="${esc(group)}">${items.map(([name, item]) =>
      `<option value="${esc(name)}" ${name === selected ? 'selected' : ''}>${esc(item.title)}（${esc(name)}）</option>`
    ).join('')}</optgroup>`
  ).join('');
}

function labRenderNode(cat, draft, node, path, expect, argMeta) {
  const kinds = labKindOptions(expect);
  const kind = kinds.includes(node.kind) ? node.kind : kinds[0];
  const pathKey = path.join('-') || 'root';
  const kindHelp = cat.node_kinds[kind];
  let valueLabel = '';
  let valueControl = '';
  let hint = kindHelp.description;
  let children = '';
  if (kind === 'field') {
    const field = cat.fields[node.name] ? node.name : '$close';
    valueLabel = '行情字段';
    valueControl = `<select data-lab-field="${pathKey}">${Object.entries(cat.fields).map(([name, item]) =>
      `<option value="${esc(name)}" ${name === field ? 'selected' : ''}>${esc(item.title)} ${esc(name)}</option>`).join('')}</select>`;
    hint = cat.fields[field].description;
  } else if (kind === 'number') {
    valueLabel = '常数值';
    valueControl = `<input data-lab-number="${pathKey}" type="number" step="any" value="${esc(node.value ?? 1)}">`;
    hint = expect === 'window' ? '窗口必须是正整数，表示回看多少个交易日。'
      : expect === 'lag' ? '回看天数必须是正整数，表示向前取多少个交易日。'
      : expect === 'quantile' ? '分位点是 0 到 1 之间的小数。'
      : '固定数字，例如阈值、倍数或乘方次数。';
  } else if (kind === 'param') {
    const names = Object.keys(draft.parameters);
    const current = names.includes(node.name) ? node.name : names[0] || '';
    const meta = draft.parameters[current];
    valueLabel = '参数名';
    valueControl = `<select data-lab-param="${pathKey}">${names.map(name =>
      `<option value="${esc(name)}" ${name === current ? 'selected' : ''}>${esc(draft.parameters[name].title || name)}（${esc(name)}）</option>`).join('')}</select>`;
    hint = meta?.description || cat.node_kinds.param.description;
  } else {
    const op = cat.operators[node.op] ? node.op : 'Mean';
    const spec = cat.operators[op];
    valueLabel = '运算';
    valueControl = `<select data-lab-op="${pathKey}">${labOperatorOptions(cat, op)}</select>`;
    hint = spec.description;
    children = spec.args.map((arg, index) => {
      const child = node.args?.[index] || labDefaultArg(arg, draft, cat);
      return labRenderNode(cat, draft, child, path.concat(index), arg.kind, arg);
    }).join('');
  }
  return `<div class="signal labNode${path.length ? ' labChild' : ''} ${path.length >= 2 && path.length % 2 === 0 ? 'labToneDark' : ''}" data-lab-node="${pathKey}" data-lab-expect="${esc(expect)}">
    ${argMeta ? `<div class="row"><strong>${esc(argMeta.title)}</strong><small>${esc(argMeta.description)}</small></div>` : ''}
    <div class="fields">
      <label>类型
        <select data-lab-kind="${pathKey}">${kinds.map(item =>
          `<option value="${item}" ${item === kind ? 'selected' : ''}>${esc(cat.node_kinds[item].title)}</option>`).join('')}</select>
      </label>
      <label>${esc(valueLabel)}${valueControl}${labHelp(hint)}</label>
    </div>
    ${children}
  </div>`;
}

function labRenderCanvas(cat, draft, node, path, expect, argMeta) {
  const pathKey = path.join('-') || 'root';
  const label = node.kind === 'param' && draft.parameters[node.name]
    ? {type: cat.node_kinds.param.title, title: draft.parameters[node.name].title || node.name, detail: node.name}
    : node.kind === 'field'
      ? {type: cat.node_kinds.field.title, title: cat.fields[node.name]?.title || node.name, detail: node.name}
      : node.kind === 'number'
        ? {type: cat.node_kinds.number.title, title: String(node.value ?? 1), detail: expect === 'quantile' ? '分位点' : '固定数值'}
        : {type: cat.node_kinds.call.title, title: cat.operators[node.op]?.title || node.op, detail: cat.operators[node.op]?.description || node.op};
  const children = node.kind === 'call' && cat.operators[node.op]
    ? cat.operators[node.op].args.map((arg, index) => labRenderCanvas(
      cat, draft, node.args?.[index] || labDefaultArg(arg, draft, cat), path.concat(index), arg.kind, arg)).join('')
    : '';
  return `<div class="labCanvasBranch${path.length ? ' labCanvasChild' : ''}">
    <button type="button" class="labCanvasNode" data-lab-edit="${pathKey}" data-lab-expect="${esc(expect)}">
      <span class="labCanvasNodeMeta">${argMeta ? esc(argMeta.title) : '根节点'} · ${esc(label.type)}</span>
      <strong>${esc(label.title)}</strong><small>${esc(label.detail)}</small><span class="labCanvasEdit">编辑　›</span>
    </button>
    ${children ? `<div class="labCanvasChildren">${children}</div>` : ''}
  </div>`;
}

function labCollectDraft() {
  const draft = labState.draft;
  draft.title = $('labTitle')?.value ?? draft.title;
  draft.description = $('labDescription')?.value ?? draft.description;
  draft.direction = $('labDirection')?.value ?? draft.direction;
  document.querySelectorAll('[data-lab-param-name]').forEach(input => {
    const old = input.dataset.labParamName;
    if (!Object.hasOwn(draft.parameters, old)) return;
    const item = draft.parameters[old];
    const card = input.closest('[data-lab-param-card]');
    const read = field => card.querySelector('[data-lab-param-' + field + ']').value.trim();
    item.title = read('title') || item.title;
    item.description = read('desc');
    item.type = read('type');
    for (const [key,field] of [['default','default'],['minimum','min'],['maximum','max']]) {
      const value = read(field);
      if (value === '') delete item[key];
      else item[key] = Number(value);
    }
  });
  return draft;
}

function labRenameParam(draft, oldName, newName) {
  if (newName === oldName || !Object.hasOwn(draft.parameters, oldName)) return;
  if (!/^[a-z][a-z0-9_]{0,31}$/.test(newName) || Object.hasOwn(draft.parameters, newName)) {
    notice('参数名须以小写字母开头，仅含小写字母、数字和下划线，最多 32 个字符，且不能重复。');
    return;
  }
  draft.parameters[newName] = draft.parameters[oldName];
  delete draft.parameters[oldName];
  const walk = node => {
    if (node.kind === 'param' && node.name === oldName) node.name = newName;
    (node.args || []).forEach(walk);
  };
  walk(draft.tree);
}

function labRenderParams(cat, draft) {
  const entries = Object.entries(draft.parameters);
  if (!entries.length) return `<p class="muted">当前公式没有可调参数。窗口类运算默认会加入 lookback。</p>`;
  return entries.map(([name, item]) => `<div class="labParamCard" data-lab-param-card="${esc(name)}">
    <div class="row">
      <div><strong>${esc(item.title || name)}</strong><small>${esc(name)}</small></div>
      <button type="button" class="subtle" data-lab-param-remove="${esc(name)}">删除</button>
    </div>
    <div class="fields">
      <label title="${esc(cat.param_fields.name.description)}">${esc(cat.param_fields.name.title)}<input data-lab-param-name="${esc(name)}" value="${esc(name)}"></label>
      <label title="${esc(cat.param_fields.title.description)}">${esc(cat.param_fields.title.title)}<input data-lab-param-title="${esc(name)}" value="${esc(item.title || '')}"></label>
      <label title="${esc(cat.param_fields.type.description)}">${esc(cat.param_fields.type.title)}<select data-lab-param-type="${esc(name)}">
        <option value="integer" ${item.type === 'integer' ? 'selected' : ''}>整数</option>
        <option value="number" ${item.type === 'number' ? 'selected' : ''}>小数</option>
      </select></label>
      <label title="${esc(cat.param_fields.default.description)}">${esc(cat.param_fields.default.title)}<input data-lab-param-default="${esc(name)}" type="number" step="any" value="${esc(item.default ?? '')}"></label>
      <label title="${esc(cat.param_fields.minimum.description)}">${esc(cat.param_fields.minimum.title)}<input data-lab-param-min="${esc(name)}" type="number" step="any" value="${esc(item.minimum ?? '')}"></label>
      <label title="${esc(cat.param_fields.maximum.description)}">${esc(cat.param_fields.maximum.title)}<input data-lab-param-max="${esc(name)}" type="number" step="any" value="${esc(item.maximum ?? '')}"></label>
    </div>
    <label title="${esc(cat.param_fields.description.description)}">${esc(cat.param_fields.description.title)}<input data-lab-param-desc="${esc(name)}" value="${esc(item.description || '')}" placeholder="可不填"></label>
  </div>`).join('');
}

function labPayload(draft) {
  return {
    title: draft.title.trim(),
    description: draft.description.trim(),
    direction: draft.direction,
    tree: draft.tree,
    parameters: draft.parameters,
  };
}

function renderFactorLabList(cat, query = '', favoriteOnly = false) {
  const box = $('factorLab');
  if (!box) return [];
  labState.catalog = cat;
  const words = managementWords(query);
  const saved = (cat.factors || []).filter(item => (!favoriteOnly || item.favorite) && words.every(word =>
    [item.title, item.key, item.formula, item.description, labParamText(item.parameters)].join(' ').toLowerCase().includes(word)));
  if (saved.length) {
    box.innerHTML = `<div class="deck">${saved.map(item => labFactorCard(cat, item)).join('')}</div>`;
  } else {
    const filtered = words.length > 0 || favoriteOnly;
    box.innerHTML = managementEmpty(
      filtered ? '没有匹配的自定义因子。' : '还没有自定义因子。',
      filtered ? '' : '<a class="btn primary" href="#factor/lab/new">＋ 开始拼接第一个因子</a>',
    );
  }
  return saved;
}

function renderFactorLabEditor(cat) {
  if (!labState.draft) labState.draft = labDefaultDraft(cat);
  const draft = labState.draft;
  page.innerHTML = `<a class="back" href="#factor/lab">← 返回因子实验</a>
    <section class="labHero">
      <div><small class="eyebrow">因子实验</small>
        <h1>${labState.editingId ? '编辑自定义因子' : '新建自定义因子'}</h1>
        <p>用可视化节点组合公式，保存后可在单因子检验、回测和每日选股中使用。</p>
      </div>
      <span class="pill">自定义因子</span>
    </section>
    <div id="labEditor" class="labEditor">
      <div class="labMain">
        <section class="labCard labIdentity">
          <div class="labSectionHead"><div><small class="eyebrow">基本信息</small><h2>因子定义</h2></div></div>
          <div class="fields">
            <label title="${esc(cat.form.title.description)}">${esc(cat.form.title.title)}<input id="labTitle" maxlength="64" value="${esc(draft.title)}" placeholder="例如：收盘均线"></label>
            <label title="${esc(cat.form.direction.description)}">${esc(cat.form.direction.title)}<select id="labDirection">${Object.entries(cat.directions).map(([key, item]) =>
              `<option value="${esc(key)}" ${draft.direction === key ? 'selected' : ''}>${esc(item.title)}</option>`).join('')}</select></label>
          </div>
          <label title="${esc(cat.form.description.description)}">${esc(cat.form.description.title)}<textarea id="labDescription" maxlength="300" rows="3" placeholder="可选，说明这个分数在衡量什么">${esc(draft.description)}</textarea></label>
          <p class="labHint">${esc(cat.directions[draft.direction].description)}</p>
        </section>
        <section class="labCard labFormulaCard">
          <div class="labSectionHead"><div><small class="eyebrow">公式构建器</small><h2>${esc(cat.form.tree.title)}</h2></div><span class="pill">从外到内编辑</span></div>
          <p class="labHint">${esc(cat.form.tree.description)}</p>
          <div id="labTree" class="labTree">${labRenderCanvas(cat, draft, draft.tree, [], 'expr')}</div>
        </section>
      </div>
      <aside class="labSide">
        <section class="labCard labSideCard">
          <div class="labSectionHead"><div><small class="eyebrow">可复用配置</small><h2>${esc(cat.form.parameters.title)}</h2></div>
            <button type="button" id="labAddParam">添加参数</button></div>
          <p class="labHint">${esc(cat.form.parameters.description)}</p>
          <div id="labParams">${labRenderParams(cat, draft)}</div>
        </section>
        <section class="labCard labPreviewCard">
          <div class="labSectionHead"><div><small class="eyebrow">输出检查</small><h2>${esc(cat.form.expression.title)}</h2></div><span class="pill">预览</span></div>
          <pre id="labPreview" class="labPreviewCode">${esc(labState.preview || '点击下方“预览公式”后显示生成结果。')}</pre>
          <p class="labHint">${esc(cat.form.expression.description)}</p>
        </section>
        <section class="labActions">
          <div id="labError" class="error" role="alert"></div>
          <p class="labHint">预览通过后再保存，因子会进入因子库。</p>
          <div class="tools"><button type="button" id="labPreviewBtn">预览公式</button>
            <button type="button" class="primary" id="labSave">${labState.editingId ? '保存修改' : '保存因子'}</button></div>
        </section>
      </aside>
    </div>
    <dialog id="labNodeDialog" aria-labelledby="labNodeTitle"></dialog>`;
  bindFactorLabEditor(cat);
}

function bindFactorLabEditor(cat) {
  const box = $('labEditor');
  const redraw = () => {
    labCollectDraft();
    renderFactorLabEditor(cat);
  };
  const pathOf = key => key === 'root' || !key ? [] : key.split('-').map(Number);
  const nodeStack = [];
  $('labNodeDialog').onclose = () => { nodeStack.length = 0; };
  const renderCanvas = () => {
    $('labTree').innerHTML = labRenderCanvas(cat, labState.draft, labState.draft.tree, [], 'expr');
  };
  const openNode = (path, expect, push = true) => {
    const dialog = $('labNodeDialog');
    if (!dialog.open) nodeStack.length = 0;
    if (push) nodeStack.push({path, expect});
    const renderNodeEditor = () => {
      const node = labNodeAt(labState.draft.tree, path);
      const kinds = labKindOptions(expect);
      const kind = kinds.includes(node.kind) ? node.kind : kinds[0];
      let body = '';
      if (kind === 'field') {
        const field = cat.fields[node.name] ? node.name : '$close';
        body = `<label>行情字段<select data-lab-modal-field>${Object.entries(cat.fields).map(([name, item]) =>
          `<option value="${esc(name)}" ${name === field ? 'selected' : ''}>${esc(item.title)}（${esc(name)}）</option>`).join('')}</select></label>`;
      } else if (kind === 'number') {
        body = `<label>${expect === 'quantile' ? '分位点' : '数值'}<input data-lab-modal-number type="number" step="any" value="${esc(node.value ?? 1)}"></label>
          <p class="labHint">${expect === 'quantile' ? '分位点应在 0 到 1 之间。' : '可以填写固定阈值、倍数或次数。'}</p>`;
      } else if (kind === 'param') {
        const names = Object.keys(labState.draft.parameters);
        body = names.length ? `<label>参数<select data-lab-modal-param>${names.map(name =>
          `<option value="${esc(name)}" ${name === node.name ? 'selected' : ''}>${esc(labState.draft.parameters[name].title || name)}（${esc(name)}）</option>`).join('')}</select></label>`
          : '<p class="empty">还没有可用参数，请先添加参数。</p>';
      } else {
        const op = cat.operators[node.op] ? node.op : 'Mean';
        const spec = cat.operators[op];
        body = `<label>运算<select data-lab-modal-op>${labOperatorOptions(cat, op)}</select></label>
          <div class="labModalArgs">${spec.args.map((arg, index) => {
            const child = node.args?.[index] || labDefaultArg(arg, labState.draft, cat);
            const childLabel = child.kind === 'call' ? cat.operators[child.op]?.title || child.op
              : child.kind === 'field' ? cat.fields[child.name]?.title || child.name
                : child.kind === 'param' ? labState.draft.parameters[child.name]?.title || child.name : String(child.value ?? 1);
            const childPath = path.concat(index).join('-');
            return `<button type="button" class="labModalArg" data-lab-modal-child="${childPath}" data-lab-modal-child-expect="${esc(arg.kind)}"><span><strong>${esc(arg.title)}</strong><small>${esc(childLabel)}</small></span><span>编辑　›</span></button>`;
          }).join('')}</div>`;
      }
      const backLabel = nodeStack.length > 1 ? '返回上一级' : '关闭';
      dialog.innerHTML = `<div><small class="eyebrow">节点编辑</small><h2 id="labNodeTitle">编辑公式节点</h2></div>
        <p class="labHint">选择节点类型后编辑当前节点的内容。</p>
        <label>节点类型<select data-lab-modal-kind>${kinds.map(item =>
          `<option value="${item}" ${item === kind ? 'selected' : ''}>${esc(cat.node_kinds[item].title)}</option>`).join('')}</select></label>
        <div class="labModalBody">${body}</div>
        <div class="labModalFooter"><button type="button" data-lab-modal-back>${backLabel}</button></div>`;
      const back = () => {
        if (nodeStack.length > 1) {
          nodeStack.pop();
          const previous = nodeStack[nodeStack.length - 1];
          openNode(previous.path, previous.expect, false);
        } else {
          nodeStack.length = 0;
          dialog.close();
        }
      };
      dialog.oncancel = event => { event.preventDefault(); back(); };
      dialog.querySelectorAll('[data-lab-modal-back]').forEach(button => button.onclick = back);
      dialog.querySelector('[data-lab-modal-kind]').onchange = event => {
        labSetNode(labState.draft, path, labDefaultNode(event.target.value, labState.draft, cat, expect));
        renderCanvas();
        renderNodeEditor();
      };
      const field = dialog.querySelector('[data-lab-modal-field]');
      if (field) field.onchange = event => { labSetNode(labState.draft, path, {kind: 'field', name: event.target.value}); renderCanvas(); renderNodeEditor(); };
      const param = dialog.querySelector('[data-lab-modal-param]');
      if (param) param.onchange = event => { labSetNode(labState.draft, path, {kind: 'param', name: event.target.value}); renderCanvas(); renderNodeEditor(); };
      const op = dialog.querySelector('[data-lab-modal-op]');
      if (op) op.onchange = event => {
        const spec = cat.operators[event.target.value];
        labSetNode(labState.draft, path, {kind: 'call', op: event.target.value,
          args: spec.args.map(arg => labDefaultArg(arg, labState.draft, cat))});
        renderCanvas();
        renderNodeEditor();
      };
      const number = dialog.querySelector('[data-lab-modal-number]');
      if (number) number.oninput = event => {
        labSetNode(labState.draft, path, {kind: 'number', value: Number(event.target.value)});
        renderCanvas();
      };
      dialog.querySelectorAll('[data-lab-modal-child]').forEach(button => button.onclick = () =>
        openNode(pathOf(button.dataset.labModalChild), button.dataset.labModalChildExpect));
    };
    renderNodeEditor();
    if (!dialog.open) dialog.showModal();
  };
  box.onchange = e => {
    const t = e.target;
    labCollectDraft();
    if (t.id === 'labDirection') { redraw(); return; }
    const kindKey = t.dataset.labKind;
    if (kindKey != null) {
      const path = pathOf(kindKey);
      const expect = t.closest('[data-lab-node]')?.dataset.labExpect || 'expr';
      labSetNode(labState.draft, path, labDefaultNode(t.value, labState.draft, cat, expect));
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labField != null) {
      const path = pathOf(t.dataset.labField);
      labSetNode(labState.draft, path, {kind: 'field', name: t.value});
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labParam != null) {
      const path = pathOf(t.dataset.labParam);
      labSetNode(labState.draft, path, {kind: 'param', name: t.value});
      renderFactorLabEditor(cat);
      return;
    }
    if (t.dataset.labOp != null) {
      const path = pathOf(t.dataset.labOp);
      const spec = cat.operators[t.value];
      labSetNode(labState.draft, path, {
        kind: 'call', op: t.value,
        args: spec.args.map(arg => labDefaultArg(arg, labState.draft, cat)),
      });
      renderFactorLabEditor(cat);
    }
  };
  box.oninput = e => {
    const t = e.target;
    if (t.dataset.labNumber != null) {
      const path = pathOf(t.dataset.labNumber);
      labSetNode(labState.draft, path, {kind: 'number', value: Number(t.value)});
    }
  };
  box.onclick = async e => {
    const t = e.target.closest('button, a');
    if (!t) return;
    if (t.dataset.labEdit != null) {
      openNode(pathOf(t.dataset.labEdit), t.dataset.labExpect || 'expr');
      return;
    }
    if (t.dataset.labParamRemove) {
      labCollectDraft();
      delete labState.draft.parameters[t.dataset.labParamRemove];
      renderFactorLabEditor(cat);
      return;
    }
    if (t.id === 'labAddParam') {
      labCollectDraft();
      let i = 1, name = 'param1';
      while (labState.draft.parameters[name]) name = 'param' + (++i);
      labEnsureParam(labState.draft, cat, name, 'integer');
      renderFactorLabEditor(cat);
      return;
    }
    if (t.id === 'labPreviewBtn' || t.id === 'labSave') {
      if (t.disabled) return;
      const draft = labClone(labCollectDraft());
      const editingId = labState.editingId;
      t.disabled = true;
      $('labError').textContent = '';
      try {
        const preview = await api('factor/lab/preview', labPayload(draft));
        if (!t.isConnected) return;
        labState.preview = preview.formula;
        $('labPreview').textContent = labState.preview;
        if (t.id === 'labSave') {
          const saved = editingId
            ? await factorApi('factor/lab/' + editingId, 'PUT', labPayload(draft))
            : await factorApi('factor/lab', 'POST', labPayload(draft));
          if (!t.isConnected) return;
          labState.editingId = saved.id;
          labState.catalog = await api('factor/lab');
          if (!t.isConnected) return;
          labState.draft = {
            title: saved.title, description: saved.description, direction: saved.direction,
            tree: labClone(saved.tree), parameters: labClone(saved.parameters),
          };
          notice('已保存自定义因子，可到单因子检验、回测和每日选股中选用。');
          location.hash = '#factor/lab';
        }
      } catch (err) {
        if (t.isConnected) $('labError').textContent = err.message;
      } finally {
        t.disabled = false;
      }
    }
  };
  box.querySelectorAll('[data-lab-param-name]').forEach(input => {
    input.onchange = () => {
      labCollectDraft();
      labRenameParam(labState.draft, input.dataset.labParamName, input.value.trim());
      renderFactorLabEditor(cat);
    };
  });
}

async function renderFactorLabPage(current, idParam) {
  const signal = typeof navRequests !== 'undefined' ? navRequests.next('factor-lab') : undefined;
  const cat = await api('factor/lab', undefined, undefined, signal ? {signal} : undefined);
  if (current !== version) return;
  labState.catalog = cat;
  if (!idParam || idParam === 'new') {
    labState.editingId = null;
    labState.draft = labDefaultDraft(cat);
    labState.preview = '';
  } else {
    const item = (cat.factors || []).find(row => row.id === Number(idParam));
    if (!item) throw Error('找不到这个自定义因子');
    labState.editingId = item.id;
    labState.draft = {
      title: item.title, description: item.description, direction: item.direction,
      tree: labClone(item.tree), parameters: labClone(item.parameters),
    };
    labState.preview = item.formula;
  }
  renderFactorLabEditor(cat);
}

