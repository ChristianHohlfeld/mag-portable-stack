// MAG room UI: shared helpers, the store, and the live connection.
// Plain scripts, no build step; everything hangs off window.MAG.
'use strict';
(function () {
  const MAG = (window.MAG = {});
  let token = document.querySelector('meta[name="mag-token"]')?.content || '';
  MAG.version = document.querySelector('meta[name="mag-version"]')?.content || '';
  // What the page reloads for: its own files or the voice changed (not every release does).
  const ui = document.querySelector('meta[name="mag-assets"]')?.content || '';
  MAG.assets = ui || MAG.version;   // the cache key of the page's files

  // Private windows can deny Web Storage. Keep device preferences in this tab then.
  const ephemeral = new Map();
  MAG.prefs = {
    getItem(key) {
      if (ephemeral.has(key)) return ephemeral.get(key);
      try { return localStorage.getItem(key); } catch { return null; }
    },
    setItem(key, value) {
      try { localStorage.setItem(key, value); ephemeral.delete(key); }
      catch { ephemeral.set(key, String(value)); }
    },
  };

  // ---- DOM helpers --------------------------------------------------------
  MAG.$ = (sel, root) => (root || document).querySelector(sel);
  MAG.el = function (tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'html') node.innerHTML = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k in node && k !== 'list') node[k] = v;
      else node.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) node.append(kid);
    return node;
  };
  const svg = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  MAG.icons = {
    trash: svg('<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>'),
    gear: svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3h0a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5h0a1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9v0a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'),
    plus: svg('<path d="M12 5v14M5 12h14"/>'),
    send: svg('<path d="M12 19V5M5 12l7-7 7 7"/>'),
    mic: svg('<rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>'),
    stop: svg('<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor"/>'),
    x: svg('<path d="M6 6l12 12M18 6L6 18"/>'),
    down: svg('<path d="M12 5v14M5 12l7 7 7-7"/>'),
    chev: svg('<path d="M9 6l6 6-6 6"/>'),
    check: svg('<path d="M5 12.5l4.5 4.5L19 7.5"/>'),
    warn: svg('<path d="M12 8v5M12 17h.01"/><circle cx="12" cy="12" r="9"/>'),
    dots: svg('<circle cx="5" cy="12" r="1.4" fill="currentColor"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/><circle cx="19" cy="12" r="1.4" fill="currentColor"/>'),
    file: svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5"/>'),
    image: svg('<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="M21 16l-5-5-8 8"/>'),
    camera: svg('<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>'),
    cube: svg('<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5"/>'),
    full: svg('<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>'),
    copy: svg('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>'),
    speak: svg('<path d="M4 10v4h4l5 4V6L8 10zM16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/>'),
    reset: svg('<path d="M4.5 12a7.5 7.5 0 1 0 2.4-5.5M4.5 4.5v4.6h4.6"/>'),
    open: svg('<path d="M14 5h5v5M19 5l-8 8M11 7H6.5A1.5 1.5 0 0 0 5 8.5v9A1.5 1.5 0 0 0 6.5 19h9a1.5 1.5 0 0 0 1.5-1.5V13"/>'),
    folder: svg('<path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2.2h8.8A1.5 1.5 0 0 1 21 9.7v7.8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"/>'),
    spark: svg('<path d="M12 4l1.9 5.1L19 11l-5.1 1.9L12 18l-1.9-5.1L5 11l5.1-1.9zM19 3v4M17 5h4"/>'),
    play: svg('<path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/>'),
    share: svg('<path d="M12 15V3M8 7l4-4 4 4"/><path d="M6 11H5a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1h-1"/>'),
    keyboard: svg('<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M6 9h.1M10 9h.1M14 9h.1M18 9h.1M6 12h.1M10 12h.1M14 12h.1M18 12h.1M8 15h8"/>'),
    terminal: svg('<rect x="2.5" y="4" width="19" height="16" rx="3"/><path d="m7 9 3 3-3 3m6 0h4"/>'),
    globe: svg('<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>'),
  };
  MAG.icon = (name) => MAG.el('span', { class: 'ico', html: MAG.icons[name] }).firstChild;

  // ---- formatting ---------------------------------------------------------
  // What is spoken in a video stands in straight marks, whatever the keyboard typed: with a low one H3 misses speech.
  MAG.straight = (text) => String(text || '').replace(/[„“”‟«»]/g, '"');
  MAG.clock = (ms) => new Date(ms).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  MAG.day = (ms) => new Date(ms).toLocaleDateString('de-DE', { weekday: 'short', day: '2-digit', month: '2-digit' });
  MAG.dur = function (ms) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + ' s';
    const m = Math.floor(s / 60);
    if (m < 60) return m + ':' + String(s % 60).padStart(2, '0') + ' min';
    return Math.floor(m / 60) + ' h ' + (m % 60) + ' min';
  };
  MAG.stopwatch = function (ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  };
  MAG.bytes = function (n) {
    if (n >= 1e9) return (n / 1e9).toFixed(1).replace('.', ',') + ' GB';
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace('.', ',') + ' MB';
    if (n >= 1e3) return Math.round(n / 1e3) + ' KB';
    return n + ' B';
  };

  // ---- API ----------------------------------------------------------------
  MAG.api = async function (method, path, body, opts) {
    const init = { method, headers: { 'X-MAG-Token': token }, credentials: 'same-origin' };
    if (body instanceof Blob || body instanceof ArrayBuffer) init.body = body;
    else if (body !== undefined && body !== null) {
      init.body = JSON.stringify(body);
      init.headers['Content-Type'] = 'application/json';
    }
    if (opts?.signal) init.signal = opts.signal;
    let res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      throw Object.assign(new Error('Keine Verbindung zum Raum'), { network: true });
    }
    const type = res.headers.get('content-type') || '';
    let data;
    try {
      data = type.includes('json') ? await res.json() : await res.text();
    } catch {
      throw Object.assign(new Error('Unvollständige Antwort vom Raum'), { status: res.status, network: true });
    }
    if (!res.ok) throw Object.assign(new Error((data && data.error) || 'Fehler ' + res.status), { status: res.status, data });
    return data;
  };

  // One pending delivery per editor. A lost response must not turn
  // a manual retry into a second order. Editing creates a new intent.
  MAG.messageSender = () => {
    let pending;
    return async (order) => {
      const body = { bot: MAG.selectedBot, ...order };   // whose chat it is written in
      const signature = JSON.stringify(body);
      if (pending?.signature !== signature)
        pending = { signature, id: crypto.randomUUID?.() || String(Math.random()) };
      const current = pending;
      const out = await MAG.api('POST', '/api/message', { ...body, client_id: current.id });
      if (!out?.message?.id || out.message.client_id !== current.id)
        throw new Error('Zustellung unklar. Dieselbe Nachricht kann erneut gesendet werden.');
      if (pending === current) pending = null;
      return out;
    };
  };

  // A plain fetch with the page token, for responses that are read as a stream.
  MAG.fetch = (path, init) => fetch(path, { credentials: 'same-origin', ...init, headers: { ...(init?.headers || {}), 'X-MAG-Token': token } });

  // ---- small UI pieces ----------------------------------------------------
  const toasts = MAG.el('div', { id: 'toasts' });
  document.addEventListener('DOMContentLoaded', () => document.body.append(toasts));
  MAG.toast = function (text, bad) {
    const node = MAG.el('div', { class: 'toast' + (bad ? ' err' : ''), text });
    toasts.append(node);
    setTimeout(() => node.remove(), bad ? 6000 : 3200);
  };
  MAG.confirm = function (title, text, okLabel, danger) {
    return new Promise((resolve) => {
      const close = (value) => { root.remove(); resolve(value); };
      const ok = MAG.el('button', { class: 'btn ' + (danger ? 'danger' : 'primary'), text: okLabel || 'OK', onclick: () => close(true) });
      const root = MAG.el('div', { class: 'dialog', onclick: (e) => e.target === root && close(false) },
        MAG.el('div', { class: 'box', role: 'alertdialog' },
          MAG.el('h2', { text: title }), MAG.el('p', { text }),
          MAG.el('div', { class: 'btns' }, MAG.el('button', { class: 'btn', text: 'Abbrechen', onclick: () => close(false) }), ok)));
      document.body.append(root);
      ok.focus();
    });
  };
  // A menu anchored to a button; closes on outside tap or Escape.
  // Sharing, the same for every file of the chat (picture, video, 3D model,
  // document) and for words: on a phone the device's own sharing with the
  // files themselves, else a download (the files) or the clipboard (words).
  // A phone shares only right after a tap, so the files are fetched before
  // (MAG.shareReady when the menu opens) and handed over at the tap at once.
  const fetched = new Map(); // file id -> Promise of a File
  const asFile = (f) => {
    if (!fetched.has(f.file)) {
      if (fetched.size > 8) fetched.clear();
      fetched.set(f.file, fetch('/api/file/' + encodeURIComponent(f.file)).then(async (r) => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const blob = await r.blob();
        return new File([blob], f.name, { type: blob.type || 'application/octet-stream' });
      }).catch((x) => { fetched.delete(f.file); throw x; }));
    }
    return fetched.get(f.file);
  };
  const canShareFiles = () => !!(navigator.canShare && navigator.share);
  MAG.shareReady = (files) => { if (canShareFiles()) for (const f of files || []) asFile(f).catch(() => {}); };
  MAG.share = async function (files, text) {
    files = files || [];
    if (!files.length) {
      if (!text) return;
      if (navigator.share) {
        try { await navigator.share({ text }); } catch (x) { if (x.name !== 'AbortError') MAG.toast('Teilen nicht möglich', true); }
        return;
      }
      try { await navigator.clipboard.writeText(text); MAG.toast('Text kopiert'); } catch { MAG.toast('Teilen nicht möglich', true); }
      return;
    }
    if (canShareFiles()) {
      try {
        const all = await Promise.all(files.map(asFile));
        const ok = all.filter((f) => navigator.canShare({ files: [f] }));
        if (ok.length) {
          await navigator.share(ok.length === 1 ? { files: ok, title: ok[0].name } : { files: ok });
          return;
        }
      } catch (x) {
        if (x.name === 'AbortError') return;
        // The files took longer than the tap allows: they are here now.
        if (x.name === 'NotAllowedError') { MAG.toast('Die Datei ist geladen: bitte noch einmal auf Teilen tippen'); return; }
      }
    }
    for (const f of files) {
      const a = MAG.el('a', { href: '/api/file/' + encodeURIComponent(f.file) + '?download=1', download: f.name });
      document.body.append(a);
      a.click();
      a.remove();
    }
    MAG.toast(files.length > 1 ? files.length + ' Dateien werden heruntergeladen' : 'Wird heruntergeladen');
  };

  MAG.menu = function (anchor, items) {
    document.querySelector('.menu')?.remove();
    const menu = MAG.el('div', { class: 'menu', role: 'menu' });
    const close = () => { menu.remove(); document.removeEventListener('pointerdown', outside, true); document.removeEventListener('keydown', key, true); };
    const outside = (e) => { if (!menu.contains(e.target)) close(); };
    const key = (e) => { if (e.key === 'Escape') close(); };
    for (const item of items) {
      if (!item) continue;
      const node = item.node || MAG.el('button', { class: item.danger ? 'danger' : '', onclick: () => { close(); item.run(); } },
        item.icon ? MAG.icon(item.icon) : null, item.label);
      menu.append(node);
    }
    document.body.append(menu);
    const r = anchor.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left));
    const above = r.top - h - 6;
    menu.style.left = left + 'px';
    menu.style.top = (above > 8 ? above : Math.min(window.innerHeight - h - 8, r.bottom + 6)) + 'px';
    setTimeout(() => { document.addEventListener('pointerdown', outside, true); document.addEventListener('keydown', key, true); }, 0);
    return close;
  };
  // A bottom sheet (phone) or side panel (desktop).
  MAG.sheet = function (title, build) {
    document.querySelector('.sheet')?.closeSheet?.();
    document.querySelector('.scrim')?.remove();
    const content = MAG.el('div', { class: 'content' });
    const close = () => { scrim.remove(); sheet.remove(); document.removeEventListener('keydown', key); sheet.dispatchEvent(new Event('closed')); };
    const key = (e) => { if (e.key === 'Escape') close(); };
    const scrim = MAG.el('div', { class: 'scrim', onclick: close });
    const sheet = MAG.el('section', { class: 'sheet', role: 'dialog', 'aria-label': title },
      MAG.el('header', {}, MAG.el('h2', { text: title }), MAG.el('button', { class: 'icon-btn', 'aria-label': 'Schließen', html: MAG.icons.x, onclick: close })),
      content);
    document.body.append(scrim, sheet);
    document.addEventListener('keydown', key);
    sheet.closeSheet = close;
    sheet.rebuild = () => { const top = content.scrollTop; content.replaceChildren(); build(content, sheet, close); content.scrollTop = top; };
    sheet.rebuild();
    return sheet;
  };

  // ---- store --------------------------------------------------------------
  const S = (MAG.state = { messages: new Map(), bots: [], settings: {}, you: {}, features: {}, seq: 0, more: false, online: false, ready: false });
  const listeners = {};
  MAG.on = (type, fn) => (listeners[type] ||= []).push(fn);
  const emit = (type, ...args) => (listeners[type] || []).forEach((fn) => fn(...args));
  // One audio focus and transport state for speech, video cards and the file gallery.
  MAG.audio = (() => {
    let focus = null, phase = 'idle';
    const media = () => [...document.querySelectorAll('audio,video')];
    const session = navigator.mediaSession;
    const publish = () => {
      if (session) {
        try { session.playbackState = phase === 'playing' ? 'playing' :
          phase === 'paused' ? 'paused' : 'none'; } catch (_) {}
      }
    };
    const release = owner => {
      if (focus && focus.owner !== owner) return;
      focus = null;phase='idle';publish();
    };
    const claim = (owner, stop, kind='media', state='playing') => {
      if (focus?.owner === owner) { phase=state;publish();return; }
      const previous = focus;
      // Publish the new focus BEFORE invoking the old stop callback; an old
      // reader may asynchronously finish and must not clear the new owner.
      focus = {owner,stop,kind};phase=state;
      try { previous?.stop?.(); } catch (_) {}
      for (const node of media()) {
        if (node === owner) continue;
        try { node.pause(); } catch (_) {}
      }
      publish();
    };
    const stop = () => {
      const active=focus;
      focus=null;phase='stopped';publish();
      try { active?.stop?.(); } catch (_) {}
      // Kill audio even if a component lost its focus registration.
      for (const node of media()) { try { node.pause(); } catch (_) {} }
      phase='idle';publish();
    };
    const pause = () => {
      if (!focus) return;
      phase='paused';
      if (focus.kind==='speech') MAG.speaking?.pause?.();
      else try { focus.owner.pause(); } catch (_) {}
      publish();
    };
    document.addEventListener('play',e=>{
      const node=e.target;
      if (!node || !['AUDIO','VIDEO'].includes(node.tagName) || node.dataset?.magTts === '1') return;
      claim(node,()=>{try{node.pause()}catch(_){}});
    },true);
    document.addEventListener('pause',e=>{
      if (!focus || focus.owner==='tts') return;
      if (e.target===focus.owner) {phase='paused';publish();}
    },true);
    document.addEventListener('ended',e=>{
      if (focus && e.target===focus.owner) release(focus.owner);
    },true);
    const resumeFocus = () => {
      if (!focus) return;
      phase='playing';
      if(focus.kind==='speech') MAG.speaking?.resume?.();
      else try { Promise.resolve(focus.owner.play?.()).catch(()=>{}); } catch (_) {}
      publish();
    };
    if (session?.setActionHandler) {
      try {
        session.setActionHandler('stop',stop);
        session.setActionHandler('pause',pause);
        session.setActionHandler('play',resumeFocus);
      } catch (_) {}
    }
    return {claim,release,stop,pause};
  })();

  MAG.bot = (id) => S.bots.find((b) => b.id === id);
  MAG.name = (from) => (from === 'chris' ? S.you.name || 'Chris' : from === 'idol' ? '3D' : MAG.bot(from)?.name || from);

  function apply(ev) {
    if (ev.seq && ev.seq <= S.seq) return; // already part of the snapshot
    if (ev.seq) S.seq = ev.seq;
    const m = ev.id ? S.messages.get(ev.id) : null;
    switch (ev.t) {
      case 'message':
        if (ev.m.bot && ev.m.bot !== S.bot) break;   // another bot's chat
        S.messages.set(ev.m.id, ev.m);
        emit('message', ev.m);
        break;
      case 'delta':
        if (!m) break;
        m.parts ||= [];
        while (m.parts.length <= ev.part) m.parts.push({ k: 'text', text: '' });
        m.parts[ev.part].text += ev.text;
        emit('delta', m, ev.part);
        break;
      case 'step':
        if (!m) break;
        m.parts ||= [];
        m.parts[ev.part] = ev.step;
        emit('step', m, ev.part);
        break;
      case 'step_output': {
        const step = m?.parts?.[ev.part];
        if (!step) break;
        step.output = (step.output || '') + ev.text;
        if (step.output.length > 120000) step.output = step.output.slice(-90000);
        emit('step_output', m, ev.part, ev.text);
        break;
      }
      case 'gone':
        S.messages.delete(ev.id);
        emit('gone', ev.id);
        break;
      case 'cleared':
        if (ev.bot && ev.bot !== S.bot) break;
        chatCursor = '';
        S.messages.clear();
        S.more = false;
        emit('reset');
        break;
      case 'bots':
        S.bots = ev.bots;
        if (S.bot && S.bots.length && !MAG.bot(S.bot)) MAG.select(S.bots[0].id);   // the open one was removed
        else emit('bots');
        break;
      case 'settings':
        S.settings = ev.settings;
        emit('settings');
        break;
      case 'notice':
        emit('notice', ev);
        break;
    }
  }

  // The stream is opened first and buffered; then the snapshot is fetched and
  // only newer events are applied. A reconnect repeats this, so the view
  // always equals the server's state and nothing is lost or doubled.
  let source = null, buffer = null, retry = 0, chatCursor = '';
  // Each bot has its own chat; the page shows one. This device remembers which.
  // A link of a notification names a message: the chat it is in opens.
  MAG.selectedBot = MAG.prefs.getItem('mag-bot') || '';
  let target = new URLSearchParams(location.search).get('m') || '';
  MAG.select = function (id, message) {
    target = message || '';
    if (id) MAG.selectedBot = id;
    if (!target && MAG.bot(id)) emit('bots');
    if (!target && id === S.bot) return;
    if (!S.ready || source?.readyState !== EventSource.OPEN) return;   // the stream syncs when it opens
    clearTimeout(retrySync);
    buffer = [];
    sync(++generation);
  };
  let generation = 0, reconnect, retrySync;
  async function sync(epoch) {
    if (epoch !== generation) return;
    try {
      // As much as is loaded, so that a reader further up stays where they are.
      const limit = S.bot === MAG.selectedBot ? Math.min(500, Math.max(150, S.messages.size)) : 150;
      const snap = await MAG.api('GET', '/api/state?limit=' + limit + '&bot=' + encodeURIComponent(MAG.selectedBot) + (target ? '&m=' + encodeURIComponent(target) : ''));
      if (epoch !== generation) return;
      if (snap.token) token = snap.token;
      if (snap.version) MAG.version = snap.version;
      if (ui && snap.ui && snap.ui !== ui) {
        // A new release: the page loads it, but not in the middle of a reading aloud (that ends first).
        if (!MAG.speaking?.busy?.()) return location.reload();
        if (!sync.later) sync.later = setInterval(() => { if (!MAG.speaking?.busy?.()) { clearInterval(sync.later); location.reload(); } }, 1000);
      }
      S.messages = new Map(snap.messages.map((m) => [m.id, m]));
      chatCursor = snap.messages?.[0]?.id || '';
      target = '';
      if (snap.bot && snap.bot !== MAG.selectedBot) MAG.selectedBot = snap.bot;
      if (snap.bot) MAG.prefs.setItem('mag-bot', snap.bot);
      Object.assign(S, { bot: snap.bot, bots: snap.bots, settings: snap.settings, you: snap.you, features: snap.features, zone: snap.zone, seq: snap.seq, more: snap.more, ready: true });
      emit('reset');
      emit('bots');
      emit('settings');
      const pending = buffer || [];
      buffer = null;
      pending.forEach(apply);
      setOnline(true);
    } catch (err) {
      if (epoch !== generation) return;
      setOnline(false);
      retrySync = setTimeout(() => sync(epoch), 1500);
    }
  }
  function setOnline(on) {
    if (S.online === on && S.ready) return;
    S.online = on;
    emit('online', on);
  }
  MAG.connect = function () {
    clearTimeout(reconnect);
    clearTimeout(retrySync);
    ++generation;
    source?.close();
    buffer = [];
    const stream = source = new EventSource('/api/events');
    stream.onopen = () => {
      if (stream !== source) return;
      retry = 0;
      buffer = [];
      sync(++generation);
    };
    stream.onmessage = (e) => {
      if (stream !== source) return;
      let ev;
      try { ev = JSON.parse(e.data); } catch { return; }
      if (buffer) { if (buffer.push(ev) > 5000) MAG.connect(); }   // no snapshot for that long: begin again
      else apply(ev);
    };
    stream.onerror = () => {
      if (stream !== source) return;
      ++generation;
      clearTimeout(retrySync);
      setOnline(false);
      if (stream.readyState === EventSource.CLOSED)
        reconnect = setTimeout(MAG.connect, Math.min(8000, 800 * 2 ** retry++));
    };
  };
  // Phones freeze background tabs: resync when the page is shown again.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && S.ready && (!source || source.readyState !== EventSource.OPEN)) MAG.connect();
  });

  MAG.loadOlder = async function () {
    if (!chatCursor) return;
    const epoch = generation, cursor = chatCursor;
    const page = await MAG.api('GET', '/api/messages?limit=150&bot=' + encodeURIComponent(S.bot || '') + '&before=' + cursor);
    if (generation !== epoch || cursor !== chatCursor) return;
    if (page.messages?.length) chatCursor = page.messages[0].id;
    for (const m of page.messages || []) S.messages.set(m.id, m);
    S.more = page.more;
    emit('older', page.messages);
  };
})();
