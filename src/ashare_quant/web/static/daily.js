import {fields, scale, screeningSources, sourceInfo} from './screening.js';

const endpoint = 'factor/daily';
const active = report => ['queued', 'running', 'cancelling'].includes(report.status);

function planForm(state, sources) {
  const {plan, pinned, enabled} = state;
  const provider = opts.factor_ai;
  const custom = plan && plan.mode !== 'auto';
  const missing = custom && !sources.some(source => source.value === plan.source);
  const rules = plan?.rules;
  if (provider.mode === 'unconfigured') return '<p>请先在<a href="#factor/ai">AI 选因子</a>中配置模型。</p>';
  return `<form id="dailyPlan">
    <label>研究模式<select name="mode">
      ${option('auto', 'AI 自主研究', custom ? 'custom' : 'auto')}
      ${option('custom', '自定义研究', custom ? 'custom' : 'auto')}
    </select></label>
    <fieldset id="autoStudy">
      <label>历史记忆范围<select name="memory_days">
        ${[7, 30, 90].map(n => option(n, '最近 ' + n + ' 天', plan?.memory_days ?? 30)).join('')}
      </select></label>
      <p>AI 结合样本内期末的市场状态和历史成败摘要选题。每次最多发送 12 条公式示例，样本外结果只供人工复核。</p>
      <b>标准沪深 300</b>
      <p>初始资金 60,000 元 · 持股 5 只 · 每 20 日调仓 · 满仓 · 基准沪深 300</p>
      <p>买费率 0.05% · 卖费率 0.15% · 最低 5 元 · 滑点 10 个基点，至少 1 档</p>
    </fieldset>
    <fieldset id="customStudy">
    <label>研究方向<textarea name="prompt" required rows="3" maxlength="500"
      placeholder="例如，寻找成交活跃且日内波幅收窄的股票">${esc(custom ? plan.prompt : '')}</textarea></label>
    ${sources.length ? '' : '<p>自定义研究需要先完成一条<a href="#new">单策略回测</a>。</p>'}
    <label>回测方案<select name="source" required>
      ${missing ? '<option value="">原方案已清理，修改计划时请重新选择</option>' : ''}
      ${sources.map(s => option(s.value, s.label, plan?.source)).join('')}
    </select></label>
    <div id="dailySource"></div>
    </fieldset>
    <p>${provider.mode === 'demo' ? '本地演示，使用内置示例。' :
      esc(provider.model) + ' · 每轮调用一次模型，生成研究方向对应的候选公式。'}</p>
    <div class="fields screenFields">
      ${input('count', '每次生成候选数', plan?.count ?? 3, 'type="number" min="1" max="5"')}
      ${input('train_days', '样本内交易日', plan?.train_days ?? 252)}
      ${input('holdout_days', '样本外交易日（0 为关闭）', plan?.holdout_days ?? 60, 'type="number" min="0"')}
    </div>
    <p>以最新交易日为终点，最后一段用于样本外验证。相邻日报的验证区间会重叠。</p>
    <details><summary>筛选规则</summary>
      <div class="fields screenFields">${fields.map(([key, title, fallback, min, max, step]) =>
        input(key, title, rules ? +(rules[key] * scale(key)).toFixed(8) : fallback,
          `type="number" min="${min}" max="${key === 'wins' ? 1 : max}" step="${step ?? 'any'}"`)).join('')}</div>
      <label class="check list"><input type="checkbox" name="neighbors" ${rules?.neighbors ? 'checked' : ''}>加测相邻持股数</label>
    </details>
    ${pinned ? '<p>固定行情模式仅支持手动运行。</p>' : `<label class="check list"><input name="enabled" type="checkbox"
       ${enabled || !plan ? 'checked' : ''}>每个交易日 23:30（北京时间）自动研究一次</label>
       <p>使用最新可用行情。即使行情未更新，也会研究新的因子。错过的日期不补跑。</p>`}
    <div class="tools"><button type="submit" class="primary">保存计划</button>
      <button type="button" data-action="close">取消</button></div>
  </form>`;
}

function candidate(item) {
  const status = {passed: '通过', rejected: '淘汰', failed: '异常', interrupted: '中断', waiting: '等待中'};
  return `<div class="list">
    <div class="row"><b>${esc(item.title)}</b><span>${status[item.status] || labels[item.status] || esc(item.stage)}</span></div>
    ${item.benchmark_error ? `<p class="error">${esc(item.benchmark_error)}</p>` : ''}
    <p>${esc(item.stage)} · ${esc(item.reason || '等待结果')}${item.validation ? ' · 样本外超额收益 ' + pct(item.validation.excess_return) : ''}</p>
    <div class="tools">
      ${item.lifecycle === 'deleted' ? '<small>候选已删除</small>' :
        `<a href="#factor/candidates/${encodeURIComponent(item.candidate_id)}">${item.lifecycle === 'admitted' ? '已入库' : '复核候选'} →</a>`}
      ${item.run ? `<a href="#trials/${esc(item.run)}">实验记录</a>
        ${item.removed ? '<small>回测明细已清理</small>' : `<a href="#batch/${esc(item.run)}">稳健性与验证</a>`}` : ''}
    </div></div>`;
}

