function mountChart(data) {
  const $ = id => document.getElementById(id);
  const svg = $('graph'), range = $('timeline'), last = data.dates.length - 1;
  const colors = ['#007c70','#ce6419','#7054b1','#1c72aa','#aa4671','#83601d'];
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
    return {...line, box, value, color};
  });
  let mode = 'nav', left = 52, right, bottom, x, y;
  range.max = last;
  range.value = last;
  const format = v => mode === 'nav' ? v.toFixed(3) : (100*v).toFixed(2) + '%';
  function point(i) {
    range.value = i;
    $('stamp').textContent = data.dates[i];
    range.setAttribute('aria-valuetext', data.dates[i]);
    let marks = '<path d="M'+x(i)+' 12V'+bottom+'" stroke="#819b9d" stroke-dasharray="3 3"/>';
    for (const line of lines) {
      const v = line[mode][i];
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
    let low = mode === 'nav' ? 1 : 0, high = low;
    const shown = lines.filter(l => l.box.checked);
    for (const line of shown) for (const v of line[mode]) {
      low = Math.min(low, v); high = Math.max(high, v);
    }
    const span = Math.max(high - low, 0.01);
    low -= span * 0.05;
    high += span * 0.05;
    if (mode === 'dd') { high = 0; low = Math.min(-0.01, low); }
    x = i => last ? left + (right-left)*i/last : (left+right)/2;
    y = v => 12 + (bottom-12)*(high-v)/(high-low);
    let html = '<g font-size="11" fill="#516770">';
    for (let i=0; i<=4; i++) {
      const v = high-(high-low)*i/4;
      const label = mode === 'nav' ? v.toFixed(span < .04 ? 3 : 2) : (v*100).toFixed(span < .1 ? 2 : 1)+'%';
      html += '<path d="M'+left+' '+y(v)+'H'+right+'" stroke="#e1eaea"/><text x="'+(left-7)+'" y="'+(y(v)+4)+'" text-anchor="end">'+label+'</text>';
    }
    const steps = Math.min(last, width < 460 ? 2 : 4);
    for(let k=0; k<=steps; k++) {
      const i = steps ? Math.round(last*k/steps) : 0;
      const anchor = !steps ? 'middle' : !k ? 'start' : k===steps ? 'end' : 'middle';
      const date = data.dates[i];
      const caption = last > 240 ? date.slice(0,7) : date.slice(5);
      html += '<text x="'+x(i)+'" y="'+(height-5)+'" text-anchor="'+anchor+'">'+caption+'</text>';
    }
    html += '</g>';
    if(mode==='nav') html += '<path d="M'+left+' '+y(1)+'H'+right+'" stroke="#b5c7c6" stroke-dasharray="3 4"/>';
    for(const line of shown) {
      const pts = line[mode].map((v,i) => x(i).toFixed(2)+','+y(v).toFixed(2)).join(' ');
      html += '<polyline points="'+pts+'" fill="none" stroke="'+line.color+'" stroke-width="2" stroke-linejoin="round"'+(line.benchmark?' stroke-dasharray="5 3"':'')+'/>';
    }
    svg.innerHTML = html+'<g id="marks"></g>';
    point(+range.value);
  }
  function inspect(e) {
    const pos = e.clientX - svg.getBoundingClientRect().left;
    point(Math.min(last,Math.max(0,Math.round(last*(pos-left)/(right-left)))));
  }
  svg.addEventListener('pointerdown',inspect);
  svg.addEventListener('pointermove',e => { if(e.pointerType==='mouse'||e.buttons) inspect(e); });
  range.addEventListener('input',()=>point(+range.value));
  for (const button of $('tabs').querySelectorAll('button')) button.onclick = () => {
    mode = button.dataset.mode;
    for (const tab of $('tabs').querySelectorAll('button')) tab.setAttribute('aria-pressed',tab===button);
    svg.setAttribute('aria-label',button.textContent+'曲线');
    draw();
  };
  $('live').hidden = false;
  $('tabs').hidden = false;
  draw();
  $('fallback').hidden = true;
  window.addEventListener('resize',draw);
  if ($('picker')) {
    const change = () => {
      for (const block of document.querySelectorAll('.calendar')) block.hidden = block.dataset.case !== $('picker').value;
    };
    $('picker').parentElement.hidden = false;
    $('picker').onchange = change;
    change();
  }
  return () => window.removeEventListener('resize',draw);
}
const source = document.getElementById('series');
if (source) mountChart(JSON.parse(source.textContent));
