// Clicks through the computer beside the chat (test_workspace.py starts the room).
//   node workspace.js <url> [folder for screenshots]
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright-core');
const [url, shots] = process.argv.slice(2);
const errors = [];

// The far end of the live link, inside the page: real WebRTC, an echo for a shell, one kind of picture.
function farEnd({ frames }) {
  const original = window.fetch;
  window.commands = []; window.screens = 0;
  window.fetch = async (path, init) => {
    if (String(path).startsWith('/api/screen/')) window.screens++;
    if (!String(path).startsWith('/api/browser-live/offer')) return original(path, init);
    const peer = window.peer = new RTCPeerConnection({ iceServers: [] });
    peer.ondatachannel = ({ channel }) => { channel.onmessage = (e) => window.commands.push(JSON.parse(e.data)); };
    await peer.setRemoteDescription(JSON.parse(init.body));
    const tty = peer.createDataChannel('console'), pictures = peer.createDataChannel('frames');
    tty.onmessage = ({ data }) => {
      const m = JSON.parse(data);
      window.commands.push(m);
      if (m.kind === 'terminal_input') tty.send(JSON.stringify({ kind: 'terminal_output', data: m.data }));
    };
    pictures.onopen = () => {
      if (!frames) return;
      const canvas = document.createElement('canvas');
      let seq = 0;
      canvas.width = 1440; canvas.height = 900;
      setInterval(() => canvas.toBlob(async (blob) => {
        const packet = new Uint8Array(8 + blob.size);
        new DataView(packet.buffer).setUint32(0, ++seq);
        packet[7] = 1;
        packet.set(new Uint8Array(await blob.arrayBuffer()), 8);
        if (pictures.readyState === 'open') pictures.send(packet);
      }, 'image/jpeg'), 200);
    };
    await peer.setLocalDescription(await peer.createAnswer());
    if (peer.iceGatheringState !== 'complete')
      await new Promise((done) => { peer.onicegatheringstatechange = () => { if (peer.iceGatheringState === 'complete') done(); }; });
    return Response.json(peer.localDescription);
  };
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome', args: ['--no-sandbox', '--allow-loopback-in-peer-connection'] });
  const open = async (width, { link, theme = 'light' } = {}) => {
    const page = await browser.newPage({ viewport: { width, height: 800 }, colorScheme: theme, reducedMotion: 'reduce', serviceWorkers: 'block', hasTouch: width < 900 });
    page.on('pageerror', (err) => errors.push(String(err)));
    page.setDefaultTimeout(15000);
    if (link) await page.addInitScript(farEnd, link);
    await page.goto(url);
    await page.waitForSelector('.chip.ready');
    return page;
  };
  const shot = (page, name) => (shots ? page.screenshot({ path: shots + '/' + name + '.png' }) : null);
  const text = (page, selector, wanted) => page.waitForFunction(([s, w]) => document.querySelector(s)?.textContent.includes(w), [selector, wanted]);
  const say = async (page, words) => { await page.waitForSelector('.chip.ready'); await page.fill('#input', 'Bitte ' + words); await page.click('#send'); };
  try {
    // Every width and both themes: the tabs are there and nothing scrolls sideways.
    for (const width of [320, 390, 900, 1280]) for (const theme of ['light', 'dark']) {
      const page = await open(width, { theme });
      if (width < 900) {
        await page.click('#openBots');
        assert(await page.isVisible('#roster button'));
        await page.click('#roster button');
        await page.click('#computer');
      }
      assert.deepEqual(await page.$$eval('.vm-tabs button', (all) => all.map((n) => n.textContent)), ['Browser', 'Terminal', 'Dateien', 'Verwalten']);
      assert(await page.evaluate(() => ['.content', '.machine', '#top', '#app', 'body'].every((s) => { const n = document.querySelector(s); return n.scrollWidth <= n.clientWidth + 1; })), width + ' ' + theme);
      await shot(page, 'computer-' + width + '-' + theme);
      if (width < 900) {
        await page.keyboard.press('Escape');
        assert.equal(await page.evaluate(() => document.querySelector('#app').inert), false);
        assert(!(await page.$('.sheet')));
      } else {
        // Closed stays closed on this device, also after a reload.
        await page.click('#computer');
        assert(await page.isHidden('#desk'));
        await page.reload();
        await page.waitForSelector('.chip.ready');
        assert(await page.isHidden('#desk'), 'closed is remembered');
        await page.click('#computer');
        assert(await page.isVisible('#desk .vm-tabs'));
      }
      await page.close();
    }

    // The live link: picture, touch, keys, wheel and the shell over WebRTC, without a single picture over HTTPS once it is up.
    let page = await open(1280, { link: { frames: true } });
    await text(page, '#desk .live .note', '· live');
    const polled = await page.evaluate(() => window.screens);
    // Two views (the panel and a login card) share one stream, and neither goes dark.
    await page.evaluate(() => { window.extra = MAG.liveView(MAG.selectedBot); document.body.append(window.extra.node); });
    await page.waitForSelector('body > .live canvas:visible');
    await page.waitForTimeout(2600);
    assert.equal(await page.evaluate(() => window.screens), polled, 'no pictures over HTTPS beside the link');
    await page.evaluate(() => { window.extra.stop(); window.extra.node.remove(); });
    const screen = page.locator('#desk canvas.screen');
    await screen.click();
    await screen.press('a');
    await page.mouse.wheel(0, 100);
    await page.keyboard.press('F6');
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('aria-label')), 'Adresse');
    await page.click('#desk [data-key="terminal"]');
    await page.waitForSelector('.xterm');
    await text(page, '#desk .foot', 'Warte auf die Shell');
    await page.click('.xterm');
    await page.keyboard.type('echo');
    // Connected only once the shell itself has answered.
    await text(page, '#desk .foot', 'verbunden');
    await page.waitForFunction(() => window.commands.filter((e) => e.kind === 'terminal_input').map((e) => atob(e.data)).join('') === 'echo');
    const kinds = new Set(await page.evaluate(() => window.commands.map((e) => e.kind)));
    for (const kind of ['subscribe', 'pointer', 'text', 'wheel', 'terminal_open', 'terminal_resize']) assert(kinds.has(kind), kind);
    await page.close();
    // An open link without a picture yet waits; it does not poll the VM's one browser thread.
    page = await open(1280, { link: { frames: false } });
    await text(page, '#desk .live .note', 'warte auf Bild');
    const before = await page.evaluate(() => window.screens);
    await page.waitForTimeout(2500);
    assert.equal(await page.evaluate(() => window.screens), before, 'an open link does not poll');
    await page.close();

    // Without WebRTC: the picture over HTTPS, and the address goes to the VM.
    page = await open(1280);
    const address = page.locator('#desk [aria-label="Adresse"]');
    await address.click();
    await address.fill('example.test');
    const [navigated] = await Promise.all([page.waitForResponse((r) => r.url().endsWith('/navigate')), address.press('Enter')]);
    assert(navigated.ok() && navigated.request().postDataJSON().url === 'https://example.test');
    await page.waitForSelector('#desk canvas.screen:visible');

    // The steps beside the computer; what runs does not disturb what Chris does there.
    await page.evaluate(() => { window.screenNode = document.querySelector('#desk canvas.screen'); });
    await say(page, 'lange');
    await text(page, '.turn .working .result', 'anfang');
    await address.click();
    await address.fill('Entwurf');
    await text(page, '.turn .result', 'mitte');
    assert(await page.evaluate(() => window.screenNode === document.querySelector('#desk canvas.screen')), 'the view stays mounted');
    assert.equal(await address.inputValue(), 'Entwurf');
    assert(await address.evaluate((n) => n === document.activeElement));
    await shot(page, 'steps');
    await page.click('.turn button:has-text("Abbrechen")');
    await text(page, '.turn', 'Abgebrochen');
    await say(page, 'falsch');
    await text(page, '.turn', 'Exit 3');
    await say(page, 'gut');
    await text(page, '.turn', 'gelungen');
    assert(!(await page.textContent('.turn')).includes('Exit'), 'a step that worked says nothing about its exit code');
    // The browser is open beside the chat: the answer does not open it a second time.
    await say(page, 'browser');
    await page.waitForSelector('.task-browser');
    assert.equal(await page.$('.task-browser[open]'), null);
    // An approval stays one card in the chat; the step leads to it.
    await say(page, 'kaufen');
    await page.click('.turn button:has-text("Zur Freigabe")');
    assert(await page.evaluate(() => document.activeElement.matches('.step.asking > summary')));
    await page.click('.step.asking .ask .no');
    await page.waitForFunction(() => !document.querySelector('.step.asking'));

    // Files and care.
    await page.click('[data-key="files"]');
    await page.click('.fx-row:has-text("notiz.txt") .nm');
    await text(page, '.fx-view pre', 'Testinhalt');
    await page.click('.fx-view button');
    await page.click('.fx-row:has-text("notiz.txt") .act');
    const [download] = await Promise.all([page.waitForEvent('download'), page.click('.menu button:has-text("Herunterladen")')]);
    assert.equal(fs.readFileSync(await download.path(), 'utf8'), 'Testinhalt');
    await page.click('.fx-row:has-text("notiz.txt") .act');
    await page.click('.menu button:has-text("Löschen")');
    await page.click('.dialog .danger');
    await page.waitForFunction(() => ![...document.querySelectorAll('.fx-row')].some((n) => n.textContent.includes('notiz.txt')));
    await page.click('[data-key="care"]');
    await page.waitForSelector('.vm-view small:has-text("bereit")');

    // A break in the connection: who reads further up stays at the same message.
    await page.setViewportSize({ width: 1280, height: 420 });
    await page.waitForSelector('.chip.ready');
    await page.hover('#scroll');
    await page.mouse.wheel(0, -700);
    await page.waitForTimeout(400);
    const reading = () => page.evaluate(() => [...document.querySelectorAll('#list > .msg')].map((n) => [n.dataset.id, Math.round(n.getBoundingClientRect().top)]).find(([, top]) => top > 0));
    const place = await reading();
    assert(await page.evaluate(() => { const n = document.querySelector('#scroll'); return n.scrollHeight - n.clientHeight - n.scrollTop > 200; }), 'scrolled up');
    await page.evaluate(() => { document.querySelector('#list > .msg').dataset.old = '1'; MAG.connect(); });
    await page.waitForFunction(() => !document.querySelector('[data-old]'));
    const after = await reading();
    assert(after[0] === place[0] && Math.abs(after[1] - place[1]) <= 2, JSON.stringify([place, after]));
    await page.setViewportSize({ width: 1280, height: 800 });

    // A second bot, on the phone: its own chat and its own computer.
    const phone = await open(390);
    await phone.click('#openBots');
    await phone.click('#addBot');
    await phone.fill('.sheet [aria-label="Name des Bots"]', 'Zwei');
    await shot(phone, 'add-bot');
    await phone.click('.sheet button[type="submit"]');
    await text(phone, '#chips .name', 'Zwei');
    await phone.waitForFunction(() => !MAG.state.messages.size && MAG.state.bot === MAG.selectedBot && MAG.bot(MAG.selectedBot).vm);
    assert(await phone.isVisible('#empty'));
    await phone.waitForSelector('.chip.ready');
    await phone.fill('#input', 'Nur für Zwei');
    await phone.click('#send');
    await text(phone, '#list', 'Fertig.');
    // The desktop shows it in the list and stays in the other chat.
    await page.waitForSelector('#roster button:has-text("Zwei")');
    assert(!(await page.textContent('#list')).includes('Nur für Zwei'));
    await page.click('#roster button:has-text("Zwei")');
    await text(page, '#list', 'Nur für Zwei');
    assert(!(await page.textContent('#list')).includes('Bitte lange'));
    await text(page, '#desk h2', 'Computer · Zwei');
    await shot(page, 'two-bots');
    await page.reload();
    await page.waitForSelector('.chip.ready');
    await text(page, '#list', 'Nur für Zwei');   // the device remembers which chat was open
    await page.click('#roster button >> nth=0');
    await text(page, '#list', 'Bitte lange');
    // A notification's link opens the chat its message is in.
    const theirs = await phone.evaluate(() => [...MAG.state.messages.keys()][0]);
    const linked = await open(1280);
    await linked.goto(url + '?m=' + theirs);
    await text(linked, '#list', 'Nur für Zwei');
    await linked.close();
    // Removed on the phone, with everything; every open page goes back to the other bot.
    await page.click('#roster button:has-text("Zwei")');
    await text(page, '#list', 'Nur für Zwei');
    await phone.click('#computer');
    await phone.click('.sheet [data-key="care"]');
    await phone.click('.sheet button:has-text("Entfernen")');
    await text(phone, '.dialog', 'Zwei entfernen?');
    await shot(phone, 'remove-bot');
    await phone.click('.dialog .danger');
    for (const one of [phone, page]) {
      await one.waitForFunction(() => MAG.state.bots.length === 1);
      await text(one, '#chips .name', 'Gemma');
      await text(one, '#list', 'Bitte lange');
      assert(!(await one.textContent('#list')).includes('Nur für Zwei'));
    }
    await text(page, '#desk h2', 'Computer · Gemma');
    await phone.close();
    await page.click('#desk [data-key="care"]');
    assert.equal(await page.$('.vm-view button:has-text("Entfernen")'), null, 'the last bot stays');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
  console.log('workspace ok');
}
main().catch((err) => { console.error(err); process.exitCode = 1; });