function memorySummary(report) {
  const {memory, market} = report;
  if (!memory) return '';
  const outcomes = Object.entries(memory.outcomes).map(([name, n]) => esc(name) + ' ' + n);
  return `<div class="aiNote">
    <b>选题依据</b><p>${esc(report.rationale)}</p>
    <p>样本内截至 ${esc(market.date)} · 市场状态 ${esc(market.label)} · 近 ${memory.days} 天参考 ${memory.total} 条不同公式</p>
    ${memory.total ? `<p>${outcomes.join(' · ')}</p>
      <details data-memory="${esc(report.job)}"><summary>查看本轮使用的研究记忆</summary>
        ${[memory.families, memory.regimes].map(groups => `<p>${Object.entries(groups).map(([name, stats]) =>
          esc(name) + ' · 样本内通过 ' + stats.passed + ' / ' + stats.total).join('　')}</p>`).join('')}
        ${memory.examples.map(item => `<p><code>${esc(item.expression)}</code> · ${esc(item.result)}</p>`).join('')}
      </details>` : '<p>暂无可参考的同类记录，本轮从市场状态和公式规则出发。</p>'}
  </div>`;
}

function reportCard(report, retryable, expanded) {
  const busy = active(report);
  const review = report.reviewed ? '已复核' : report.review ? `${report.review} 个待复核` : '';
  return `<section class="dailyReport">
    <div class="row"><h3>研究日期 ${esc(report.research_day)}${report.attempt > 1 ? ' · 第 ' + report.attempt + ' 次' : ''}</h3>
      <div class="tools"><b>${review}</b>${pill(report.status)}</div></div>
    <p>${report.market_end ? '行情截至 ' + esc(report.market_end) : '行情版本 ' + esc(report.snapshot)} · ${fmt(report.created * 1000)} · ${report.trigger === 'auto' ? '自动' : '手动'} · ${report.demo ? '本地演示' : esc(report.model)} · ${esc(report.prompt)}</p>
    ${memorySummary(report)}
    ${busy ? `<progress max="100" value="${report.progress}"></progress><p>${esc(report.stage)}</p>` : ''}
    ${report.error ? `<p class="error">${esc(report.error)}</p>` : ''}
    <div class="dailyCounts">${[['有效候选', report.generated], ['通过', report.passed], ['淘汰', report.rejected], ['异常', report.failed]]
      .map(([label, n]) => `<div><small>${label}</small><b>${n}</b></div>`).join('')}</div>
    <details data-report="${esc(report.job)}" ${expanded ? 'open' : ''}><summary>各阶段尝试与候选结果</summary>
      <p>请求 ${report.requested} 个 · 生成 ${report.generated} 个有效候选 · 跳过 ${report.skipped} 条模型建议</p>
      <p>${report.windows.map((w, i) => (i ? '样本外' : '样本内') + ' ' + esc(w.actual_start) + ' 至 ' + esc(w.actual_end)).join(' · ')}</p>
      <div class="tools">${Object.entries(report.attempts).map(([stage, n]) => `<span>${esc(stage)} <b>${n}</b></span>`).join('')}</div>
      ${report.items.map(candidate).join('')}
    </details>
    <div class="tools list">
      ${report.screening ? `<a href="#factor/screen/${encodeURIComponent(report.job)}">筛选详情 →</a>` : ''}
      ${busy ? '<a href="#jobs">查看任务队列</a>' :
        `<button class="subtle" data-action="review" data-job="${esc(report.job)}">${report.reviewed ? '撤销复核' : '标为已复核'}</button>`}
      ${report.reviewed ? `<button class="subtle" data-action="archive" data-job="${esc(report.job)}">${report.archived ? '恢复日报' : '归档日报'}</button>` : ''}
      ${retryable ? `<button data-action="retry" data-job="${esc(report.job)}">${report.generated ? '复用候选重试' : '重新生成并筛选'}</button>` : ''}
    </div></section>`;
}

