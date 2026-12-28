// Public relay or optional private feed. The offline build never contacts a server.
export function mirrorPhone(canvas, makeReplay) {
  const ctx = canvas.getContext('2d', { alpha: false });
  const el = (id) => document.getElementById(id);
  const line = el('mirrorState'),
    stamp = el('mirrorStamp'),
    button = el('mirrorPause');
  const endpoint = canvas.dataset.feed;
  const events = canvas.dataset.events;
  const fallbackScreen = el('offlineScreen');
  const delay = 7000;
  let serial = 0,
    pending,
    timer,
    raf,
    previous,
    anchor,
    drawn;
  let active = false,
    paused = false;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const number = new Intl.NumberFormat('en-US');
  const clock = new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York',hour:'numeric',minute:'2-digit'});
  const runStart = Date.parse('2026-11-10T01:32:00-05:00');
  const headline = el('runScore'), days = el('runDays');
  let lastReading;

  function freshness(d) {
    const recent = (stamp, limit) => Number.isSafeInteger(stamp) &&
      stamp <= d.sampledMs + 1000 && d.sampledMs - stamp < limit;
    return {
      fresh: recent(d.lastMs, 12000) && Array.isArray(d.trays) && d.trays.length > 0 &&
        d.trays.length <= 80 && Number.isSafeInteger(d.startMs),
      goodScore: Number.isSafeInteger(d.score) && d.score > 0 && recent(d.scoreMs, 18000),
    };
  }

  // Keep the entry point in place even during a short gap in phone readings.
  function updateLead(data, fallback = 'Waiting for moves') {
    const {fresh, goodScore} = data ? freshness(data) : {};
    window.dispatchEvent(new CustomEvent('score-reading', {
      detail: fresh && goodScore ? {score:data.score, t:data.scoreMs / 1000} : null,
    }));
    el('liveAction').classList.toggle('ready', !!fresh);
    el('watchLive').querySelector('span').textContent = fresh ? 'Watch live' : 'Live view';
    if (fresh && goodScore) {
      headline.textContent = (data.score / 1e12).toFixed(2) + ' trillion';
      days.textContent = Math.floor((data.scoreMs - runStart) / 86400000);
      lastReading = clock.format(data.scoreMs) + ' ET';
      el('liveStamp').textContent = 'Score at ' + lastReading;
    } else {
      const status = fresh ? 'Waiting for score' : fallback;
      el('liveStamp').textContent = lastReading ? status + ' · Last score at ' + lastReading : status;
    }
  }

  let previewRequest;
  async function preview() {
    previewRequest?.abort();
    previewRequest = null;
    if (events || active || document.hidden || !endpoint) return;
    const request = previewRequest = new AbortController();
    const timeout = setTimeout(() => request.abort(), 4000);
    try {
      const data = await readFeed(request.signal);
      if (previewRequest === request && !active) updateLead(data);
    } catch {
      if (previewRequest === request && !active) updateLead(null, 'Feed unavailable');
    } finally { clearTimeout(timeout); }
  }
  if (endpoint && location.protocol === 'https:') {
    el('liveAction').hidden = false;
    if (!events) {
      preview();
      setInterval(preview, 15000);
      document.addEventListener('visibilitychange', preview);
    }
  }
  async function readFeed(signal) {
    const res = await window.fetch(endpoint, {cache:'no-store', signal, mode:events?'cors':'same-origin', credentials:'omit', referrerPolicy:'no-referrer', redirect:'error'});
    if (!res.ok) throw Error('Unavailable');
    const data = await res.json();
    if (!Number.isSafeInteger(data.sampledMs) || Math.abs(Date.now() - data.sampledMs) > 90000)
      throw Error('Stale feed');
    return data;
  }
  function status(text, ok = false) {
    line.textContent = text;
    line.classList.toggle('fresh', ok);
  }
  function stop() {
    serial++;
    clearTimeout(timer);
    cancelAnimationFrame(raf);
    pending?.abort();
    pending = null;
    anchor = null;
  }
  function draw(now) {
    if (!previous || anchor == null) return;
    const { frames, paint, start } = previous;
    const t = now + anchor - start;
    const i = frames.findLastIndex((f) => f.down <= t);
    if (i < 0) return;
    const f = frames[i],
      next = frames[i + 1];
    const still = motion.matches;
    const ms = still ? f.up + 180 : t;
    const anim = !still && t < f.up + 175;
    const key = start + f.down + (next && i % 3 === 2 && t >= next.down - 180 ? ':deal' : ':end');
    if (anim || drawn !== key) {
      paint(ctx, i, ms);
      fallbackScreen.hidden = true;
      canvas.style.visibility = 'visible';
      drawn = anim ? null : key;
    }
    if (t >= frames.at(-1).up + 1500) status('Waiting for moves');
  }
  function tick(now) {
    draw(now);
    raf = requestAnimationFrame(tick);
  }
  function receive(data, now, latency) {
    const { sampledMs, score, scoreMs, traysPerMinute, lastMs, startMs, trays } = data;
    if (!Number.isSafeInteger(sampledMs) || !Array.isArray(trays) || trays.length > 80)
      throw Error('Invalid feed');
    const {fresh, goodScore} = freshness(data);
    const goodPace = Number.isInteger(traysPerMinute) && traysPerMinute >= 0;
    el('phoneScore').textContent = goodScore ? (score / 1e12).toFixed(3) : '—';
    el('exactScore').textContent = goodScore
      ? number.format(score) + ' points'
      : 'Waiting for a screen reading';
    el('phonePace').textContent = fresh && goodPace ? traysPerMinute + ' trays / min' : 'Pace unavailable';
    stamp.textContent = goodScore
      ? 'Screen read ' +
        new Date(scoreMs).toLocaleTimeString('en-US', {
          timeZone: 'America/New_York',
          hour: 'numeric',
          minute: '2-digit',
          second: '2-digit',
        }) +
        ' ET'
      : 'No recent score';
    if (!fresh) {
      status('Feed paused');
      anchor = null;
      return;
    }
    // Use server time so a viewer's device clock can't advance the board.
    const offset = (data.serverMs ?? sampledMs) - now + latency / 2 - delay;
    if (anchor == null || Math.abs(anchor - offset) > 500) anchor = offset;
    else anchor += Math.max(-10, Math.min(10, offset - anchor));
    if (startMs > now + anchor) {
      status('Buffering moves');
      return;
    }
    if (!previous || previous.last !== lastMs || previous.start !== startMs) {
      const overlap = previous?.frames.find((f) => f.down + previous.start === startMs);
      const replay = makeReplay(trays, overlap?.before);
      previous = { ...replay, start: startMs, last: lastMs };
    }
    status('Live · 7-second delay', true);
    draw(now);
  }
  function unavailable() {
    updateLead(null, 'Feed unavailable');
    if (!active || paused) return;
    anchor = drawn = null;
    status('Disconnected · retrying');
    el('phonePace').textContent = 'Pace unavailable';
    fallbackScreen.hidden = false;
  }

  // One connection per visible page shares each published sample between
  // the score, timeline and board. A stalled stream must lose its live label.
  let source, watchdog, reconnect, latest, snapshot;
  function closeStream() {
    clearTimeout(watchdog);
    clearTimeout(reconnect);
    snapshot?.abort();
    snapshot = null;
    source?.close();
    source = null;
    latest = null;
  }
  function openStream() {
    closeStream();
    if (document.hidden || (active && paused)) return;
    if (!navigator.onLine) return unavailable();
    if (!window.EventSource) return fallback();
    const stream = source = new EventSource(events);
    function fallback() {
      closeStream();
      unavailable();
      // Some in-app browsers buffer streaming responses. Try a single
      // snapshot before reopening the stream.
      const controller = snapshot = new AbortController();
      const timeout = setTimeout(()=>controller.abort(),4000);
      readFeed(controller.signal).then(d=>{
        if (snapshot === controller && !document.hidden) deliver(d);
      }).catch(()=>{}).finally(()=>clearTimeout(timeout));
      reconnect = setTimeout(openStream, 9000);
    }
    function arm() {
      clearTimeout(watchdog);
      watchdog = setTimeout(fallback, 12000);
    }
    arm();
    stream.onmessage = event => {
      if (source !== stream) return;
      try {
        const data = JSON.parse(event.data);
        if (data) { deliver(data); arm(); }
        else unavailable();
      } catch { fallback(); }
    };
    stream.onerror = () => { if (stream === source) fallback(); };
  }
  function deliver(data) {
    if (!Number.isSafeInteger(data.sampledMs) || Math.abs(Date.now()-data.sampledMs)>90000 ||
        !Number.isSafeInteger(data.serverMs) || Math.abs(data.serverMs-data.sampledMs)>14000)
      throw Error('Stale relay reading');
    latest = {data, received:performance.now()};
    updateLead(data);
    if (active && !paused) receive(data, performance.now(), 0);
  }
  if (events) {
    openStream();
    window.addEventListener('offline', () => { closeStream(); unavailable(); });
    window.addEventListener('online', openStream);
    window.addEventListener('pagehide', closeStream);
    window.addEventListener('pageshow', () => { if (!source) openStream(); });
  }

  async function poll(id) {
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(() => controller.abort(), 3900);
    const sent = performance.now();
    try {
      const data = await readFeed(controller.signal);
      if (id === serial) receive(data, performance.now(), performance.now() - sent);
    } catch {
      if (id === serial) {
        anchor = null;
        status('Disconnected · retrying');
        el('phonePace').textContent = 'Pace unavailable';
      }
    } finally {
      clearTimeout(timeout);
      if (id === serial) timer = setTimeout(() => poll(id), 1100);
    }
  }
  function sync() {
    stop();
    button.textContent = paused ? 'Resume' : 'Pause';
    if (events) {
      if (document.hidden || (active && paused)) closeStream();
      else if (!source) openStream();
    }
    if (!active || document.hidden || paused) {
      if (active) status('Viewing paused');
      return;
    }
    status('Connecting…');
    if (!events) poll(serial);
    else if (latest) receive(latest.data, latest.received, 0);
    raf = requestAnimationFrame(tick);
  }
  button.onclick = () => {
    paused = !paused;
    sync();
  };
  document.addEventListener('visibilitychange', () => {
    if (active || events) sync();
  });
  return (enabled) => {
    if (active === enabled) return;
    active = enabled;
    fallbackScreen.hidden = !active;
    if (enabled) {
      previewRequest?.abort();
      canvas.style.visibility = 'hidden';
      previous = drawn = null;
      paused = false;
    } else {
      canvas.style.visibility = '';
      preview();
    }
    sync();
  };
}
