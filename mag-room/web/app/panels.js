// The header, the bot's computer, the trash button and the settings.
'use strict';
(function () {
  const { MAG } = window, { el, $, state: S } = MAG;
  const bot = () => S.bots[0];
  const call = (method, path, body) => MAG.api(method, path, body).catch((err) => { MAG.toast(err.message, true); throw err; });
  const quiet = () => {}; // call() has already said what went wrong

  // ---- building blocks ----------------------------------------------------
  const row = (title, hint, control) => el('div', { class: 'set' }, el('div', { class: 'txt' }, title, hint ? el('small', { text: hint }) : null), control);
  const note = (text) => el('div', { class: 'set' }, el('div', { class: 'txt' }, el('small', { text })));
  const group = (title, ...rows) => [el('h3', { text: title }), el('div', { class: 'card' }, ...rows)];
  // A row that opens: what is needed now and then stays out of the way.
  const fold = (title, count, body) => el('details', { class: 'fold' }, el('summary', {}, el('span', { text: title }), count), body);
  // A control keeps the last confirmed value when a save fails.
  function change(initial, property, save) {
    let saved = initial;
    return async (e) => {
      const node = e.target, next = node[property];
      node.disabled = true;
      try { await save(next); saved = next; } catch { node[property] = saved; } finally { node.disabled = false; }
    };
  }
  const toggle = (label, on, save) => el('label', { class: 'switch' }, el('input', { type: 'checkbox', 'aria-label': label, checked: !!on, onchange: change(!!on, 'checked', save) }), el('i'));
  const select = (label, value, options, save) => {
    const node = el('select', { 'aria-label': label, onchange: change(String(value), 'value', save) }, options.map(([v, text]) => el('option', { value: v, text })));
    node.value = String(value);
    return node;
  };
  const button = (text, run, danger) => el('button', { class: 'pill' + (danger ? ' danger' : ''), type: 'button', text, onclick: async (e) => {
    const node = e.currentTarget;
    node.disabled = true;
    try { await run(); } catch { /* said by call() */ } finally { node.disabled = false; }
  } });
  const at = (s) => new Date(s * 1000).toLocaleString('de-DE', { weekday: 'short', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  const nf = (n, digits = 0) => n.toLocaleString('de-DE', { maximumFractionDigits: digits });

  // ---- the bot's state in words -------------------------------------------
  const phases = { reading: 'liest', thinking: 'denkt nach', writing: 'schreibt', preparing_tool: 'arbeitet', tool: 'arbeitet', approval: 'wartet auf dich', login: 'wartet auf deine Anmeldung', warming: 'wärmt auf', resetting: 'leert den Kontext' };
  function stateOf(b) {
    const m = b?.model || {}, f = m.model || {};
    if (!b) return ['off', 'nicht erreichbar'];
    if (b.training) return ['wait', 'Training hat Vorrang'];
    if (!b.enabled || m.state === 'stopped') return ['off', 'aus'];
    switch (m.state) {
      case 'ready': break;
      case 'loading': return ['wait', 'Modell lädt'];
      case 'downloading': return ['wait', 'lädt herunter' + (f.total ? ' ' + Math.floor((f.bytes / f.total) * 100) + ' %' : '')];
      case 'verifying': return ['wait', 'Modell wird geprüft'];
      case 'unloading': return ['wait', 'Modell wird entladen'];
      case 'paused': return ['wait', 'angehalten'];
      case 'missing': return ['bad', 'Modell fehlt'];
      case 'corrupt': return ['bad', 'Modelldatei beschädigt'];
      case 'failed': return ['bad', 'Start fehlgeschlagen'];
      default: return ['off', 'nicht erreichbar'];
    }
    if (!b.busy && b.phase === 'idle') return ['ready', 'bereit'];
    const read = b.phase === 'reading' && b.total > 0 ? ' ' + Math.min(99, Math.floor((100 * b.processed) / b.total)) + ' %' : '';
    return ['busy', (phases[b.phase] || 'arbeitet') + read];
  }

  // ---- header -------------------------------------------------------------
  // One button for the bot: its state, and a tap opens its computer. It is
  // made once and only its words change, so nothing moves under a finger.
  let nudged = 0;
  function paintTop() {
    const b = bot(), box = $('#chips');
    $('#training').hidden = !b?.training;
    if (!box) return;
    if (!b) { box.replaceChildren(); return; }
    if (!box.firstChild)
      box.append(el('button', { class: 'chip', type: 'button', onclick: computerSheet }, el('span', { class: 'dot' }), el('span', { class: 'name' }), el('span', { class: 'state' })));
    const [cls, text] = stateOf(b), chip = box.firstChild;
    chip.className = 'chip ' + cls + (nudged > Date.now() ? ' nudge' : '');
    chip.title = b.name + ': ' + text;
    chip.setAttribute('aria-label', chip.title);
    chip.querySelector('.name').textContent = b.name;
    chip.querySelector('.state').textContent = cls === 'ready' ? '' : text;
    $('#clear').hidden = false;
    $('.sheet')?.refresh?.();
  }

  async function clearRoom() {
    if (!(await MAG.confirm('Chat leeren?', 'Alle Nachrichten und Dateien des Chats werden gelöscht, und ' + (bot()?.name || 'der Assistent') + ' vergisst das Gespräch. Erinnerungen, Jobs und der Computer bleiben.', 'Leeren', true))) return;
    const out = await call('POST', '/api/room/clear', {}).catch(() => null);
    if (!out) return;
    const failed = Object.values(out.bots || {}).filter((v) => v !== 'ok' && v !== 'offline');
    MAG.toast(failed.length ? 'Chat geleert, Kontext nicht: ' + failed[0] : 'Chat geleert', failed.length > 0);
  }

  // ---- the bot's computer: browser, terminal, files, and its care ----------
  function computerSheet() {
    let live = null;
    const sheet = MAG.sheet('Computer', (content) => {
      const b = bot();
      if (!b) return;
      if (!b.vm) {
        content.append(el('div', { class: 'card' }, note(b.reset?.state === 'running' ? 'Der Computer wird zurückgesetzt …' : b.vm_note === 'creating' ? 'Der Computer wird eingerichtet, das dauert einige Minuten.' : 'Noch kein Computer.' + (b.vm_note ? ' ' + b.vm_note.replace(/^error: /, '') : ''))));
        if (b.vm_note !== 'creating') content.append(el('div', { class: 'btns' }, button('Einrichten', () => call('POST', '/api/bot/' + b.id + '/vm').then(() => MAG.toast('Wird eingerichtet')))));
        return;
      }
      const box = el('div', { class: 'vm-view' }), tabs = el('div', { class: 'seg vm-tabs' });
      const views = { browser: ['Browser', MAG.liveView], terminal: ['Terminal', MAG.terminal], files: ['Dateien', MAG.files], care: ['Verwalten', machine] };
      const show = (key) => {
        live?.stop?.();
        live = views[key][1](b.id);
        box.replaceChildren(live.node);
        for (const tab of tabs.children) tab.classList.toggle('on', tab.dataset.key === key);
      };
      for (const [key, [label]] of Object.entries(views)) tabs.append(el('button', { type: 'button', text: label, dataset: { key }, onclick: () => show(key) }));
      content.append(tabs, box);
      if (b.site) content.append(el('p', { class: 'fine' }, 'Website: ', el('a', { href: b.site + '/', target: '_blank', rel: 'noopener', text: b.site.replace(/^https?:\/\//, '') })));
      show('browser');
    });
    let had = !!bot()?.vm;
    sheet.refresh = () => {
      live?.refresh?.();
      if (!!bot()?.vm === had) return;
      had = !had;            // set up or taken away while the sheet is open
      live?.stop?.();
      live = null;
      sheet.rebuild();
    };
    sheet.addEventListener('closed', () => live?.stop?.());
  }

  // ---- jobs: what the bot does at a time by itself -------------------------
  const DAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];
  const pad = (n) => String(n).padStart(2, '0');
  const localTime = (at) => at.getFullYear() + '-' + pad(at.getMonth() + 1) + '-' + pad(at.getDate()) + 'T' + pad(at.getHours()) + ':' + pad(at.getMinutes());
  function jobForm(one, save) {
    const w = one?.when || {}, days = w.days || [];
    const kind = w.every_minutes ? 'every' : w.once ? 'once' : days.length && days.length < 7 ? (days.join() === '1,2,3,4,5' ? 'weekdays' : 'days') : 'daily';
    const name = el('input', { type: 'text', maxLength: 80, required: true, value: one?.name || '', placeholder: 'Name, z. B. Morgenbriefing', 'aria-label': 'Name' });
    const text = el('textarea', { rows: 3, maxLength: 2000, required: true, value: one?.instruction || '', placeholder: 'Was soll jedes Mal erledigt werden?', 'aria-label': 'Auftrag' });
    const how = el('select', { 'aria-label': 'Wann' }, [['daily', 'Täglich'], ['weekdays', 'Werktags'], ['days', 'An Wochentagen'], ['every', 'Alle … Minuten'], ['once', 'Einmal']].map(([value, label]) => el('option', { value, text: label })));
    how.value = kind;
    const time = el('input', { type: 'time', value: w.time || '07:00', 'aria-label': 'Uhrzeit' });
    const picks = DAYS.map((d, i) => el('input', { type: 'checkbox', value: String(i + 1), checked: days.includes(i + 1) }));
    const dayRow = el('span', { class: 'pair' }, DAYS.map((d, i) => el('label', { class: 'pill' }, picks[i], ' ' + d)));
    const minutes = el('input', { type: 'number', min: 1, max: 44640, step: 1, value: String(w.every_minutes || 60), 'aria-label': 'Minuten' });
    const once = el('input', { type: 'datetime-local', value: w.once ? localTime(new Date(w.once * 1000)) : '', 'aria-label': 'Zeitpunkt' });
    const show = () => {
      time.hidden = !['daily', 'weekdays', 'days'].includes(how.value);
      dayRow.hidden = how.value !== 'days';
      minutes.hidden = how.value !== 'every';
      once.hidden = how.value !== 'once';
    };
    how.addEventListener('change', show);
    show();
    const when = () => ({
      daily: { daily: time.value }, weekdays: { weekdays: time.value },
      days: { days: picks.filter((c) => c.checked).map((c) => +c.value), time: time.value },
      every: { every_minutes: +minutes.value }, once: { once: once.value.replace('T', ' ') },
    })[how.value];
    const go = el('button', { class: 'btn', type: 'submit', text: one ? 'Speichern' : 'Anlegen' });
    return el('form', { class: 'form', onsubmit: (e) => {
      e.preventDefault();
      go.disabled = true;
      save({ name: name.value, instruction: text.value, when: when() }).catch(quiet).finally(() => { go.disabled = false; });
    } }, name, text, how, time, dayRow, minutes, once, go);
  }
  function jobs(count) {
    const list = el('div');
    const load = () => MAG.api('GET', '/api/routines').then(({ routines }) => {
      count.textContent = routines.length || 'keine';
      list.replaceChildren(...routines.map((one) => {
        const act = (what) => call('POST', '/api/routines/' + one.id + '/' + what).then(load);
        return el('details', { class: 'item' },
          el('summary', {}, el('b', { text: one.name }), el('small', { text: one.when_text + (one.paused ? ' · pausiert' : one.next ? ' · nächstes Mal ' + at(one.next) : '') })),
          jobForm(one, (body) => call('PUT', '/api/routines/' + one.id, body).then(() => { MAG.toast('Job gespeichert'); return load(); })),
          el('span', { class: 'pair' },
            button('Jetzt ausführen', () => act('run')),
            button(one.paused ? 'Fortsetzen' : 'Pausieren', () => act(one.paused ? 'resume' : 'pause')),
            button('Löschen', async () => { if (await MAG.confirm('Job „' + one.name + '“ löschen?', 'Er läuft danach nicht mehr.', 'Löschen', true)) await call('DELETE', '/api/routines/' + one.id).then(load); }, true)));
      }), el('details', { class: 'item' }, el('summary', {}, el('b', { class: 'more', text: 'Neuer Job' })),
        jobForm(null, (body) => call('POST', '/api/routines', body).then(() => { MAG.toast('Job angelegt'); return load(); }))));
    }).catch(() => list.replaceChildren(note('Jobs nicht lesbar.')));
    load();
    return list;
  }

  // ---- memories -----------------------------------------------------------
  function memories(id, count) {
    const list = el('div'), text = el('input', { type: 'text', maxLength: 500, placeholder: 'Neue Erinnerung', 'aria-label': 'Neue Erinnerung' });
    const load = () => MAG.api('GET', '/api/bot/' + id + '/memory').then(({ memory }) => {
      count.textContent = memory.length || 'keine';
      list.replaceChildren(...memory.map((entry, i) => el('div', { class: 'mem' }, el('span', { text: entry.text }),
        el('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Vergessen: ' + entry.text, html: MAG.icons.x, onclick: () => call('DELETE', '/api/bot/' + id + '/memory/' + i).then(load, quiet) }))));
    }).catch(() => list.replaceChildren(note('Erinnerungen nicht lesbar.')));
    load();
    return el('div', {}, list, el('form', { class: 'form line', onsubmit: (e) => {
      e.preventDefault();
      const value = text.value.trim();
      if (value) call('POST', '/api/bot/' + id + '/memory', { text: value }).then(() => { text.value = ''; return load(); }).catch(quiet);
    } }, text, el('button', { class: 'btn', type: 'submit', text: 'Merken' })));
  }

  // ---- plugins: services in the net that give the bot tools (MCP) ----------
  function plugins(count) {
    const list = el('div');
    const field = (label, props) => el('input', { type: 'text', 'aria-label': label, placeholder: label, autocomplete: 'off', spellcheck: false, ...props });
    const load = () => MAG.api('GET', '/api/plugins').then(({ plugins: all }) => {
      count.textContent = all.length || 'keine';
      const name = field('Name', { maxLength: 60, required: true }), url = field('Adresse (https://…/mcp)', { type: 'url', required: true });
      const secret = field('Token (falls nötig)', { type: 'password', autocomplete: 'new-password' }), go = el('button', { class: 'btn', type: 'submit', text: 'Verbinden' });
      list.replaceChildren(...all.map((p) => el('div', { class: 'set' },
        el('div', { class: 'txt' }, p.name, el('small', { class: p.status === 'ok' ? '' : 'bad', text: p.status === 'ok' ? p.tools.length + ' Werkzeuge' : 'nicht erreichbar' + (p.error ? ': ' + p.error : '') })),
        el('span', { class: 'pair' },
          button('Neu laden', () => call('POST', '/api/plugins/' + p.id + '/refresh').then(load)),
          button('Entfernen', async () => { if (await MAG.confirm(p.name + ' entfernen?', 'Seine Werkzeuge und ein gespeichertes Token sind dann weg.', 'Entfernen', true)) await call('DELETE', '/api/plugins/' + p.id).then(load); }, true)))),
      el('details', { class: 'item' }, el('summary', {}, el('b', { class: 'more', text: 'Plugin verbinden' })),
        el('form', { class: 'form', onsubmit: (e) => {
          e.preventDefault();
          go.disabled = true;
          call('POST', '/api/plugins', { name: name.value, url: url.value, auth: secret.value ? 'bearer' : 'none', secret: secret.value })
            .then(({ plugin }) => { MAG.toast(plugin.status === 'ok' ? plugin.name + ' verbunden' : plugin.name + ' gespeichert, aber nicht erreichbar', plugin.status !== 'ok'); return load(); })
            .catch(quiet).finally(() => { go.disabled = false; });
        } }, name, url, secret, go)));
    }).catch(() => list.replaceChildren(note('Plugins nicht lesbar.')));
    load();
    return list;
  }

  // ---- backup and the state of the bot's computer --------------------------
  // A save's name is its time (UTC) and kind: 20261112T091500Z-manual.
  function saveDate(id) {
    const m = /^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z/.exec(id || '');
    return m ? new Date(Date.UTC(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6])).toLocaleString('de-DE', { dateStyle: 'medium', timeStyle: 'short' }) : id || '';
  }
  function backup() {
    const line = el('small', { text: '…' });
    const now = button('Jetzt sichern', () => call('POST', '/api/backup').then(() => { MAG.toast('Sicherung läuft'); setTimeout(draw, 1500); }));
    const draw = () => MAG.api('GET', '/api/backup').then((b) => {
      line.textContent = b.running ? 'läuft gerade …' : (b.last_success ? 'zuletzt ' + at(b.last_success) : 'noch nie') + (b.healthy ? '' : ' · veraltet');
      now.hidden = b.running;
      if (b.running) setTimeout(() => line.isConnected && draw(), 10000);
    }).catch(() => { line.textContent = 'nicht lesbar'; });
    draw();
    return el('div', { class: 'set' }, el('div', { class: 'txt' }, 'Sicherung', line), now);
  }
  // Its state, its nightly saves and a fresh start (the last tab of the computer).
  function machine() {
    const b = bot();
    const state = el('small'), list = el('div');
    const load = () => MAG.api('GET', '/api/vm/' + b.id + '/saves').then(({ saves }) => list.replaceChildren(...saves.map((one) =>
      row('Stand vom ' + saveDate(one.id), MAG.bytes(one.bytes), button('Wiederherstellen', async () => {
        if (await MAG.confirm('Computer wiederherstellen?', 'Dateien, Programme und Browser sind danach wieder wie am ' + saveDate(one.id) + '. Der jetzige Stand bleibt als Sicherung erhalten.', 'Wiederherstellen', true))
          await call('POST', '/api/vm/' + b.id + '/restore', { save: one.id }).then(() => MAG.toast('Wird wiederhergestellt'));
      }))))).catch(() => list.replaceChildren(note('Sicherungen nicht lesbar.')));
    let before = null;
    const refresh = () => {
      const b = bot();
      if (!b) return;
      const now = b.reset?.state === 'running' ? 'wird zurückgesetzt …' : b.restore?.state === 'running' ? 'wird wiederhergestellt …' : b.saving ? 'wird gesichert …'
        : b.reset?.state === 'failed' ? 'Zurücksetzen fehlgeschlagen: ' + (b.reset.error || '') : b.restore?.state === 'failed' ? 'Wiederherstellen fehlgeschlagen: ' + (b.restore.error || '') : b.vm ? 'bereit' : 'nicht eingerichtet';
      if (now === before) return;
      state.textContent = before = now;
      load();
    };
    refresh();
    return { refresh, node: el('div', { class: 'card' }, el('div', { class: 'set' }, el('div', { class: 'txt' }, 'Zustand', state)), list,
      row('Zurücksetzen', 'Neuer, leerer Computer; auch Gespräch und Erinnerungen sind weg', button('Zurücksetzen', async () => {
        if (await MAG.confirm(b.name + ' zurücksetzen?', 'Alle Dateien, Programme, Anmeldungen und die Website auf dem Computer werden gelöscht, ebenso Gespräch und Erinnerungen. Das lässt sich nicht rückgängig machen.', 'Zurücksetzen', true))
          await call('POST', '/api/vm/' + b.id + '/reset').then(() => MAG.toast('Wird zurückgesetzt'));
      }, true))) };
  }

  // ---- settings -----------------------------------------------------------
  function settingsSheet() {
    MAG.sheet('Einstellungen', (content, sheet) => {
      const b = bot(), s = S.settings;
      if (!b) return void content.append(note('Der Raum ist gerade nicht erreichbar.'));
      const put = (patch) => call('PUT', '/api/bot/' + b.id, patch);
      const count = () => el('small', { text: '' });

      // Assistant
      const state = el('small'), speed = el('dd');
      const power = toggle('An', b.enabled && b.model?.state !== 'stopped', async (on) => {
        await put({ enabled: on });
        if (on && bot()?.model?.state === 'stopped') await call('POST', '/api/bot/' + b.id + '/model', { action: 'start' });
      });
      const name = el('input', { type: 'text', value: b.name, maxLength: 24, autocomplete: 'off', spellcheck: false, 'aria-label': 'Name',
        onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); }, onchange: change(b.name, 'value', (v) => put({ name: v.trim() }).then(() => MAG.toast('Gespeichert'))) });
      const persona = el('textarea', { rows: 3, maxLength: 2000, value: b.persona || '', placeholder: 'z. B. Antworte knapp und direkt.', 'aria-label': 'Anweisungen',
        onchange: change(b.persona || '', 'value', (v) => put({ persona: v }).then(() => MAG.toast('Gespeichert'))) });
      const kept = count(), planned = count(), linked = count();
      content.append(...group('Assistent',
        el('div', { class: 'set' }, el('div', { class: 'txt' }, 'Eingeschaltet', state), power),
        row('Name', null, name),
        el('div', { class: 'set col' }, el('div', { class: 'txt' }, 'Anweisungen', el('small', { text: 'Gelten für jede Antwort' })), persona),
        fold('Erinnerungen', kept, memories(b.id, kept)),
        fold('Jobs', planned, jobs(planned))));

      // Rights
      content.append(...group('Rechte',
        row('Internet', 'Suche und Browser', toggle('Internet', s.web !== false, (v) => call('PUT', '/api/settings', { web: v }))),
        row('Ohne Rückfrage arbeiten', 'Senden, löschen, veröffentlichen. Käufe fragen immer.', toggle('Ohne Rückfrage arbeiten', s.assist?.auto, (v) => call('PUT', '/api/settings', { assist: { auto: v } }))),
        fold('Plugins', linked, plugins(linked))));

      // This device
      const theme = localStorage.getItem('mag-theme') || 'auto', size = localStorage.getItem('mag-size') || '16';
      const device = [
        row('Farben', null, select('Farben', theme, [['auto', 'Wie das Gerät'], ['dark', 'Dunkel'], ['light', 'Hell']], (v) => { localStorage.setItem('mag-theme', v); applyLook(); })),
        row('Schriftgröße', null, select('Schriftgröße', size, [['15', 'Klein'], ['16', 'Normal'], ['18', 'Groß'], ['20', 'Sehr groß']], (v) => { localStorage.setItem('mag-size', v); applyLook(); }))];
      if (MAG.voices?.possible()) {
        const now = MAG.voices.get(), voice = el('span', { class: 'pair' });
        MAG.voices.options().then((options) => voice.append(
          select('Stimme', now.voice, options.map((o) => [o.id, o.label]), (v) => MAG.voices.set({ voice: v })),
          select('Tempo', now.rate, MAG.voices.rates.map((r) => [String(r), nf(r, 2) + '×']), (v) => MAG.voices.set({ rate: +v })))).catch(quiet);
        device.push(row('Vorlesen', null, voice));
      }
      if (S.features.push && 'serviceWorker' in navigator && 'PushManager' in window) {
        const push = toggle('Mitteilungen', false, (v) => setPush(v).then(async () => { if ((await pushState()) !== v) throw new Error('unverändert'); }));
        pushState().then((on) => { push.firstChild.checked = on; });
        device.push(row('Mitteilungen', window.Notification?.permission === 'denied' ? 'im Browser blockiert' : 'Wenn eine lange Antwort fertig ist', push));
      }
      content.append(...group('Dieses Gerät', ...device));

      // System
      const facts = el('dl', { class: 'kv' }), fact = (k, v) => facts.append(el('dt', { text: k }), v instanceof Node ? v : el('dd', { text: v }));
      fact('Modell', b.model?.label || b.model?.file || '–');
      fact('Tempo', speed);
      const media = el('dd', { text: '…' });
      fact('Bilder, Videos, 3D', media);
      fact('Version', MAG.version);
      MAG.api('GET', '/api/system').then((info) => { media.textContent = info.idol ? 'bereit' : 'nicht erreichbar'; }, () => { media.textContent = 'unbekannt'; });
      content.append(...group('System', facts, backup(),
        row('Modell neu laden', 'Dauert einige Minuten', button('Neu laden', async () => {
          if (await MAG.confirm('Modell neu laden?', 'Eine laufende Antwort bricht ab.', 'Neu laden', true))
            await call('POST', '/api/bot/' + b.id + '/model', { action: 'restart' }).then(() => MAG.toast('Modell wird neu geladen'));
        }))));

      // The parts that follow the live state.
      sheet.refresh = () => {
        const b = bot();
        if (!b) return;
        state.textContent = stateOf(b)[1] + (b.model?.state === 'failed' && b.model.detail ? ': ' + b.model.detail : '');
        speed.textContent = b.tps ? nf(b.tps, 1) + ' Token/s' : '–';
        if (!power.firstChild.disabled) power.firstChild.checked = b.enabled && b.model?.state !== 'stopped';
      };
      sheet.refresh();
    });
  }

  // ---- look ---------------------------------------------------------------
  function applyLook() {
    const theme = localStorage.getItem('mag-theme') || 'auto';
    if (theme === 'auto') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
    document.documentElement.style.setProperty('--size', (localStorage.getItem('mag-size') || '16') + 'px');
    const dark = theme === 'dark' || (theme === 'auto' && !matchMedia('(prefers-color-scheme: light)').matches);
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', dark ? '#17181b' : '#ffffff');
  }
  applyLook();

  // ---- push ---------------------------------------------------------------
  const b64 = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
  async function pushState() {
    try { return !!(await (await navigator.serviceWorker.ready).pushManager.getSubscription()); } catch { return false; }
  }
  async function setPush(on) {
    try {
      const reg = await navigator.serviceWorker.ready, current = await reg.pushManager.getSubscription();
      if (!on) {
        if (current) { await MAG.api('DELETE', '/api/push/subscribe', { endpoint: current.endpoint }); await current.unsubscribe(); }
        return;
      }
      if ((await Notification.requestPermission()) !== 'granted') return MAG.toast('Mitteilungen sind im Browser nicht erlaubt', true);
      const key = (await MAG.api('GET', '/api/push/vapid')).publicKey;
      const sub = current || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64(key) }));
      await MAG.api('POST', '/api/push/subscribe', sub.toJSON());
    } catch (err) {
      MAG.toast('Mitteilungen: ' + err.message, true);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    $('#clear').addEventListener('click', clearRoom);
    $('#settings').addEventListener('click', settingsSheet);
    // The keyboard shrinks the visual viewport, not the layout viewport.
    const fit = () => document.documentElement.style.setProperty('--vh', (window.visualViewport?.height || window.innerHeight) + 'px');
    window.visualViewport?.addEventListener('resize', fit);
    window.addEventListener('resize', fit);
    fit();
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
    MAG.connect();
  });
  MAG.on('bots', paintTop);
  MAG.on('settings', paintTop);
  MAG.on('online', (on) => { $('#offline').hidden = on; });
  // The bot cannot answer right now: its chip says why and moves once.
  MAG.on('notice', (ev) => { if (ev.bot) nudged = Date.now() + 1200; if (ev.text) MAG.toast(ev.text); paintTop(); });
})();