export function dailyPage(current, container, job = null) {
  let view = 'current', query = '';
  let state, timer, stopped = false, saving = false, editing = false, pageNumber = 1, sequence = 0;
  const req = typeof createRequestScope === 'function' ? createRequestScope() : null;
  const mounted = () => !stopped && current === version && container.isConnected;
  dispose = () => {
    stopped = true;
    clearTimeout(timer);
    req?.abortAll();
    container.removeEventListener('click', handleAction);
  };

  function poll() {
    if (!mounted()) return;
    const filter = job ? null : $('reportFilter');
    if (document.hidden || (filter && (filter.contains(document.activeElement) || filter.elements.query.value !== query))) {
      timer = setTimeout(poll, 3000);
    } else {
      refresh(true);
    }
  }

  async function refresh(background = false) {
    const request = ++sequence;
    clearTimeout(timer);
    try {
      const params = new URLSearchParams({page:pageNumber, view, q:query});
      if (job) params.set('job',job);
      const data = await api(endpoint + '?' + params, undefined, undefined, {
        signal: req?.next('list'), priority: background ? 'low' : undefined
      });
      if (!mounted() || sequence !== request || editing) return;
      const open = new Set([...container.querySelectorAll('[data-report][open]')].map(node => node.dataset.report));
      const openMemory = new Set([...container.querySelectorAll('[data-memory][open]')].map(node => node.dataset.memory));
      const firstLoad = !state;
      state = data;
      const {plan, market, enabled, reports, pinned} = data;
      const {latest, counts} = data;
      if (job) {
        const report = reports[0];
        container.innerHTML = `<div class="row"><a href="#research">← 研究总览</a><a href="#factor/daily">全部日报 →</a></div>
          <h1 class="title">研究日报</h1>` + (report ? reportCard(report, false, firstLoad || open.has(job)) :
          '<section class="empty">找不到这份日报。</section>');
        for (const el of container.querySelectorAll('[data-memory]')) {
          if (openMemory.has(el.dataset.memory)) el.open = true;
        }
        if (report && active(report)) timer = setTimeout(poll, 3000);
        return;
      }
      const automatic = enabled && !pinned;
      const changed = plan && (plan.provider.url !== opts.factor_ai.url || plan.provider.model !== opts.factor_ai.model);
      container.innerHTML = `<section class="aiResearch">
        <div class="row"><h2>每日研究计划</h2><b>${automatic ? '已启用' : plan ? '自动运行已暂停' : '待设置'}</b></div>
        ${plan ? `<p>${plan.mode === 'auto' ? 'AI 自主研究 · 参考近 ' + plan.memory_days + ' 天的样本内结果' : esc(plan.prompt)}</p>
          <p>${esc(plan.base.name)} · ${esc(plan.provider.model)} · 每次 ${plan.count} 个候选 · 样本内 ${plan.train_days} 日 · 样本外 ${plan.holdout_days} 日</p>` : ''}
        ${pinned ? '<p>当前为固定行情模式。</p>' :
          `<p>${market.enabled ? '每日 ' + esc(market.time) + ' 检查行情更新' : '行情自动更新已关闭，可在数据管理开启'} · <a href="#data">数据管理 →</a></p>`}
        ${automatic ? '<p>每个交易日 23:30（北京时间）使用最新可用行情研究一次。行情未更新也会运行，休市日跳过，不补跑。当天已手动运行则跳过自动研究。</p>' : ''}
        ${changed ? '<p class="error">AI 配置已变更，请编辑计划并重新确认模型。</p>' : ''}
        <div id="dailyControls" class="tools">
          <button data-action="edit" class="${plan ? 'subtle' : 'primary'}">${plan ? '编辑计划' : '设置研究计划'}</button>
          ${automatic ? '<button class="subtle" data-action="pause">暂停自动运行</button>' : ''}
          ${plan && !changed && !latest && pageNumber === 1 ? '<button class="primary" data-action="run">用当前行情运行一次</button>' : ''}
        </div><div id="dailyEditor"></div></section>
        <div class="row list"><h2>研究日报</h2><button class="subtle" data-action="refresh">刷新</button></div>
        <section>
          <form id="reportFilter" class="tools">
            <select name="view" aria-label="日报状态">
              ${option('current', '当前日报（' + (counts.total - counts.archived) + '）', view)}
              ${option('pending', '未复核（' + counts.pending + '）', view)}
              ${option('reviewed', '已复核', view)}
              ${option('archive', '已归档（' + counts.archived + '）', view)}
            </select>
            <input name="query" type="search" maxlength="100" aria-label="搜索日报" placeholder="研究日期、行情日期、方向或候选名称" value="${esc(query)}">
            <button>搜索</button>
          </form>
          <p>复核满 90 天的日报自动归档，可随时恢复。仅在归档日报中淘汰或失败的无备注候选会同步收起。</p>
        </section>
        ${reports.map((report, i) => reportCard(report,
          latest === report.job && ['failed', 'cancelled'].includes(report.status),
          open.has(report.job) || (firstLoad && i === 0))).join('') || '<section class="empty">当前条件下暂无研究日报。</section>'}
        <div class="tools list">${pageNumber > 1 ? '<button data-action="prev">上一页</button>' : ''}
          ${data.more ? '<button data-action="next">下一页</button>' : ''}</div>`;
      for (const el of container.querySelectorAll('[data-memory]')) {
        if (openMemory.has(el.dataset.memory)) el.open = true;
      }
      const filter = $('reportFilter');
      filter.onsubmit = event => {
        event.preventDefault();
        query = filter.elements.query.value.trim();
        view = filter.elements.view.value;
        pageNumber = 1;
        refresh();
      };
      filter.elements.view.onchange = () => filter.requestSubmit();
      if (reports.some(active)) timer = setTimeout(poll, 3000);
      else if (automatic && pageNumber === 1) timer = setTimeout(poll, 60000);
    } catch (error) {
      if (typeof isAbortError === 'function' && isAbortError(error)) return;
      if (mounted()) {
        if (!state) {
          const nav = job ? '<div class="row"><a href="#research">← 研究总览</a><a href="#factor/daily">全部日报 →</a></div>' : '';
          container.innerHTML = `${nav}<section class="error" role="alert">${esc(error.message)}</section>`;
        }
        notice(error.message);
      }
    }
  }

  async function send(body) {
    if (saving) return;
    saving = true;
    clearTimeout(timer);
    sequence++;
    try {
      await api(endpoint, body);
      if (!mounted()) return;
      editing = false;
      if (['save', 'run', 'retry'].includes(body.action)) {
        pageNumber = 1;
        view = 'current';
        query = '';
      } else if (state.reports.length === 1 && pageNumber > 1) pageNumber--;
      notice();
      await refresh();
    } catch (error) {
      if (mounted()) notice(error.message);
    } finally {
      saving = false;
    }
  }

  async function edit() {
    editing = true;
    clearTimeout(timer);
    const sources = screeningSources(await api('runs'));
    if (!mounted() || !editing) return;
    const editor = $('dailyEditor');
    editor.innerHTML = planForm(state, sources);
    const form = $('dailyPlan');
    if (!form) {
      editing = false;
      return;
    }
    $('dailyControls').hidden = true;
    const controls = form.elements;
    controls.source.onchange = () => {
      const source = sources.find(s => s.value === controls.source.value);
      $('dailySource').innerHTML = source ? sourceInfo(source.config, source.options, source.config.strategies[0].count) : '';
    };
    controls.mode.onchange = () => {
      const auto = controls.mode.value === 'auto';
      $('autoStudy').hidden = $('autoStudy').disabled = !auto;
      $('customStudy').hidden = $('customStudy').disabled = auto;
    };
    controls.mode.onchange();
    controls.source.onchange();
    controls.mode.focus();
    form.onsubmit = event => {
      event.preventDefault();
      const rules = Object.fromEntries(fields.map(([key]) => [key, controls[key].valueAsNumber / scale(key)]));
      const holdout = controls.holdout_days.valueAsNumber;
      rules.neighbors = controls.neighbors.checked;
      rules.holdout = holdout > 0;
      const mode = controls.mode.value;
      const settings = mode === 'auto' ? {memory_days:Number(controls.memory_days.value)} :
        {source:controls.source.value, prompt:controls.prompt.value};
      send({action:'save', mode, ...settings, snapshot:state.snapshot, provider:opts.factor_ai, enabled:!!controls.enabled?.checked,
        count:controls.count.valueAsNumber,
        train_days:controls.train_days.valueAsNumber, holdout_days:holdout, rules});
    };
  }

  async function handleAction(event) {
    const button = event.target.closest('button[data-action]');
    if (!button || saving) return;
    const {action, job} = button.dataset;
    if (action === 'edit') {
      try { await edit(); }
      catch (error) { editing = false; if (mounted()) notice(error.message); }
      return;
    }
    if (action === 'pause') return send({action});
    if (action === 'archive') return send({action, job, archived:!state.reports.find(r => r.job === job).archived});
    if (action === 'review') return send({action, job, reviewed:!state.reports.find(r => r.job === job).reviewed});
    if (action === 'run' || action === 'retry') {
      return send({action, job, fingerprint:state.plan.fingerprint, snapshot:state.snapshot});
    }
    editing = false;
    if (action === 'next') pageNumber++;
    if (action === 'prev') pageNumber--;
    await refresh();
  }
  container.addEventListener('click', handleAction);
  return refresh();
}
