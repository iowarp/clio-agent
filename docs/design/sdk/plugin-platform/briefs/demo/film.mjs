// Films the page through the browser's own screencast (smooth, real timing), draws a pointer
// that follows the mouse (also over a plugin's frame), shows the real time elapsed, and says
// on screen when a stretch of waiting is played fast.
import { mkdirSync, writeFileSync } from 'node:fs';
export async function startFilm(page, dir) {
  mkdirSync(dir, { recursive: true });
  await page.evaluate(() => {
    const top = (el) => { el.setAttribute('popover', 'manual'); el.style.padding = '0'; el.style.inset = 'auto'; el.style.overflow = 'visible'; document.documentElement.appendChild(el); };
    const dot = document.createElement('div');
    dot.id = '__pointer';
    dot.style.cssText = 'position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;background:rgba(255,196,64,.55);border:2px solid rgba(255,255,255,.95);box-shadow:0 0 0 1px rgba(0,0,0,.45);pointer-events:none;transition:transform .12s ease,background .12s ease;';
    top(dot);
    const clock = document.createElement('div');
    clock.id = '__clock';
    clock.style.cssText = 'position:fixed;left:50%;bottom:10px;transform:translateX(-50%);font:600 12px/1 ui-monospace,monospace;color:#fff;background:rgba(0,0,0,.72);border:1px solid rgba(255,255,255,.25);border-radius:999px;padding:6px 12px;pointer-events:none;white-space:nowrap;';
    top(clock);
    clock.style.left = '75%'; clock.style.bottom = '8px'; clock.style.top = 'auto'; clock.style.right = 'auto'; clock.style.margin = '0';
    const started = Date.now(); let speed = 1;
    const draw = () => { const s = Math.floor((Date.now() - started) / 1000); clock.textContent = `real time ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` + (speed > 1 ? `   ▶▶ waiting for the model, played ×${speed}` : ''); clock.style.background = speed > 1 ? 'rgba(180,90,0,.88)' : 'rgba(0,0,0,.72)'; };
    setInterval(draw, 250); draw();
    window.__film = { at(x, y) { dot.style.left = x + 'px'; dot.style.top = y + 'px'; }, press(on) { dot.style.transform = on ? 'scale(1.9)' : ''; dot.style.background = on ? 'rgba(255,140,40,.8)' : 'rgba(255,196,64,.55)'; }, speed(n) { speed = n; draw(); } };
    // Dialogs open in the browser's top layer after these: put them back above.
    const lift = () => { for (const el of [clock, dot]) { try { el.hidePopover(); } catch {} try { el.showPopover(); } catch {} } };
    lift(); setInterval(lift, 400);
  });
  const cdp = await page.context().newCDPSession(page);
  const stamps = []; const fast = []; const sounds = []; let n = 0;
  cdp.on('Page.screencastFrame', (f) => {
    const name = `f${String(n++).padStart(6, '0')}.jpg`;
    writeFileSync(`${dir}/${name}`, Buffer.from(f.data, 'base64'));
    stamps.push([name, f.metadata.timestamp]);
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
  });
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 80, everyNthFrame: 2 });
  const now = () => Date.now() / 1000;
  let pos = { x: 720, y: 450 };
  const glide = async (to, pace = 18) => {
    const steps = Math.max(10, Math.round(Math.hypot(to.x - pos.x, to.y - pos.y) / pace));
    for (let i = 1; i <= steps; i++) {
      const x = pos.x + ((to.x - pos.x) * i) / steps, y = pos.y + ((to.y - pos.y) * i) / steps;
      await page.mouse.move(x, y);
      await page.evaluate(([px, py]) => window.__film.at(px, py), [x, y]);
    }
    pos = to;
  };
  await glide({ x: 721, y: 451 });
  const film = {
    glide,
    async down() { await page.evaluate(() => window.__film.press(true)); await page.mouse.down(); },
    async up() { await page.mouse.up(); await page.evaluate(() => setTimeout(() => window.__film.press(false), 260)); },
    // Move the pointer to a thing at a human pace, rest on it, then click.
    async point(locator, { click = true, rest = 500 } = {}) {
      await locator.scrollIntoViewIfNeeded().catch(() => {});
      const box = await locator.boundingBox().catch(() => null);
      if (!box) return false;
      await glide({ x: box.x + box.width / 2, y: box.y + box.height / 2 });
      await page.waitForTimeout(rest);
      if (click) { await film.down(); await page.waitForTimeout(90); await film.up(); await page.waitForTimeout(350); }
      return true;
    },
    // The sound of the page itself: the first <video> or <audio> with a sound track inside a frame
    // (a plugin's page is a nested frame; pass the Playwright Frame). Returns a handle whose
    // save(file) writes a webm and notes when it started on the film's clock.
    async hear(frame, name = 'voice') {
      const at = now();
      const found = await frame.evaluate(() => {
        const media = [...document.querySelectorAll('video, audio')];
        const withSound = media.find((m) => m.srcObject && m.srcObject.getAudioTracks && m.srcObject.getAudioTracks().length)
          || media.find((m) => m.captureStream && m.captureStream().getAudioTracks().length);
        if (!withSound) return false;
        const source = withSound.srcObject || withSound.captureStream();
        const recorder = new MediaRecorder(new MediaStream(source.getAudioTracks()), { mimeType: 'audio/webm;codecs=opus' });
        const chunks = [];
        recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
        recorder.start(1000);
        window.__heard = { recorder, chunks };
        return true;
      });
      if (!found) return null;
      return {
        async save(file) {
          const text = await frame.evaluate(async () => {
            const { recorder, chunks } = window.__heard;
            await new Promise((done) => { recorder.onstop = done; recorder.stop(); });
            const bytes = new Uint8Array(await new Blob(chunks, { type: 'audio/webm' }).arrayBuffer());
            let out = ''; for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
            return btoa(out);
          });
          writeFileSync(file, Buffer.from(text, 'base64'));
          sounds.push({ file, at, name });
        },
      };
    },
    // A sound that was played to the browser as its microphone (a recorded question): where it starts.
    spoke(file, name = 'question') { sounds.push({ file, at: now(), name }); },
    // A stretch where nothing is done but wait: played fast, and the screen says so.
    async waiting(speed, body) {
      const from = now(); await page.evaluate((n) => window.__film.speed(n), speed);
      try { return await body(); } finally { fast.push([from, now(), speed]); await page.evaluate(() => window.__film.speed(1)).catch(() => {}); }
    },
    async stop() {
      await cdp.send('Page.stopScreencast').catch(() => {});
      await page.waitForTimeout(500);
      writeFileSync(`${dir}/frames.json`, JSON.stringify({ stamps, fast, sounds }));
    },
  };
  return film;
}
