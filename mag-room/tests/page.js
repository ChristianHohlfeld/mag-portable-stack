// Clicks through the page of a running room (test_page.py starts one).
//   node page.js <url> [folder for screenshots]
'use strict';
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');
const [url, shots] = process.argv.slice(2);

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
  const errors = [];
  const open = async (width, height = 800) => {
    const page = await browser.newPage({ viewport: { width, height }, serviceWorkers: 'block' });
    page.on('pageerror', (err) => errors.push(String(err)));
    await page.goto(url);
    await page.waitForSelector('.chip.ready');
    return page;
  };
  const shot = (page, name) => (shots ? page.screenshot({ path: shots + '/' + name + '.png' }) : null);
  const sheet = async (page, button) => { await page.click(button); await page.waitForSelector('.sheet .content > *'); };
  const close = (page) => page.click('.sheet [aria-label="Schließen"]');
  const state = (page) => page.evaluate(() => MAG.api('GET', '/api/state?limit=1'));
  try {
    // The header: everything in view and in one row, also on a small phone.
    for (const width of [320, 390, 1280]) {
      const page = await open(width);
      const boxes = await page.$$eval('.chip, #files, #clear, #settings', (all) => all.map((n) => { const r = n.getBoundingClientRect(); return [n.id || 'chip', r.left, r.right, r.top + r.height / 2]; }));
      assert.equal(boxes.length, 4);
      for (const [i, [name, left, right, middle]] of boxes.entries()) {
        assert(left >= 0 && right <= width, width + 'px: ' + name + ' is in view');
        assert(Math.abs(middle - boxes[0][3]) < 3, width + 'px: ' + name + ' is in the one row');
        if (i) assert(left >= boxes[i - 1][2] - 0.5, width + 'px: ' + name + ' overlaps nothing');
      }
      await sheet(page, '#settings');
      const wide = await page.$eval('.sheet .content', (n) => n.scrollWidth - n.clientWidth);
      assert(wide <= 0, width + 'px: the settings do not scroll sideways');
      await shot(page, 'settings-' + width);
      await page.close();
    }

    const page = await open(390);
    await sheet(page, '#settings');
    assert.deepEqual(await page.$$eval('.sheet h3', (all) => all.map((n) => n.textContent)), ['Assistent', 'Rechte', 'Dieses Gerät', 'System']);
    // Every switch saves on the server and shows the saved value when the sheet is opened again.
    const flip = async (label, read) => {
      const before = read(await state(page));
      await page.click(`.switch:has([aria-label="${label}"])`);
      await page.waitForFunction((l) => !document.querySelector(`[aria-label="${l}"]`).disabled, label);
      assert.equal(read(await state(page)), !before, label + ' is saved');
      await close(page);
      await sheet(page, '#settings');
      assert.equal(await page.isChecked(`[aria-label="${label}"]`), !before, label + ' is shown');
      await page.click(`.switch:has([aria-label="${label}"])`);
      await page.waitForFunction((l) => !document.querySelector(`[aria-label="${l}"]`).disabled, label);
      assert.equal(read(await state(page)), before, label + ' is back');
    };
    await flip('Internet', (s) => s.settings.web);
    await flip('Ohne Rückfrage arbeiten', (s) => s.settings.assist.auto);
    await flip('An', (s) => s.bots[0].enabled);
    // Words: the instructions; a save that fails keeps the old value.
    await page.fill('[aria-label="Anweisungen"]', 'Antworte knapp.');
    await page.press('[aria-label="Anweisungen"]', 'Tab');
    await page.waitForFunction(() => MAG.state.bots[0].persona === 'Antworte knapp.');
    await page.fill('[aria-label="Name"]', 'zu viele Worte!');
    await page.press('[aria-label="Name"]', 'Enter');
    await page.waitForSelector('.toast.err');
    assert.equal(await page.inputValue('[aria-label="Name"]'), (await state(page)).bots[0].name);
    // Memories and jobs.
    const fold = async (title) => { await page.click(`.fold > summary:has-text("${title}")`); };
    await fold('Erinnerungen');
    await page.fill('[aria-label="Neue Erinnerung"]', 'Chris trinkt Tee');
    await page.press('[aria-label="Neue Erinnerung"]', 'Enter');
    await page.waitForSelector('.mem:has-text("Chris trinkt Tee")');
    await page.click('.mem [aria-label^="Vergessen"]');
    await page.waitForFunction(() => !document.querySelector('.mem'));
    await fold('Jobs');
    await page.click('summary:has-text("Neuer Job")');
    await page.fill('details[open] > .form [aria-label="Name"]', 'Morgenbriefing');
    await page.fill('details[open] > .form [aria-label="Auftrag"]', 'Fass die Nachrichten zusammen.');
    await shot(page, 'job');
    await page.click('details[open] > .form button:has-text("Anlegen")');
    await page.click('.item summary:has-text("Morgenbriefing")');
    await page.click('.item[open] button:has-text("Pausieren")');
    await page.waitForSelector('.item summary:has-text("pausiert")');
    await page.click('.item summary:has-text("Morgenbriefing")');
    await page.click('.item[open] button:has-text("Löschen")');
    await page.click('.dialog .btn.danger');
    await page.waitForFunction(() => !document.querySelector('.item summary b:not(.more)') || ![...document.querySelectorAll('.item summary')].some((n) => n.textContent.includes('Morgenbriefing')));
    await page.selectOption('[aria-label="Farben"]', 'light');
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    await shot(page, 'settings-light');
    await page.selectOption('[aria-label="Farben"]', 'auto');
    await close(page);
    // The computer, and a chat answer.
    await sheet(page, '.chip');
    assert.deepEqual(await page.$$eval('.vm-tabs button', (all) => all.map((n) => n.textContent)), ['Browser', 'Terminal', 'Dateien', 'Verwalten']);
    await shot(page, 'computer');
    await page.click('.vm-tabs button:has-text("Verwalten")');
    await page.waitForSelector('.vm-view .set:has-text("Zustand") small:has-text("bereit")');
    assert(await page.isVisible('.vm-view button:has-text("Zurücksetzen")'));
    await shot(page, 'computer-care');
    await close(page);
    await page.fill('#input', 'Hallo');
    await page.click('#send');
    await page.waitForSelector('#list strong:has-text("alles läuft")');
    await shot(page, 'chat');
    // While the bot works, the send button stops it (test_page.py answers this one slowly).
    await page.waitForSelector('.chip.ready');
    await page.fill('#input', 'langsam bitte');
    await page.click('#send');
    await page.waitForSelector('#send.stop');
    await page.waitForTimeout(900);
    await page.click('#send.stop');
    await page.waitForSelector('.chip.ready');
    assert.equal(await page.getAttribute('#send', 'aria-label'), 'Senden');
    // A finished video: its text can be changed and suggested, and it goes on from the files, too.
    await page.waitForSelector('.m3 .video-retry');
    await page.click('.m3 .video-retry');
    assert.equal(await page.inputValue('.video-ask textarea'), 'Ein Fuchs läuft. Er sagt: "Kalt!"');
    await page.click('.video-ask button:has-text("Vorschlag")');
    await page.waitForFunction(() => document.querySelector('.video-ask textarea').value.includes('Hopp!'));
    await shot(page, 'video-again');
    await page.click('.video-ask button:has-text("Mein Text")');
    assert.equal(await page.inputValue('.video-ask textarea'), 'Ein Fuchs läuft. Er sagt: "Kalt!"');
    await page.fill('.video-ask textarea', 'Ein Fuchs springt.');
    await page.click('.video-ask button[type="submit"]');
    await page.waitForSelector('.m3 .head b:has-text("Ein Fuchs springt.")');
    await page.waitForSelector('.sheet', { state: 'detached' });   // it closes when it is ordered (the message may be here before the answer)
    await page.waitForFunction(() => document.querySelectorAll('.m3 .video-retry').length === 2);
    await sheet(page, '#files');
    await page.click('.file-tile >> nth=0');
    await page.waitForSelector('.files-acts button:has-text("Fortsetzen")');
    await shot(page, 'file-video');
    await page.click('.files-acts button:has-text("Fortsetzen")');
    await page.waitForSelector('.sheet h2:has-text("Video fortsetzen")');
    await page.click('.video-ask button:has-text("Vorschlag")');
    await page.waitForFunction(() => document.querySelector('.video-ask textarea').value.includes('Hopp!'));
    await shot(page, 'video-continue');
    await page.click('.video-ask button[type="submit"]');
    await page.waitForSelector('.m3 small:has-text("fortgesetzt")');
    // A continued video goes on again, from the chat.
    await page.waitForFunction(() => document.querySelectorAll('.att-pic .go-on').length === 3);
    await page.click('.att-pic .go-on >> nth=2');
    await page.fill('.video-ask textarea', 'Und weiter.');
    await page.click('.video-ask button[type="submit"]');
    await page.waitForSelector('.m3 small:has-text("fortgesetzt, 15 s")');
    // The composer's video has the same suggestion: in one row with the picture's sources, nothing cut off, also on a small phone.
    for (const width of [320, 360, 390, 1280]) {
      const p = await open(width);
      const order = async () => { await p.click('#attach'); await p.click('text="Video erzeugen"'); await p.waitForSelector('.staged.idea'); };
      await order();
      await shot(p, 'composer-video-' + width);
      const row = async (...labels) => {
        const tops = await p.$$eval('.staged.idea .pill:not([hidden]), .staged.idea .seg', (all) => all.map((n) => [n.textContent, Math.round(n.getBoundingClientRect().top + n.offsetHeight / 2), n.scrollWidth - n.clientWidth]));
        assert.deepEqual(tops.map((t) => t[0]), labels);
        // On the narrowest phone "Mein Text" may stand below.
        assert(tops.every((t) => (Math.abs(t[1] - tops[0][1]) < 2 || (width === 320 && labels.length > 3)) && t[2] <= 0), width + 'px: one row ' + JSON.stringify(tops));
      };
      await row('Galerie', 'Kamera', 'Vorschlag');
      await p.fill('#input', 'Er sagt: „Kalt!“');
      await p.click('.staged.idea button:has-text("Vorschlag")');
      await p.waitForFunction(() => document.querySelector('#input').value === 'Die Katze springt. Die Katze sagt: "Hopp!"');
      assert(!(await p.isDisabled('#send')), 'the suggestion can be ordered');
      await shot(p, 'composer-video-idea-' + width);
      await row('Galerie', 'Kamera', 'Vorschlag', 'Mein Text');
      const box = await p.$eval('#staged', (n) => n.scrollWidth - n.clientWidth);
      assert(box <= 0, width + 'px: nothing wider than the composer');
      await p.click('.staged .seg button:has-text("10 s")');   // painted anew: the suggestion's buttons stay as they are
      await p.click('.staged.idea button:has-text("Mein Text")');
      assert.equal(await p.inputValue('#input'), 'Er sagt: "Kalt!"');
      assert(!(await p.isVisible('.staged.idea button:has-text("Mein Text")')));
      // With a picture it stays, and the suggestion is about that picture.
      const chooser = p.waitForEvent('filechooser');
      await p.click('.staged.idea button:has-text("Galerie")');
      await (await chooser).setFiles({ name: 'foto.png', mimeType: 'image/png', buffer: PNG });
      await p.waitForSelector('#staged .staged img');
      await row('AnfangFigur', 'Vorschlag');
      const sent = p.waitForRequest('**/api/video/suggest');
      await p.click('.staged.idea button:has-text("Vorschlag")');
      const body = (await sent).postDataJSON();
      assert(body.file && body.seconds === 10 && body.text === 'Er sagt: "Kalt!"', JSON.stringify(body));
      await p.waitForFunction(() => document.querySelector('#input').value.includes('Hopp!'));
      await shot(p, 'composer-video-picture-' + width);
      if (width > 320) await row('AnfangFigur', 'Vorschlag', 'Mein Text');
      await p.close();
    }
    // Above a phone's keyboard: every order in view, its words never cut, the hint and the line of a running suggestion too.
    for (const [width, height] of [[320, 460], [360, 800], [360, 440], [390, 460], [412, 480], [740, 200], [1280, 800]]) {
      const p = await open(width, height), at = width + 'x' + height + ': ';
      const fits = async (what, whole = true) => {
        const m = await p.evaluate(() => {
          const box = (s) => document.querySelector(s).getBoundingClientRect(), field = box('.field'), input = document.querySelector('#input');
          return { top: field.top - box('#top').bottom, bottom: innerHeight - field.bottom, page: document.documentElement.scrollHeight - innerHeight,
            hidden: input.scrollHeight - input.clientHeight, line: input.clientHeight / parseFloat(getComputedStyle(input).lineHeight),
            wide: [...document.querySelectorAll('#staged, #staged *, #input')].filter((n) => n.clientWidth && (n.scrollWidth > n.clientWidth + 1 || n.getBoundingClientRect().right > field.right)).map((n) => n.className || n.tagName) };
        });
        assert(m.top >= 0 && m.bottom >= 0 && m.page <= 0, at + what + ' stays on the page ' + JSON.stringify(m));
        assert.deepEqual(m.wide, [], at + what + ' is not cut at the side');
        assert(!whole || m.hidden <= 0, at + what + ': the whole hint is seen ' + JSON.stringify(m));
        assert(Math.abs(m.line - Math.round(m.line)) < 0.06, at + what + ': whole lines ' + JSON.stringify(m));
      };
      for (const order of ['Foto zu 3D', 'Bild erzeugen', 'Video erzeugen']) {
        await p.click('#attach');
        await p.click(`.menu >> text="${order}"`);
        await p.waitForSelector('.staged.order');
        await fits(order);
        await shot(p, 'phone-' + width + 'x' + height + '-' + order.replace(/ /g, '-'));
      }
      let answer;
      const held = new Promise((done) => { answer = done; });
      await p.route('**/api/video/suggest', async (route) => { await held; await route.continue(); });
      await p.click('.staged.idea button:has-text("Vorschlag")');
      await p.waitForSelector('.staged.idea small:has-text("Schreibt … 1 s")');
      await fits('a running suggestion');
      assert(await p.$eval('.staged.idea small', (n) => n.offsetHeight < 24), at + 'its line is one line');
      await shot(p, 'phone-' + width + 'x' + height + '-suggestion');
      await p.fill('#input', 'Eine Katze springt vom Sofa auf den Tisch. '.repeat(12));
      await fits('a long text', false);
      answer();
      await p.waitForSelector('.staged.idea .back:not([hidden])', { state: 'attached' });
      await fits('the suggestion');
      // The keyboard goes, and comes again.
      await p.click('.staged.idea .back');
      await p.setViewportSize({ width, height: 800 });
      await p.setViewportSize({ width, height });
      await p.waitForTimeout(100);
      await fits('the own text', false);
      await p.close();
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
  console.log('page ok');
}
main().catch((err) => { console.error(err); process.exitCode = 1; });
