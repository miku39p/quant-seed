function mountChart(data, prefix='') {
  const $ = id => document.getElementById(prefix+id);
  if (!data?.dates?.length || !data.lines?.length) {
    const empty = () => {};
    empty.redraw = empty;
    return empty;
  }
  const dateText = i => String(data.dates[i] ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
  const amount = data.amount === true;
  const svg = $('graph'), range = $('timeline'), last = data.dates.length - 1;
  const colors = ['#007c70','#ce6419','#7054b1','#1c72aa','#aa4671','#83601d','#367b38','#ad4b33','#466486'];
  const lines = data.lines.map((line, i) => {
    const label = document.createElement('label');
    const box = document.createElement('input'), value = document.createElement('b');
    const color = line.benchmark ? '#637785' : colors[i % colors.length];
    box.type = 'checkbox';
    box.checked = true;
    box.style.accentColor = color;
    box.addEventListener('change', () => {
      if (!lines.some(l => l.box.checked)) box.checked = true;
      draw();
    });
    label.append(box, line.name, value);
    $('legend').append(label);
    return {...line, nav:amount?line.nav:line.nav.map(v => v - 1), box, value, color};
  });
  const activeTab = $('tabs')?.querySelector('button[aria-pressed="true"]');
  let mode = activeTab?.dataset.mode || 'nav', left = 52, right, bottom, x, y;
  if (activeTab) svg.setAttribute('aria-label',activeTab.textContent+'曲线');
  range.max = last;
  range.value = last;
  // -1 表示首次交易前，真实交易日仍从 0 编号，和每日账户一一对应。
  const format = v => amount ? v.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}) :
    (v > 0 ? '+' : '') + (100*v).toFixed(2) + '%';
  function point(i) {
    range.value = i;
    const date = i < 0 ? '期初' : data.dates[i];
    $('stamp').textContent = date;
    range.setAttribute('aria-valuetext', date);
    let marks = '<path d="M'+x(i)+' 12V'+bottom+'" stroke="#819b9d" stroke-dasharray="3 3"/>';
    for (const line of lines) {
      const v = i < 0 ? 0 : line[mode][i];
      line.value.textContent = line.box.checked ? format(v) : '';
      if (line.box.checked) marks += '<circle cx="'+x(i)+'" cy="'+y(v)+'" r="4" fill="'+line.color+'" stroke="white" stroke-width="1.5"/>';
    }
    $('marks').innerHTML = marks;
  }
  function draw() {
    const width = Math.max(220, svg.clientWidth), height = width < 480 ? 220 : 282;
    right = width - 8;
    bottom = height - 28;
    svg.setAttribute('viewBox','0 0 '+width+' '+height);
    svg.setAttribute('height',height);
    let low = 0, high = 0;
    const shown = lines.filter(l => l.box.checked);
    for (const line of shown) for (const v of line[mode]) {
      low = Math.min(low, v); high = Math.max(high, v);
    }
    // Keep the origin visible for both percentage and currency scales.
    const scale = amount && Math.max(Math.abs(low),Math.abs(high))>=10000 ? 10000 : 1;
    const target = Math.max(high-low, amount ? .04 : .01)/4;
    const unit = 10 ** Math.floor(Math.log10(target));
    const step = [1, 2, 2.5, 5, 10].find(n => n*unit >= target) * unit;
    const firstTick = low===high ? -4 : Math.floor(low/step), lastTick = Math.ceil(high/step);
    low = firstTick*step;
    high = lastTick*step;
    x = i => left + (right-left)*(i+1)/(last+1);
    y = v => 12 + (bottom-12)*(high-v)/(high-low);
    let html = '<g font-size="11" fill="#516770">';
    for (let tick=firstTick; tick<=lastTick; tick++) {
      const v = tick*step;
      const label = amount ? Number((v/scale).toPrecision(4))+(scale===10000?'万':'') :
        Number((v*100).toFixed(2))+'%';
      const stroke = tick ? '#e1eaea' : '#9fbab6';
      html += '<path d="M'+left+' '+y(v)+'H'+right+'" stroke="'+stroke+'"/><text x="'+(left-7)+'" y="'+(y(v)+4)+'" text-anchor="end">'+label+'</text>';
    }
    const steps = Math.min(last+1, width < 460 ? 2 : 4);
    for(let k=0; k<=steps; k++) {
      const i = Math.round((last+1)*k/steps)-1;
      const anchor = !k ? 'start' : k===steps ? 'end' : 'middle';
      const date = dateText(i);
      const caption = i < 0 ? '期初' : last > 240 ? date.slice(0,7) : date.slice(5);
      html += '<text x="'+x(i)+'" y="'+(height-5)+'" text-anchor="'+anchor+'">'+caption+'</text>';
    }
    html += '</g>';
    for(const line of shown) {
      const pts = x(-1)+','+y(0)+' '+line[mode].map((v,i) => x(i).toFixed(2)+','+y(v).toFixed(2)).join(' ');
      html += '<polyline points="'+pts+'" fill="none" stroke="'+line.color+'" stroke-width="2" stroke-linejoin="round"'+(line.benchmark?' stroke-dasharray="5 3"':'')+'/>';
    }
    let signals = '';
    if (data.signals && mode === 'nav') {
      const account = lines[0];
      for (const i of data.signals) {
        if (!Number.isInteger(i) || i < 0 || i > last || !account.box.checked) continue;
        signals += '<circle class="signalDot" data-signal="'+i+'" cx="'+x(i)+'" cy="'+y(account.nav[i])+'" r="5.5" fill="#f2a33a" stroke="white" stroke-width="1.8"><title>'+dateText(i)+' 信号，点击查看详情</title></circle>';
      }
    }
    svg.innerHTML = html+'<g id="'+prefix+'signals">'+signals+'</g><g id="'+prefix+'marks"></g>';
    point(+range.value);
  }
  function inspect(e) {
    const pos = e.clientX - svg.getBoundingClientRect().left;
    point(Math.min(last,Math.max(-1,Math.round((last+1)*(pos-left)/(right-left))-1)));
  }
  const events = new AbortController();
  const options = {signal:events.signal};
  svg.addEventListener('pointerdown',e => {
    const dot = e.target.closest?.('[data-signal]');
    if (dot && data.onSignal) {
      point(+dot.dataset.signal);
      data.onSignal(+dot.dataset.signal);
      return;
    }
    inspect(e);
    data.onInspect?.(+range.value, e);
  },options);
  svg.addEventListener('pointermove',e => {
    if(e.pointerType==='mouse'||e.buttons) {
      inspect(e);
      data.onInspect?.(+range.value, e);
    }
  },options);
  range.addEventListener('input',()=>point(+range.value),options);
  for (const button of $('tabs')?.querySelectorAll('button') || []) button.onclick = () => {
    mode = button.dataset.mode;
    for (const tab of $('tabs').querySelectorAll('button')) tab.setAttribute('aria-pressed',tab===button);
    svg.setAttribute('aria-label',button.textContent+'曲线');
    draw();
  };
  $('live').hidden = false;
  if ($('tabs')) $('tabs').hidden = false;
  draw();
  $('fallback').hidden = true;
  window.addEventListener('resize',draw,options);
  if ($('picker')) {
    const change = () => {
      for (const block of document.querySelectorAll('.calendar')) block.hidden = block.dataset.case !== $('picker').value;
    };
    $('picker').parentElement.hidden = false;
    $('picker').onchange = change;
    change();
  }
  const unmount = () => events.abort();
  unmount.redraw = draw;
  return unmount;
}
const source = document.getElementById('series');
if (source) mountChart(JSON.parse(source.textContent));
