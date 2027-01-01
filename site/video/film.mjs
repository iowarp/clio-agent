/**
 * Film a page of the app: the browser's own screencast as frames with their times, a pointer that
 * follows the mouse at a person's pace (also over a plugin's frame), and a clock that shows the
 * real time and says when a stretch of waiting is played fast.
 *
 * `startFilm(page, folder)` writes the frames and `frames.json` into `folder`; `assemble.py` makes
 * the mp4, the captions file and the poster from them. `run.mjs` runs a storyboard with it.
 */
import { mkdirSync, writeFileSync } from 'node:fs';

/** Milliseconds a key: readable while it is typed, and not slow. */
const KEY_MS = 34;

/** Draw the pointer and the clock, which runs since `started`, above everything in the page. */
function drawOverlay(started) {
  const onTop = (element) => {
    element.setAttribute('popover', 'manual');
    Object.assign(element.style, { padding: '0', inset: 'auto', margin: '0', overflow: 'visible' });
    document.documentElement.appendChild(element);
  };
  const dot = document.createElement('div');
  onTop(dot);
  dot.style.cssText +=
    'position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;' +
    'background:rgba(255,196,64,.55);border:2px solid rgba(255,255,255,.95);' +
    'box-shadow:0 0 0 1px rgba(0,0,0,.45);pointer-events:none;' +
    'transition:transform .12s ease,background .12s ease;';
  const clock = document.createElement('div');
  onTop(clock);
  clock.style.cssText +=
    'position:fixed;right:60px;bottom:8px;border-radius:999px;' +
    'font:600 12px/1 ui-monospace,monospace;color:#fff;border:1px solid rgba(255,255,255,.25);' +
    'padding:6px 12px;pointer-events:none;white-space:nowrap;';
  let speed = 1;
  let wait = '';
  const draw = () => {
    const seconds = Math.floor((Date.now() - started) / 1000);
    const time = `real time ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    clock.textContent = speed > 1 ? `${time}   ▶▶ waiting for ${wait}, played ×${speed}` : time;
    clock.style.background = speed > 1 ? 'rgba(180,90,0,.88)' : 'rgba(0,0,0,.72)';
  };
  // A dialog opens in the browser's top layer after these: put them back above it.
  const lift = () => {
    for (const element of [clock, dot]) {
      try {
        element.hidePopover();
      } catch {
        // It was not shown yet.
      }
      element.showPopover();
    }
  };
  window.__film = {
    at(x, y) {
      dot.style.left = `${x}px`;
      dot.style.top = `${y}px`;
    },
    press(on) {
      dot.style.transform = on ? 'scale(1.9)' : '';
      dot.style.background = on ? 'rgba(255,140,40,.8)' : 'rgba(255,196,64,.55)';
    },
    speed(times, what) {
      speed = times;
      wait = what;
      draw();
    },
  };
  draw();
  lift();
  setInterval(draw, 250);
  setInterval(lift, 400);
}

/**
 * Start filming. Prepare the page first: what is done before this is not in the film.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} folder where the frames go; it must be new or empty
 */
export async function startFilm(page, folder) {
  mkdirSync(folder, { recursive: true });
  const started = Date.now();
  await page.evaluate(drawOverlay, started);
  const session = await page.context().newCDPSession(page);
  const record = { stamps: [], fast: [], captions: [], sounds: [], poster: null };
  let count = 0;
  session.on('Page.screencastFrame', (frame) => {
    const name = `f${String(count++).padStart(6, '0')}.jpg`;
    writeFileSync(`${folder}/${name}`, Buffer.from(frame.data, 'base64'));
    record.stamps.push([name, frame.metadata.timestamp]);
    // The last frame may arrive after the page closed.
    session.send('Page.screencastFrameAck', { sessionId: frame.sessionId }).catch(() => {});
  });
  await session.send('Page.startScreencast', { format: 'jpeg', quality: 80, everyNthFrame: 2 });

  const now = () => Date.now() / 1000;
  const size = page.viewportSize();
  let position = { x: size.width / 2, y: size.height / 2 };

  const film = {
    /** Move the pointer there at a person's pace; `pace` is pixels a step. */
    async glide(to, pace = 18) {
      const steps = Math.max(
        10,
        Math.round(Math.hypot(to.x - position.x, to.y - position.y) / pace),
      );
      const from = position;
      for (let step = 1; step <= steps; step++) {
        const x = from.x + ((to.x - from.x) * step) / steps;
        const y = from.y + ((to.y - from.y) * step) / steps;
        await page.mouse.move(x, y);
        await page.evaluate(([left, top]) => window.__film.at(left, top), [x, y]);
      }
      position = to;
    },

    async down() {
      await page.evaluate(() => window.__film.press(true));
      await page.mouse.down();
    },

    async up() {
      await page.mouse.up();
      await page.evaluate(() => void setTimeout(() => window.__film.press(false), 260));
    },

    /** Move the pointer to a thing, rest on it, and click it unless `click` is false. */
    async point(locator, { click = true, rest = 500 } = {}) {
      await locator.scrollIntoViewIfNeeded();
      const box = await locator.boundingBox();
      if (!box) throw new Error(`Nothing to point at: ${locator}`);
      await film.glide({ x: box.x + box.width / 2, y: box.y + box.height / 2 });
      await page.waitForTimeout(rest);
      if (!click) return;
      if (!(await locator.isEnabled())) throw new Error(`It cannot be pressed: ${locator}`);
      await film.down();
      await page.waitForTimeout(90);
      await film.up();
      await page.waitForTimeout(350);
    },

    /** Press at one point, pull to another and let go: a selection or a box. */
    async drag(from, to) {
      await film.glide(from);
      await page.waitForTimeout(250);
      await film.down();
      await film.glide(to, 8);
      await page.waitForTimeout(250);
      await film.up();
      await page.waitForTimeout(400);
    },

    /** Type as a person does, into what has the focus. */
    async type(text) {
      await page.keyboard.type(text, { delay: KEY_MS });
      await page.waitForTimeout(700);
    },

    /** Scroll what is under the pointer, in small even steps. */
    async scroll(pixels, { step = 40, every = 45 } = {}) {
      const steps = Math.ceil(Math.abs(pixels) / step);
      for (let index = 0; index < steps; index++) {
        await page.mouse.wheel(0, pixels / steps);
        await page.waitForTimeout(every);
      }
    },

    /** Go to another address in the same window, such as a file that was just saved. */
    async goto(address) {
      await page.goto(address);
      await page.evaluate(drawOverlay, started);
      await page.evaluate(([x, y]) => window.__film.at(x, y), [position.x, position.y]);
    },

    /** Let a finished screen be read. */
    async rest(seconds) {
      await page.waitForTimeout(seconds * 1000);
    },

    /** The caption from here to the next one. */
    caption(text) {
      record.captions.push({ at: now(), text });
    },

    /** What is on screen now is the poster. */
    poster() {
      record.poster = now();
    },

    /** A stretch where nothing is done but wait: played fast, and the clock says so. */
    async waiting(speed, body, what = 'the model') {
      const from = now();
      await page.evaluate(([times, text]) => window.__film.speed(times, text), [speed, what]);
      try {
        return await body();
      } finally {
        record.fast.push([from, now(), speed]);
        await page.evaluate(() => window.__film.speed(1));
      }
    },

    /**
     * Record the sound of a page: the first video or audio of `frame` that has a sound track.
     * Returns null when there is none, else a handle whose `save(file)` writes a webm.
     */
    async hear(frame, name = 'voice') {
      const at = now();
      const found = await frame.evaluate(() => {
        const streamOf = (media) => media.srcObject ?? media.captureStream();
        const media = [...document.querySelectorAll('video, audio')].find(
          (candidate) => streamOf(candidate).getAudioTracks().length > 0,
        );
        if (!media) return false;
        const recorder = new MediaRecorder(new MediaStream(streamOf(media).getAudioTracks()), {
          mimeType: 'audio/webm;codecs=opus',
        });
        const chunks = [];
        recorder.ondataavailable = (event) => {
          if (event.data.size) chunks.push(event.data);
        };
        recorder.start(1000);
        window.__heard = { recorder, chunks };
        return true;
      });
      if (!found) return null;
      return {
        async save(file) {
          const text = await frame.evaluate(async () => {
            const { recorder, chunks } = window.__heard;
            await new Promise((done) => {
              recorder.onstop = done;
              recorder.stop();
            });
            const blob = new Blob(chunks, { type: 'audio/webm' });
            const bytes = new Uint8Array(await blob.arrayBuffer());
            let binary = '';
            for (let index = 0; index < bytes.length; index += 0x8000)
              binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
            return btoa(binary);
          });
          writeFileSync(file, Buffer.from(text, 'base64'));
          record.sounds.push({ file, at, name });
        },
      };
    },

    /** A sound file the browser plays as its microphone from now on, such as a spoken question. */
    spoke(file, name = 'question') {
      record.sounds.push({ file, at: now(), name });
    },

    async stop() {
      await session.send('Page.stopScreencast');
      await page.waitForTimeout(500);
      writeFileSync(`${folder}/frames.json`, JSON.stringify(record));
    },
  };
  await film.glide({ x: position.x + 1, y: position.y + 1 });
  return film;
}
