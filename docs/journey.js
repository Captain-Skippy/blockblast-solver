// Keep the daily captures independent of the simulation and its WebAssembly solver.
(() => {
  const el = id => document.getElementById(id);
  const modal = el('capture'), still = modal.querySelector('img');
  const note = modal.querySelector('p');
  const trigger = el('openScreen'), start = el('playDays');
  const picker = el('riseSeek'), plot = picker.closest('.plot');
  const time = new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York',hour:'numeric',minute:'2-digit'});
  const date = new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York',month:'short',day:'numeric'});
  const bundled = window.phoneArchive;
  const path = (day, ext) => bundled?.images[day] || './media/days/' + day + '.' + ext;
  let timer, playing = false, index = 47, revision = 0;
  function pause() {
    clearTimeout(timer);
    playing = false;
    start.setAttribute('aria-pressed','false');
    start.querySelector('span').textContent = 'Play timeline';
  }
  function open(event,highlight = false) {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    pause();
    still.hidden = false;
    still.src = highlight ? el('bigClear').href : trigger.href;
    still.alt = highlight ? '1,199,043,070 points for one clear on December 17' : el('dayScreen').alt;
    note.textContent = highlight ? 'Dec 17 · 4:17 PM ET · +1,199,043,070 points'
      : el('dayStamp').textContent + (trigger.dataset.score ? ' · ' + trigger.dataset.score : '');
    modal.showModal();
    modal.scrollTop = 0;
  }
  trigger.onclick = e => open(e);
  el('bigClear').onclick = e => open(e,true);
  still.onclick = () => still.classList.toggle('expanded');
  modal.querySelector('button').onclick = () => modal.close();
  modal.onclick = event => { if (event.target===modal) modal.close(); };
  modal.onclose = () => {
    still.classList.remove('expanded');
  };
  window.addEventListener('hashchange', () => { pause(); modal.close(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) pause(); });
  // The graph and headline share one reading. The phone image has its own
  // timestamp and crown, even when it was taken between score readings.
  let reading, connected = false, redraw;
  window.addEventListener('score-reading', ({detail}) => {
    connected = !!detail;
    if (detail) reading = detail;
    redraw?.();
  });
  async function timeline() {
    const days = bundled?.days || await (await fetch('./data/days.json')).json();
    const archiveEnd = days.length - 1;
    let last = archiveEnd, photo, requestPending = false, nextCheck = 0;
    const selected = el('dayScreen'), marks = document.querySelectorAll('.axis button');
    const endpoint = el('matrix').dataset.screen;
    const cache = new Map();
    const y = d => 224 - 208 * (d.score ?? d.estimate) / days[last].score;
    const percent = i => 100 * i / last + '%';
    function paint() {
      const points = 'M' + days.map((d,i) => (600*i/last).toFixed(2)+','+y(d).toFixed(2)).join('L');
      el('riseLine').setAttribute('d',points);
      el('riseArea').setAttribute('d',points+'L600,224L0,224Z');
      picker.max = last;
      const end = marks[marks.length - 1];
      end.dataset.index = last;
      if (last > archiveEnd) end.textContent = connected ? 'Now' : 'Latest';
      for (const b of marks) b.style.setProperty('--at',percent(+b.dataset.index));
    }
    function load(day) {
      if (!cache.has(day)) {
        const img = new Image();
        img.src = path(day,'webp');
        cache.set(day,img);
      }
      return cache.get(day);
    }
    function labelPoint() {
      const d = days[index];
      const label = d.current ? (connected ? 'Now' : 'Latest') : date.format(d.t*1000);
      const value = d.score ? (d.score/1e12).toFixed(2)+'T' :
                    d.estimate < 1e12 ? '≈'+Math.round(d.estimate/1e9)+'B' : '≈'+(d.estimate/1e12).toFixed(2)+'T';
      picker.value = index;
      plot.style.setProperty('--at',percent(index));
      plot.style.setProperty('--score',y(d)/2.4+'%');
      el('riseRead').textContent = label+' · '+value;
      el('riseNote').textContent = !d.score ? 'Estimate. Crown shows the earlier record.' :
        index===last ? 'Drag through the daily screenshots' :
        d.day==='1224' ? 'The screenshot I posted on X' : 'Day '+(index+1)+' of '+(archiveEnd+1);
      picker.setAttribute('aria-valuetext',el('riseRead').textContent);
      for (const b of marks) b.setAttribute('aria-pressed',String(+b.dataset.index===index));
    }
    async function select(i) {
      const request = ++revision;
      index = i;
      labelPoint();
      const d = days[i].current ? (photo || days[archiveEnd]) : days[i];
      const label = date.format(d.t*1000);
      if (selected.dataset.day!==d.day) {
        const img = d.image || load(d.day);
        if (!d.image) {
          el('dayStamp').textContent = 'Loading '+label+'…';
          try { await img.decode(); }
          catch {
            if (request !== revision) return;
            img.src = path(d.day,'png');
            try {await img.decode();} catch {
              if (request === revision) {
                pause();
                el('dayStamp').textContent = label+' unavailable';
                selected.style.visibility = 'hidden';
                selected.dataset.day = '';
                cache.delete(d.day);
                trigger.href = path(d.day,'png');
              }
              return;
            }
          }
        }
        if (request !== revision) return;
        selected.src = img.src;
        selected.dataset.day = d.day;
        selected.style.visibility = '';
      }
      trigger.href = d.image?.src || path(d.day,'png');
      trigger.dataset.score = d.score ? d.score.toLocaleString('en-US')+' points' : 'The crown still shows my previous best';
      trigger.setAttribute('aria-label','Enlarge '+label+' phone screenshot');
      el('dayStamp').textContent = label+' · '+time.format(d.t*1000)+' ET';
      selected.alt = 'Phone screenshot, '+el('dayStamp').textContent+'. '+trigger.dataset.score;
      if (i<archiveEnd) load(days[i+1].day);
      if (playing) {
        if (i===last) pause();
        else timer = setTimeout(()=>select(i+1),i===0?950:390);
      }
    }
    async function updatePhoto() {
      if (!endpoint || bundled || requestPending || document.hidden || modal.open ||
          el('home').hidden || el('home').classList.contains('clip-only') ||
          index!==last || playing || Date.now()<nextCheck) return;
      requestPending = true;
      nextCheck = Date.now()+60000;
      const controller = new AbortController();
      const limit = setTimeout(()=>controller.abort(),12000);
      try {
        const local = new URL(endpoint, location.href).origin === location.origin;
        const res = await fetch(endpoint, {mode:local?'same-origin':'cors',credentials:'omit',
          referrerPolicy:'no-referrer',cache:'no-store',redirect:'error',
          headers:local?{'X-Phone-Screen':'refresh'}:{},signal:controller.signal});
        const t = Number(res.headers.get('X-Screen-Time'));
        const score = Number(res.headers.get('X-Screen-Score'));
        if (!res.ok || res.headers.get('Content-Type')!=='image/png' ||
            !Number.isSafeInteger(t) || t<=(photo || days[archiveEnd]).t || t>Date.now()/1000+5 ||
            !Number.isSafeInteger(score) || score<days[archiveEnd].score) return;
        const image = new Image();
        const url = URL.createObjectURL(await res.blob());
        image.src = url;
        try { await image.decode(); } catch { URL.revokeObjectURL(url); return; }
        if (image.naturalWidth!==1080 || image.naturalHeight!==2400 || modal.open) {
          URL.revokeObjectURL(url); return;
        }
        const previous = photo;
        photo = {image,day:'screen-'+t,score,t};
        if (index===last && !playing) select(last);
        if (previous) URL.revokeObjectURL(previous.image.src);
      } catch { /* Leave the previous dated screenshot in place. */ }
      finally { clearTimeout(limit); requestPending=false; }
    }
    for (const b of marks) b.onclick = () => { pause(); select(+b.dataset.index); };
    picker.oninput = () => {pause();select(Number(picker.value));};
    start.disabled = false;
    start.onclick = () => {
      if (playing) return pause();
      playing = true;
      start.setAttribute('aria-pressed','true');
      start.querySelector('span').textContent = 'Pause';
      select(index===last?0:index);
    };
    redraw = () => {
      if (!reading || reading.score < days[archiveEnd].score) return;
      const follow = index===last && !playing;
      last = archiveEnd+1;
      days[last] = {...reading,current:true};
      paint();
      if (follow) {
        select(last);
        if (connected) updatePhoto();
      } else labelPoint();
    };
    paint();
    select(last);
    redraw();
  }
  timeline().catch(()=>{ el('riseNote').textContent='Daily images unavailable'; picker.disabled=true; });
  // One logged deal, starting at move 8,254 of the four-hour sequence.
  const panel = el('puzzle');
  const blocks = [[0,1,2,3],[0,1,2,8,9,10,16,17,18],[2,8,9,10]];
  const labels = ['Four-block bar','Three by three square','Bent piece'];
  const sequence = [[2,17],[0,56],[1,33]];
  const explanations = ['The bent piece clears column 4.','The bar clears column 2.','Now the square fits. It clears column 3.'];
  const bits = Array.from({length:64},(_,j)=>1n<<BigInt(j));
  const lines = Array.from({length:8},(_,i)=>[255n<<BigInt(8*i),0x0101010101010101n<<BigInt(i)]).flat();
  panel.innerHTML = '<div class="map" role="img"></div><div><p>The 3×3 square has nowhere to go. Which piece makes room for all three?</p><div class="shapes"></div><p role="status"></p><button class="advance">Show the first move</button></div>';
  const text = panel.querySelector('[role=status]'), step = panel.querySelector('.advance');
  const jump = document.createElement('a');
  step.after(jump);
  jump.className = 'in-log';
  jump.textContent = 'See move 8,254 ↗';
  jump.href = bundled ? '#verify' : './check.html#move-8254';
  if (bundled) jump.addEventListener('click', () => {
    const check = el('verify').contentDocument;
    check.dispatchEvent(new Event('show-puzzle'));
    check.documentElement.scrollTop = 0;
  });
  const map = panel.querySelector('.map');
  const cells = bits.map(()=>map.appendChild(document.createElement('i')));
  const options = blocks.map((shape,index)=>{
    const button=panel.querySelector('.shapes').appendChild(document.createElement('button'));
    button.setAttribute('aria-label',labels[index]);
    const piece=button.appendChild(document.createElement('span'));
    const width=1+Math.max(...shape.map(n=>n%8));
    piece.style.gridTemplateColumns='repeat('+width+',1fr)';
    for (let i=0;i<=Math.max(...shape);i++) if (i%8<width) {
      const tile=piece.appendChild(document.createElement('i'));
      if (shape.includes(i)) tile.className='set';
    }
    button.onclick=()=>{
      reset();
      options.forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
      if (index===2) advance();
      else text.textContent = index===0 ? 'The bar fits eight ways. All eight leave a piece stranded.' : 'The square needs two columns cleared first.';
    };
    return button;
  });
  let n,board,mask;
  function paint(hot=0n) {
    cells.forEach((c,i)=>c.className = hot&bits[i]?'hot':board&bits[i]?'set':'');
    map.setAttribute('aria-label','Board at move 8,254. '+text.textContent);
  }
  function reset() {
    board=6348680379020853055n;
    n=0; mask=0n;
    options.forEach(b=>b.setAttribute('aria-pressed','false'));
    text.textContent='Move 8,254 of the four-hour replay.';
    step.textContent='Show the first move';
    paint();
  }
  function advance() {
    if (n===4) return reset();
    board &= ~mask;
    if (n===3) {
      text.textContent='All three fit. Only this sequence works.';
      step.textContent='Start over'; n++; paint();return;
    }
    const [piece,offset] = sequence[n];
    const fill=blocks[piece].reduce((v,i)=>v|bits[i+offset],0n);
    board|=fill;
    mask=lines.reduce((v,line)=>(board&line)===line?v|line:v,0n);
    text.textContent=explanations[n++];
    step.textContent=n===3?'Clear the column':'Next move';
    options.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===piece)));
    paint(fill);
  }
  reset();step.onclick=advance;
})();
