// The composer: text, attachments, photo-to-3D with its quality. Dictation
// writes into the same field (dictate.js).
'use strict';
(function () {
  const { MAG } = window, { el, $ } = MAG;
  const coarse = matchMedia('(pointer: coarse)').matches;
  let input, sendBtn, stagedBox;
  let staged = [];           // {att, url} uploaded, not sent yet
  let failed = [];           // {file, why, again}: a picture or file that did not arrive, kept for another try
  let uploading = 0, sending = false;
  let mode3d = false;
  let modeImage = false;      // a picture from words (FLUX.2 klein on the MI50)
  let modeVideo = false;      // a video with its sound (H3): from words alone, or with a picture as its start or its figure
  let videoPick = { seconds: 5, use: 'first' };   // its length and what the picture is, set where the order is painted
  let videoIdea = null;       // "Vorschlag" for its words, as long as the video is being written
  let shape = MAG.prefs.getItem('mag-image-shape') || 'square';
  let quality = MAG.prefs.getItem('mag-3d-quality') || 'normal';

  // One line to about seven, fewer where a keyboard leaves little to see; beyond that the text scrolls (without a bar).
  function resize() {
    const style = getComputedStyle(input);
    const frame = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
    const line = parseFloat(style.lineHeight) || 22;
    const lines = Math.max(2, Math.min(7, Math.floor(((window.visualViewport?.height || window.innerHeight) - 280) / line)));
    const max = Math.round(line * lines + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom) + frame);
    const top = input.scrollTop;
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight + frame, max) + 'px';
    input.scrollTop = top;
  }
  let stops = false, sentAt = 0; // sentAt: a double tap on Senden is no Stop
  function refresh() {
    const has3dImage = staged.some((s) => s.att.kind === 'image');
    const training = MAG.state.bots.some(b => b.training);
    // While the bot works and there is nothing to send, the same button stops it.
    stops = !sending && !uploading && !failed.length && !staged.length && !input.value.trim() && !mode3d && !modeImage && !modeVideo &&
      !!MAG.bot(MAG.selectedBot)?.busy;
    sendBtn.classList.toggle('stop', stops);
    sendBtn.disabled = stops ? false : training || sending || uploading > 0 || failed.length > 0 || (mode3d ? !has3dImage : modeImage ? !input.value.trim()
      : modeVideo ? !input.value.trim() : !input.value.trim() && !staged.length);
    sendBtn.setAttribute('aria-busy', String(sending));
    sendBtn.setAttribute('aria-label', stops ? 'Antwort stoppen' : training ? 'Trainingslauf aktiv' : sending ? 'Wird gesendet' : mode3d ? '3D-Modell erstellen' : modeImage ? 'Bild erzeugen' : modeVideo ? 'Video erzeugen' : 'Senden');
    sendBtn.innerHTML = sending ? '<span class="spin"></span>' : stops ? MAG.icons.stop : mode3d ? MAG.icons.cube : modeImage ? MAG.icons.image : modeVideo ? MAG.icons.play : MAG.icons.send;
    input.placeholder = mode3d ? 'Foto zu 3D' : modeImage ? 'Was soll auf dem Bild sein?'
      : modeVideo ? (has3dImage ? 'Was passiert, was hört man?' : 'Was ist zu sehen, was passiert, was hört man?') : 'Nachricht';
  }
  function paintStaged() {
    stagedBox.replaceChildren();
    for (const s of staged) {
      stagedBox.append(el('div', { class: 'staged' },
        s.att.kind === 'image' ? el('img', { src: s.url, alt: '' }) : MAG.icon('file'),
        el('span', { class: 'nm', text: s.att.name }),
        el('button', { class: 'x', 'aria-label': 'Entfernen', html: MAG.icons.x, onclick: () => { staged = staged.filter((x) => x !== s); paintStaged(); } })));
    }
    if (uploading) stagedBox.append(el('div', { class: 'staged' }, el('span', { class: 'spin' }), el('span', { class: 'nm', text: 'Lädt hoch …' })));
    // Nothing is lost without a word: what did not arrive stays here with why, and can be sent again.
    for (const f of failed)
      stagedBox.append(el('div', { class: 'staged failed' }, MAG.icon(f.file ? 'image' : 'camera'),
        el('span', { class: 'nm', text: f.why }),
        el('button', { class: 'pill', text: f.file ? 'Erneut senden' : 'Noch einmal', onclick: () => { failed = failed.filter((x) => x !== f); paintStaged(); f.again(); } }),
        f.file ? null : el('button', { class: 'pill', text: 'Kamera-App', onclick: () => { failed = failed.filter((x) => x !== f); paintStaged(); shoot(); } }),
        f.cameraRecovery ? el('button', { class: 'pill', text: 'Kamera im Browser (Notlösung)', onclick: () => {
          failed = failed.filter((x) => x !== f); paintStaged(); shootInPage();
        } }) : null,
        el('button', { class: 'x', 'aria-label': 'Verwerfen', html: MAG.icons.x, onclick: () => { failed = failed.filter((x) => x !== f); paintStaged(); } })));
    if (modeImage) {
      const seg = el('div', { class: 'seg', role: 'group', 'aria-label': 'Format' });
      for (const [key, label] of [['square', 'Quadrat'], ['wide', 'Quer'], ['tall', 'Hoch']])
        seg.append(el('button', { class: key === shape ? 'on' : '', text: label, onclick: () => { shape = key; MAG.prefs.setItem('mag-image-shape', key); paintStaged(); } }));
      stagedBox.append(el('div', { class: 'staged order' }, MAG.icon('image'), el('span', { text: 'Bild erzeugen' }), seg,
        el('button', { class: 'x', 'aria-label': 'Bild abbrechen', html: MAG.icons.x, onclick: () => { modeImage = false; paintStaged(); } })));
    }
    if (modeVideo) {
      // From a picture (gallery, camera) or from words alone: then the
      // picture is painted first and the video follows by itself.
      const picture = staged.some((s) => s.att.kind === 'image');
      const choice = MAG.videoChoice(() => paintStaged());
      videoPick = choice.pick;
      stagedBox.append(el('div', { class: 'staged order' }, MAG.icon('play'), el('span', { text: 'Video erzeugen' }), choice.box,
        el('button', { class: 'x', 'aria-label': 'Video abbrechen', html: MAG.icons.x, onclick: () => { modeVideo = false; paintStaged(); } })));
      videoIdea ||= ideaForVideo();
      stagedBox.append(el('div', { class: 'staged source idea' },
        ...(picture ? [choice.uses(true)] : uploading ? [] : [
          el('button', { class: 'pill', onclick: () => pick('image/png,image/jpeg,image/webp', false, paintStaged) }, MAG.icon('image'), el('b', { text: 'Galerie' })),
          el('button', { class: 'pill', onclick: () => shoot(paintStaged) }, MAG.icon('camera'), el('b', { text: 'Kamera' }))]),
        videoIdea.idea, videoIdea.back, videoIdea.wait));
    } else videoIdea = null;
    if (mode3d) {
      const seg = el('div', { class: 'seg', role: 'group', 'aria-label': 'Qualität' });
      for (const [key, label] of [['fast', 'Schnell'], ['normal', 'Normal'], ['high', 'Hoch']])
        seg.append(el('button', { class: key === quality ? 'on' : '', text: label, onclick: () => { quality = key; MAG.prefs.setItem('mag-3d-quality', key); paintStaged(); } }));
      stagedBox.append(el('div', { class: 'staged order' }, MAG.icon('cube'), el('span', { text: 'Foto zu 3D' }), seg,
        el('button', { class: 'x', 'aria-label': '3D abbrechen', html: MAG.icons.x, onclick: () => { mode3d = false; paintStaged(); } })));
      // The photo comes from the gallery or straight from the camera.
      if (!staged.some((s) => s.att.kind === 'image') && !uploading)
        stagedBox.append(el('div', { class: 'staged source' },
          el('button', { class: 'pill', onclick: () => pick('image/png,image/jpeg,image/webp', false, paintStaged) }, MAG.icon('image'), el('b', { text: 'Galerie' })),
          el('button', { class: 'pill', onclick: () => shoot(paintStaged) }, MAG.icon('camera'), el('b', { text: 'Kamera' }))));
      // Sent as it is, the photo is one model. In a photo with several things Chris says which is meant.
      const photo = staged.find((s) => s.att.kind === 'image');
      if (photo && !photo.cut && !uploading)
        stagedBox.append(el('div', { class: 'staged source' },
          el('button', { class: 'pill', onclick: () => choose(photo) }, MAG.icon('cube'), el('b', { text: 'Objekt wählen' }))));
    }
    refresh();
    resize();   // another order has another placeholder, on a phone of two lines
  }

  // The same "Vorschlag" as in the sheets of a video: from the picture, from the words in the field, or an idea of its own.
  function ideaForVideo() {
    const own = MAG.videoIdea({ get: () => input.value, open: () => videoIdea === own && !sending,
      set: (value, mine) => {
        input.value = value;
        try { sessionStorage.setItem('mag-draft', value); } catch { /* private mode */ }
        resize();
        refresh();
        if (mine) input.focus();
      },
      ask: async (text) => {
        if (uploading) throw new Error('Das Bild lädt noch hoch.');
        const photo = staged.find((s) => s.att.kind === 'image');
        return MAG.api('POST', '/api/video/suggest', { seconds: videoPick.seconds, ...(photo ? { file: photo.att.file, use: videoPick.use } : {}), ...(text ? { text } : {}) });
      } });
    return own;
  }

  // A HEIC/HEIF photo (an iPhone's) as JPEG where this browser can read it, so every device shows it.
  async function asJpeg(file) {
    if (!/hei[cf]/i.test(file.type) && !/\.hei[cf]$/i.test(file.name || '')) return file;
    try {
      const bitmap = await createImageBitmap(file);
      const canvas = el('canvas', { width: bitmap.width, height: bitmap.height });
      canvas.getContext('2d').drawImage(bitmap, 0, 0);
      const blob = await new Promise((done) => canvas.toBlob(done, 'image/jpeg', 0.92));
      return blob ? new File([blob], (file.name || 'foto').replace(/\.hei[cf]$/i, '') + '.jpg', { type: 'image/jpeg' }) : file;
    } catch { return file; }
  }
  async function addFiles(files, then) {
    for (let file of files) {
      const lost = (why) => { failed.push({ file: file.size ? file : null, why, again: () => (file.size ? addFiles([file], then) : shoot(then)) }); MAG.toast(why, true); paintStaged(); };
      if (file.size > 64 * 1024 * 1024) { lost((file.name || 'Die Datei') + ' ist größer als 64 MB.'); continue; }
      if (!file.size) { lost('Das Foto kam leer an (die Kamera hat es nicht übergeben).'); continue; }
      uploading++;
      paintStaged();
      file = await asJpeg(file);
      // A photo that was just taken may still be written by the phone: the room
      // says when a picture ends in its middle, and the file is read again
      // twice before it is sent as it is.
      for (let again = 0; ; again++) {
        try {
          const att = await MAG.api('POST', '/api/upload?name=' + encodeURIComponent(file.name || 'datei') + (again === 2 ? '&force=1' : ''), file);
          if (!att?.file) throw new Error('Bestätigung für den Anhang fehlt.');
          if (att.cut) MAG.toast((file.name || 'Das Bild') + ' ist unvollständig: die Datei endet mitten im Bild', true);
          staged.push({ att, url: '/api/file/' + encodeURIComponent(att.file) });
        } catch (err) {
          if (err.data?.code === 'truncated' && again < 2) { await new Promise((done) => setTimeout(done, 1500 * (again + 1))); continue; }
          failed.push({ file, why: 'Nicht angekommen: ' + err.message, again: () => addFiles([file], then) });
          MAG.toast('Upload fehlgeschlagen: ' + err.message, true);
        }
        break;
      }
      uploading--;
      paintStaged();
    }
  }
  // Use the operating system's native camera chooser on mobile. It offers
  // autofocus, zoom, image processing and familiar controls; no competing
  // getUserMedia camera sheet. A browser reload during the camera hand-off
  // cannot be prevented on every phone, so keep a recovery route via Gallery.
  function pick(accept, capture, then) {
    const chooser = el('input', { type: 'file', accept, multiple: !capture && !then, hidden: true });
    if (capture) {
      chooser.capture = 'environment';
      try { sessionStorage.setItem('mag-camera', String(Date.now())); } catch { /* private mode */ }
    }
    const done = () => { try { sessionStorage.removeItem('mag-camera'); } catch { /* private mode */ } };
    chooser.addEventListener('change', async () => {
      done();
      const files = [...chooser.files];
      chooser.remove();
      if (capture && !files.length) {
        failed.push({ file: null, cameraRecovery: true, why: 'Die Kamera hat kein Foto zurückgegeben.', again: () => pick('image/*', true, then) });
        paintStaged();
        return;
      }
      await addFiles(files, then);
      then?.();
    });
    chooser.addEventListener('cancel', () => { done(); chooser.remove(); });
    document.body.append(chooser);
    chooser.click();
  }
  // Native is ALWAYS the primary camera. Some Android browsers discard
  // the tab while the native camera is foregrounded; in that case no
  // JavaScript can recover an unreturned file. Offer a minimal in-page
  // camera ONLY after that failure (never as the normal camera path).
  async function shootInPage(then) {
    if (!navigator.mediaDevices?.getUserMedia) return shoot(then);
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'environment', width: { ideal: 2048 }, height: { ideal: 1536 } },
      audio: false,
    }); }
    catch { return shoot(then); }
    const video = el('video', { autoplay: true, playsinline: true, muted: true });
    video.srcObject = stream;
    const sheet = MAG.sheet('Kamera (Notlösung)', (body, _, close) => {
      const button = el('button', { class: 'pill', text: 'Foto aufnehmen', onclick: async () => {
        button.disabled = true;
        let blob = null;
        const track = stream.getVideoTracks()[0];
        if (track && 'ImageCapture' in window) {
          try { blob = await new ImageCapture(track).takePhoto(); } catch {}
        }
        if (!blob && video.videoWidth) {
          const canvas = el('canvas', { width: video.videoWidth, height: video.videoHeight });
          canvas.getContext('2d').drawImage(video, 0, 0);
          blob = await new Promise((done) => canvas.toBlob(done, 'image/jpeg', .92));
        }
        close();
        if (blob) await addFiles([new File([blob], 'kamera.jpg', { type: blob.type || 'image/jpeg' })], then);
        else { failed.push({ file: null, cameraRecovery: true, why: 'Das Ersatzbild konnte nicht aufgenommen werden.', again: () => shootInPage(then) }); paintStaged(); }
        then?.();
      } });
      body.append(el('div', { class: 'shoot' }, video, el('div', { class: 'shoot-bar' }, button)));
    });
    sheet.classList.add('camera-sheet');
    sheet.addEventListener('closed', () => stream.getTracks().forEach((t) => t.stop()));
  }
  const shoot = (then) => pick('image/*', true, then);

  // ---- which object of the photo ------------------------------------------
  const picture = (src) => new Promise((done, fail) => { const i = new Image(); i.onload = () => done(i); i.onerror = () => fail(new Error('Bild lässt sich nicht lesen')); i.src = src; });
  // The photo with everything but one object cut away (transparent), no
  // larger than the object: a canvas.
  async function cutOut(image, mask) {
    const scale = Math.min(1, 2048 / Math.max(image.naturalWidth, image.naturalHeight));
    const w = Math.round(image.naturalWidth * scale), h = Math.round(image.naturalHeight * scale);
    const shape = el('canvas', { width: w, height: h }), sc = shape.getContext('2d', { willReadFrequently: true });
    sc.drawImage(await picture('data:image/png;base64,' + mask.png), 0, 0, w, h);
    const px = sc.getImageData(0, 0, w, h);
    for (let i = 0; i < px.data.length; i += 4) px.data[i + 3] = px.data[i];
    sc.putImageData(px, 0, 0);
    const whole = el('canvas', { width: w, height: h }), wc = whole.getContext('2d');
    wc.drawImage(image, 0, 0, w, h);
    wc.globalCompositeOperation = 'destination-in';
    wc.drawImage(shape, 0, 0);
    const k = w / mask.width, pad = Math.round(0.04 * Math.max(w, h));
    const [l, t, r, b] = [Math.max(0, Math.floor(mask.box[0] * k) - pad), Math.max(0, Math.floor(mask.box[1] * k) - pad), Math.min(w, Math.ceil(mask.box[2] * k) + pad), Math.min(h, Math.ceil(mask.box[3] * k) + pad)];
    const out = el('canvas', { width: Math.max(1, r - l), height: Math.max(1, b - t) });
    out.getContext('2d').drawImage(whole, l, t, r - l, b - t, 0, 0, r - l, b - t);
    return out;
  }
  async function uploadCut(canvas, name) {
    const blob = await new Promise((done) => canvas.toBlob(done, 'image/png'));
    if (!blob) throw new Error('Das Objekt ließ sich nicht ausschneiden');
    const att = await MAG.api('POST', '/api/upload?name=' + encodeURIComponent(name), blob);
    if (!att?.file) throw new Error('Bestätigung für den Anhang fehlt.');
    return { att, url: '/api/file/' + encodeURIComponent(att.file), cut: true };
  }
  // The sheet: tap an object and see what was understood, or have every
  // object found and take those that are wanted, each as a model of its own.
  function choose(photo) {
    const base = (photo.att.name || 'foto').replace(/\.[a-z0-9]+$/i, '');
    MAG.sheet('Objekt wählen', (content, _, close) => {
      const view = el('div', { class: 'choose' }), img = el('img', { src: photo.url, alt: '' }), over = el('div', { class: 'cut' });
      const hint = el('p', { class: 'hint', text: 'Tippe auf das Objekt, aus dem das Modell werden soll.' });
      const bar = el('div', { class: 'row' }), list = el('div', { class: 'objects' });
      view.append(img, over);
      content.append(hint, view, bar, list);
      let busy = false, one = null, many = [];
      let batch;
      const say = (text) => { hint.textContent = text; };
      const paint = () => {
        bar.replaceChildren();
        if (busy) return bar.append(el('span', { class: 'spin' }));
        if (batch) return bar.append(el('button', { class: 'pill on', onclick: takeAll,
          text: 'Ab Objekt ' + (batch.index + 1) + ' fortsetzen' }));
        if (one) bar.append(el('button', { class: 'pill on', onclick: take }, MAG.icon('cube'), el('b', { text: 'Dieses Objekt' })));
        const wanted = many.filter((o) => o.on).length;
        if (wanted) bar.append(el('button', { class: 'pill on', onclick: takeAll }, MAG.icon('cube'),
          el('b', { text: wanted === 1 ? '1 Modell erstellen' : wanted + ' Modelle erstellen' })));
        bar.append(el('button', { class: 'pill', onclick: all }, el('b', { text: 'Alle einzeln' })));
      };
      const ask = async (body, wait) => {
        busy = true; paint(); say(wait);
        try { return await MAG.api('POST', '/api/3d/select', Object.assign({ file: photo.att.file }, body)); }
        catch (err) { say(err.message); return null; }
        finally { busy = false; paint(); }
      };
      const masks = (found) => found.masks.map((m) => Object.assign(m, { width: found.width }));
      async function find(where, wait) {
        const found = await ask(where, wait);
        if (!found) return;
        if (!found.masks.length) return say('Dort ist kein Objekt zu erkennen. Tippe noch einmal.');
        one = await cutOut(await picture(photo.url), masks(found)[0]);
        over.replaceChildren(el('img', { src: one.toDataURL(), alt: '', style: place(found.masks[0], found) }));
        view.classList.add('picked');
        say('Das wird das Modell. Tippe woanders hin, wenn etwas anderes gemeint ist.');
        paint();
      }
      img.addEventListener('click', (e) => {
        if (busy || batch) return;
        const box = img.getBoundingClientRect();
        find({ x: (e.clientX - box.left) / box.width, y: (e.clientY - box.top) / box.height }, 'Das Objekt wird gesucht …');
      });
      // Where the cut lies on the photo, in per cent of it.
      function place(mask, found) {
        const pad = 0.04 * Math.max(found.width, found.height);
        const l = Math.max(0, mask.box[0] - pad), t = Math.max(0, mask.box[1] - pad), r = Math.min(found.width, mask.box[2] + pad), b = Math.min(found.height, mask.box[3] + pad);
        return `left:${100 * l / found.width}%;top:${100 * t / found.height}%;width:${100 * (r - l) / found.width}%;height:${100 * (b - t) / found.height}%`;
      }
      // Every object by itself.
      async function all() {
        const found = await ask({}, 'Alle Objekte werden gesucht. Das dauert etwa eine halbe Minute …');
        if (!found) return;
        if (!found.masks.length) return say('Im Foto ist kein einzelnes Objekt zu erkennen.');
        const image = await picture(photo.url);
        many = [];
        for (const mask of masks(found)) many.push({ canvas: await cutOut(image, mask), on: true });
        one = null;
        over.replaceChildren();
        view.classList.remove('picked');
        list.replaceChildren(...many.map((o) => {
          const b = el('button', { class: 'object on', onclick: () => { if (busy || batch) return; o.on = !o.on; b.classList.toggle('on', o.on); paint(); } }, el('img', { src: o.canvas.toDataURL(), alt: '' }));
          return b;
        }));
        say('Aus jedem markierten Objekt wird ein eigenes Modell. Tippe ab, was nicht gebraucht wird.');
        paint();
      }
      async function take() {
        busy = true; paint();
        try {
          const cut = await uploadCut(one, base + '-objekt.png');
          staged = staged.map((s) => s === photo ? cut : s);
          close();
          paintStaged();
        } catch (err) { busy = false; paint(); say(err.message); }
      }
      async function takeAll() {
        if (busy) return;
        // A retry resumes at the first unacknowledged object.
        batch ||= { wanted: many.filter((o) => o.on), index: 0, quality, send: MAG.messageSender() };
        busy = true;
        list.inert = true;
        paint();
        try {
          const { wanted } = batch;
          while (batch.index < wanted.length) {
            const index = batch.index, o = wanted[index];
            say('Objekt ' + (index + 1) + ' von ' + wanted.length + ' wird gesendet …');
            batch.cut ||= await uploadCut(o.canvas, base + '-objekt-' + (index + 1) + '.png');
            await batch.send({ text: '', attachments: [batch.cut.att.file], mode: '3d', quality: batch.quality });
            batch.cut = null;
            batch.index++;
          }
          staged = staged.filter((s) => s !== photo);
          mode3d = false;
          close();
          paintStaged();
          MAG.scrollToEnd();
        } catch (err) { busy = false; paint(); say(err.message); }
      }
      paint();
    });
  }

  MAG.on('bots', () => { if (sendBtn) refresh(); });
  const deliver = MAG.messageSender();
  async function send() {
    if (sending || sendBtn.disabled) return;
    sending = true;
    refresh();
    try {
      if (MAG.dictation?.active()) await MAG.dictation.finish();
      if (uploading || failed.length) return;
      const draft = input.value, text = draft.trim();
      const body = { text, attachments: staged.map((s) => s.att.file) };
      if (mode3d) Object.assign(body, { mode: '3d', quality, text: '' });
      else if (modeImage) Object.assign(body, { mode: 'image', shape, attachments: [] });
      else if (modeVideo) Object.assign(body, { mode: 'video', attachments: staged.filter((s) => s.att.kind === 'image').slice(0, 1).map((s) => s.att.file),
        seconds: videoPick.seconds, use: videoPick.use });
      await deliver(body);
      // A slow request must never erase the next draft or unrelated uploads.
      if (body.mode !== '3d' && draft === input.value) {
        input.value = '';
        try { sessionStorage.removeItem('mag-draft'); } catch {}
        if (coarse) input.blur();
      }
      if (body.mode === 'image') modeImage = false;
      if (body.mode === 'video') modeVideo = false;
      if (body.mode === '3d') mode3d = false;
      staged = staged.filter((s) => !body.attachments.includes(s.att.file));
      resize();
      MAG.scrollToEnd();
    } catch (err) {
      MAG.toast(err.message, true);
    } finally {
      sending = false;
      paintStaged();
    }
  }

  // Something shared to MAG from the system's share menu (sw.js keeps it in
  // Cache Storage 'mag-share'): its files go through addFiles like any upload
  // (64 MB, /api/upload with the owner's token), its words and link become the
  // message text, and it is sent as a normal message. When Chris was already
  // writing something, or a file did not arrive, it waits in the composer.
  function sharedText(meta) {
    const text = String(meta.text || '').trim(), url = String(meta.url || '').trim(), title = String(meta.title || '').trim();
    const lines = [];
    if (title && !text.includes(title) && title !== url) lines.push(title);
    if (text) lines.push(text);
    if (url && !text.includes(url)) lines.push(url);
    return lines.join('\n');
  }
  async function takeShare() {
    const params = new URLSearchParams(location.search), id = params.get('share');
    if (!id) return;
    params.delete('share');
    const rest = params.toString();
    history.replaceState(history.state, '', location.pathname + (rest ? '?' + rest : '') + location.hash);
    const lost = () => MAG.toast('Das Geteilte kam nicht an – bitte noch einmal teilen.', true);
    if (id === 'lost' || !/^[a-z0-9]{1,12}-[a-z0-9]{1,12}$/.test(id) || !window.caches) return lost();
    let cache, meta;
    try { cache = await caches.open('mag-share'); meta = await (await cache.match('/share-inbox/' + id))?.json(); } catch {}
    if (!meta) return lost();
    const files = [];
    for (const f of meta.files || []) {
      const res = await cache.match(f.key);
      if (res) files.push(new File([await res.blob()], f.name || 'datei', { type: f.type || '' }));
      else failed.push({ file: null, why: (f.name || 'Eine Datei') + ' kam beim Teilen nicht an.', again: () => pick('', false) });
    }
    // Picked up: nothing of it stays, nor a share older than a day that no page took.
    for (const req of await cache.keys()) {
      const key = new URL(req.url).pathname.split('/')[2] || '', born = parseInt(key.split('-')[0], 36);
      if (key === id || !(Date.now() - born < 864e5)) await cache.delete(req);
    }
    const waiting = !!(input.value.trim() || staged.length || failed.length);
    mode3d = modeImage = modeVideo = false;
    const text = sharedText(meta);
    if (text) input.value = input.value.trim() ? input.value.trimEnd() + '\n' + text : text;
    try { sessionStorage.setItem('mag-draft', input.value); } catch {}
    resize();
    paintStaged();
    await addFiles(files);
    if (waiting || failed.length || sendBtn.disabled) { MAG.toast('Das Geteilte liegt im Eingabefeld bereit.'); return; }
    await send();
  }
  MAG.takeShare = takeShare;

  document.addEventListener('DOMContentLoaded', () => {
    input = $('#input'); sendBtn = $('#send'); stagedBox = $('#staged');
    input.value = sessionStorage.getItem('mag-draft') || '';
    input.addEventListener('input', () => { resize(); refresh(); sessionStorage.setItem('mag-draft', input.value); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !coarse) { e.preventDefault(); send(); }
    });
    input.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) { e.preventDefault(); addFiles(files); }
    });
    sendBtn.addEventListener('click', () => {
      if (!stops) { sentAt = Date.now(); return send(); }
      if (Date.now() - sentAt > 800) MAG.api('POST', '/api/stop', { bot: MAG.selectedBot }).catch((err) => MAG.toast(err.message, true));
    });
    $('#attach').addEventListener('click', (e) => MAG.menu(e.currentTarget, [
      // An empty accept makes Android offer Files only. The gallery needs image types,
      // and no callback, so several photos can be chosen. A file stays every type.
      { icon: 'image', label: 'Galerie', run: () => pick('image/png,image/jpeg,image/webp', false) },
      { icon: 'file', label: 'Datei', run: () => pick('', false) },
      { icon: 'camera', label: 'Kamera', run: () => shoot() },
      { icon: 'cube', label: 'Foto zu 3D', run: () => { mode3d = true; modeImage = modeVideo = false; paintStaged(); } },
      { icon: 'image', label: 'Bild erzeugen', run: () => { modeImage = true; mode3d = modeVideo = false; paintStaged(); input.focus(); } },
      { icon: 'play', label: 'Video erzeugen', run: () => { modeVideo = true; mode3d = modeImage = false; paintStaged(); input.focus(); } },
    ]));
    // The keyboard comes and goes, the phone is turned.
    window.addEventListener('resize', resize);
    window.visualViewport?.addEventListener('resize', resize);
    // Files dropped anywhere on the page are attachments, never a navigation.
    window.addEventListener('dragover', (e) => e.preventDefault());
    window.addEventListener('drop', (e) => { e.preventDefault(); if (e.dataTransfer?.files?.length) addFiles([...e.dataTransfer.files]); });
    // The page came back from the phone's camera as a new page: the photo is lost; say so.
    try {
      const opened = +sessionStorage.getItem('mag-camera');
      sessionStorage.removeItem('mag-camera');
      if (opened && Date.now() - opened < 10 * 60 * 1000)
        failed.push({ file: null, cameraRecovery: true, why: 'Die Kamera-App wurde unterbrochen. Falls das Foto gespeichert wurde, wähle es aus der Galerie – sonst nutze die Kamera-Notlösung.', again: () => pick('image/png,image/jpeg,image/webp', false) });
    } catch { /* private mode */ }
    resize();
    paintStaged();
    takeShare();
  });
})();
