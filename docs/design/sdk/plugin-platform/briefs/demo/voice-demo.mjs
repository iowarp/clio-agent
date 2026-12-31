// The storyboard of voice-demo.md as a script. Run it with Node and Playwright against a CLIO that
// is already running; it films with film.mjs and leaves frames for assemble.py.
//
//   CLIO_URL=http://127.0.0.1:5173 WORKSPACE=<workspace id> node voice-demo.mjs /path/to/frames
//
//   HEADLESS=1        film in a hidden browser (a window a person resizes crops the film)
//   KEY_WAIT=240      seconds the film rests on the card's key field for the person
//   QUESTIONS=/dir    question-1.wav, question-2.wav: recorded questions, played as the microphone
//   FAST=6            how fast waiting for the model is played
//
// It ran on Windows against the real service on 2026-12-31. The names of CLIO's own controls are
// the app's; the controls of the tab are CLIO's design each time, so they are found by their
// words, and what is not found is said in run-log.jsonl. Nothing here helps CLIO: it only types
// what a person would and presses what a person would. The person gives the key themselves.
import { appendFileSync, copyFileSync, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { chromium } from '@playwright/test';
import { startFilm } from './film.mjs';

const [frames] = process.argv.slice(2);
const { CLIO_URL = 'http://127.0.0.1:5173', WORKSPACE, QUESTIONS = '' } = process.env;
const FAST = Number(process.env.FAST ?? 6);
const KEY_WAIT = Number(process.env.KEY_WAIT ?? 240);
const ASK = "I have a key for Anam, the talking-avatar service. I'd like you to have a voice and a face: a tab where a face reads your answers aloud, and where I can talk to you instead of typing. I want it in every conversation of this workspace.";
const TYPED = ['What is in this workspace? Two sentences.', 'What do the field notes say? Two sentences.', 'And what does the table hold? Two sentences.'];
const question = (n) => `${QUESTIONS}/question-${n}.wav`;
const spoken = Boolean(QUESTIONS) && existsSync(question(1));
const MIC = `${frames}/microphone.wav`;
mkdirSync(frames, { recursive: true });
if (spoken) copyFileSync(question(1), MIC);

const t0 = Date.now();
const log = (what, more = {}) => { const line = { s: Math.round((Date.now() - t0) / 100) / 10, what, ...more }; appendFileSync(`${frames}/run-log.jsonl`, JSON.stringify(line) + '\n'); console.log(`[${line.s}s] ${what}`, Object.keys(more).length ? JSON.stringify(more).slice(0, 300) : ''); };

const browser = await chromium.launch({
  channel: 'chrome',
  headless: process.env.HEADLESS === '1',
  args: ['--autoplay-policy=no-user-gesture-required', ...(spoken ? ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', `--use-file-for-fake-audio-capture=${MIC}%noloop`] : [])],
});
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
let shots = 0;
const shot = async (name) => { const file = `${frames}/shot-${String(++shots).padStart(2, '0')}-${name}.png`; await page.screenshot({ path: file }).catch(() => {}); return file; };
const button = (name) => page.getByRole('button', { name, exact: true });
const seen = async (locator) => (await locator.count()) > 0 && (await locator.first().isVisible().catch(() => false));
const composer = () => page.getByRole('combobox', { name: /^Ask / }).first();
const working = async () => (await seen(button('Stop'))) || (await seen(button('Steer')));
const card = () => page.locator('[data-interaction-kind="permission"][data-question="plugin"]').last();
const canvas = () => page.getByRole('complementary', { name: 'Workspace canvas' });
const strip = () => page.getByRole('toolbar', { name: 'Workbench lists', exact: true });
const lists = () => strip().getByRole('button').evaluateAll((all) => all.map((one) => one.getAttribute('aria-label') || one.innerText.trim())).catch(() => []);

await page.goto(`${CLIO_URL}/workspaces/${WORKSPACE}/new`, { waitUntil: 'domcontentloaded' });
await composer().waitFor({ timeout: 120_000 });
// No banner, no notices, the left bar folded.
for (let i = 0; i < 200 && (await page.getByText('Setting up CLIO').count()); i++) await page.waitForTimeout(1500);
for (const name of ['Close notification', 'Dismiss notice', 'Continue without protection', 'Toggle Sidebar']) if (await seen(button(name))) await button(name).first().click().catch(() => {});
await page.waitForTimeout(1200);
page.setDefaultTimeout(4000); // a control that is gone is reported, not waited for

const film = await startFilm(page, frames);
let voice = null;
const say = async (text) => { await film.point(composer()); await page.keyboard.type(text, { delay: 32 }); await page.waitForTimeout(700); await page.keyboard.press('Enter'); log('typed and sent', { text }); };
/** One question of CLIO's that a person would answer with yes, pressed with the pointer on it. */
const answerAsk = async () => {
  const asking = page.locator('[data-interaction-kind="permission"]');
  const asked = (await asking.count()) ? (await asking.last().innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 300) : '';
  const press = async (locator, name) => { await film.point(locator.first(), { rest: 900 }); log('pressed', { name, asked }); await page.waitForTimeout(500); return true; };
  if (await seen(button('Allow these web search sources'))) return press(button('Allow these web search sources'), 'Allow these web search sources');
  if (await seen(button('More ways to approve'))) {
    await film.point(button('More ways to approve').first(), { rest: 400 });
    await page.waitForTimeout(500);
    const item = page.getByRole('menuitem', { name: 'Approve for this conversation', exact: true });
    if (await seen(item)) return press(item, 'Approve for this conversation');
    await page.keyboard.press('Escape');
  }
  for (const name of ['Approve once', 'Approve', 'Allow']) if (await seen(button(name))) return press(button(name), name);
  return false;
};
/** Wait, played at `speed`, until `until` says so. Ordinary questions are answered as a person would. */
const wait = (speed, until, seconds = 900, asks = true) => film.waiting(speed, async () => {
  for (const end = Date.now() + seconds * 1000; Date.now() < end; ) { if (await until()) return true; if (!(asks && (await answerAsk()))) await page.waitForTimeout(1200); }
  return false;
});
const quiet = async () => { if (await working()) return false; await page.waitForTimeout(1500); return !(await working()); };
/** The plugin's own page: the innermost frame of its tab. */
const facePage = () => page.frames().find((frame) => frame.parentFrame() && frame.parentFrame() !== page.mainFrame() && frame.url() !== 'about:blank') ?? null;
/** A control by its words: in the plugin's page, else among those CLIO draws above it. */
const control = async (face, words, above) => {
  for (const found of [face.getByRole('button', { name: words }).first(), ...(above ? [canvas().getByRole('button', { name: above }).first()] : [])]) if (await found.count() && await found.isVisible().catch(() => false)) return found;
  return null;
};
/** Point at a control of the page where it is now: a page that animates never holds still. */
const pointIn = async (locator, rest = 700) => { const box = await locator.boundingBox().catch(() => null); if (!box) return false; await film.glide({ x: box.x + box.width / 2, y: box.y + box.height / 2 }); await page.waitForTimeout(rest); await film.down(); await page.waitForTimeout(90); await film.up(); await page.waitForTimeout(350); return true; };
const live = (face) => face.locator('video, audio').evaluateAll((all) => all.some((media) => media.srcObject && media.readyState >= 2)).catch(() => false);
/** Until the face has spoken and been silent for a while. Never played fast. */
const untilSpoken = async (face, seconds = 90) => {
  await face.evaluate(() => { if (window.__level) return; const media = [...document.querySelectorAll('video, audio')].find((one) => one.srcObject && one.srcObject.getAudioTracks().length); if (!media) return; const context = new AudioContext(); const analyser = context.createAnalyser(); context.createMediaStreamSource(new MediaStream(media.srcObject.getAudioTracks())).connect(analyser); const data = new Float32Array(analyser.fftSize); window.__level = { last: 0, loud: 0 }; setInterval(() => { analyser.getFloatTimeDomainData(data); let sum = 0; for (const value of data) sum += value * value; if (Math.sqrt(sum / data.length) > 0.004) { window.__level.last = Date.now(); window.__level.loud += 1; } }, 100); }).catch(() => {});
  const before = await face.evaluate(() => window.__level?.loud ?? 0).catch(() => 0);
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await page.waitForTimeout(400)) {
    const level = await face.evaluate(() => (window.__level ? { loud: window.__level.loud, silent: Date.now() - window.__level.last } : null)).catch(() => null);
    if (level && level.loud > before + 5 && level.silent > 2500 && !(await working())) return 'spoken';
  }
  return 'not heard';
};

try {
  // Conversation 1: the plain request, and CLIO writes the plugin.
  await say(ASK);
  if (await seen(button('Show the workbench'))) await film.point(button('Show the workbench').first());
  const before = await lists();
  let idle = 0;
  const came = await wait(FAST, async () => {
    if (await seen(card().getByRole('button', { name: 'Accept', exact: true }))) return true;
    idle = (await working()) || (await page.locator('[data-interaction-kind]').count()) ? 0 : idle + 1;
    return idle >= 25; // the turn is over, with nothing asked and no card: nothing more comes
  }, 1800);
  if (!came || idle >= 25) throw new Error('no card came: read the timeline and report');
  await page.waitForTimeout(2500);
  writeFileSync(`${frames}/card.txt`, await card().innerText().catch(() => ''));
  log('the card', { picture: await shot('card') });
  for (const text of [/Connects to/, /live audio, video/, /as they are written/, /send what you say/, /a tab beside the conversation/, /Your own access/, /Use it in/]) { const line = card().getByText(text).first(); if (await line.count()) await film.point(line, { click: false, rest: 1700 }); }
  if (await film.point(card().getByRole('button', { name: /See its code/ }).first())) {
    await page.waitForTimeout(2500);
    const dialog = page.getByRole('dialog').last();
    const box = await dialog.boundingBox().catch(() => null);
    if (box) { await film.glide({ x: box.x + box.width * 0.65, y: box.y + box.height * 0.55 }); for (let i = 0; i < 9; i++) { await page.mouse.wheel(0, 190); await page.waitForTimeout(520); } }
    if (!(await film.point(dialog.getByRole('button', { name: 'Close', exact: true }).first()))) await page.keyboard.press('Escape');
  }
  if (await film.point(card().getByRole('button', { name: 'Have CLIO review it', exact: true }).first())) {
    const words = page.locator('section[aria-label="Review"][data-slot="plugin-review-words"]');
    await wait(4, async () => (await words.count()) > 0 && (await page.getByText(/is reading its code/).count()) === 0, 300, false);
    await words.first().scrollIntoViewIfNeeded().catch(() => {});
    await page.waitForTimeout(3500);
  }
  // The person types the key into the card's field now. The film shows the card; the field hides it.
  if (await seen(card().getByRole('button', { name: 'Show the field', exact: true }))) await film.point(card().getByRole('button', { name: 'Show the field', exact: true }).first());
  const field = card().locator('[data-slot="plugin-key"] input').first();
  if (await field.count()) {
    await film.point(field, { rest: 300 });
    console.log('\n>>> Type the key into the field of the card. Do not press Enter: the film presses Accept. <<<\n');
    const length = () => field.evaluate((input) => input.value.length).catch(() => 0);
    const given = await wait(1, async () => { const typed = await length(); if (!typed) return false; await page.waitForTimeout(3000); return (await length()) === typed; }, KEY_WAIT, false);
    log(given ? 'the key is in the field' : 'NO KEY WAS GIVEN AT THE CARD: it is accepted without one', { picture: await shot('key') });
  } else log('THE CARD HAS NO KEY FIELD', { picture: await shot('no-key-field') });
  await film.point(card().getByRole('button', { name: 'Accept', exact: true }).first(), { rest: 900 });
  await page.waitForTimeout(3000);
  for (let turn = 0; turn < 4; turn++) { await wait(FAST, quiet); if (!(await seen(card().getByRole('button', { name: 'Accept', exact: true })))) break; log('A SECOND CARD', { picture: await shot('second-card') }); await film.point(card().getByRole('button', { name: 'Accept', exact: true }).first(), { rest: 1500 }); }
  writeFileSync(`${frames}/session-1.txt`, page.url().split('/').pop());
  await page.waitForTimeout(3000);

  // Conversation 2: a new conversation of the same workspace; the tab is already there.
  await film.point(button('New conversation').first(), { click: false, rest: 900 }); // the folded bar opens under the pointer
  await film.point(button('New conversation').first());
  await page.waitForURL(/\/new$/, { timeout: 30_000 }).catch(() => log('THE NEW CONVERSATION DID NOT OPEN'));
  await composer().waitFor({ timeout: 60_000 });
  if (await seen(button('Show the workbench'))) await film.point(button('Show the workbench').first());
  const now = await lists();
  const tab = now.find((name) => now.filter((one) => one === name).length > before.filter((one) => one === name).length);
  if (tab && !facePage()) await film.point(strip().getByRole('button', { name: tab, exact: true }).last());
  await page.waitForTimeout(3000);
  log('the tab in the new conversation', { tab, picture: await shot('tab'), says: (await canvas().innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 200) });
  let asked = 0;
  let face = facePage();
  if (!face) { // a tab whose plugin reads the conversation itself starts with the first message
    await say(TYPED[asked++]);
    await wait(3, async () => /\/sessions\//.test(page.url()) && (await quiet()), 240);
    for (let i = 0; i < 20 && !(face = facePage()); i++) await page.waitForTimeout(1000);
  }
  if (!face) throw new Error('the tab of the plugin did not open in the new conversation: report it');
  // The face: a plugin may start it by itself with the first answer, or have a control for it.
  const start = (await live(face)) ? null : await control(face, /start|begin|connect|wake|turn on|call/i);
  if (start) { await pointIn(start, 800); log('the start control was pressed'); }
  const up = async () => { if (await live(face)) return true; face = facePage() ?? face; return false; };
  if (!(await wait(1, up, start ? 90 : 5))) {
    await say(TYPED[asked++]); // nothing to press: it comes with an answer to read
    await wait(1, async () => /\/sessions\//.test(page.url()) && (await up()), 120);
  }
  if (!(await live(face))) throw new Error('the face did not come: report what the tab says, with its picture');
  voice = await film.hear(face, 'face');
  log('the face is live', { recorded: Boolean(voice), picture: await shot('face') });
  await say(TYPED[asked++] ?? TYPED[2]);
  log('answer read aloud', { how: await untilSpoken(face) });
  // A spoken question, when CLIO has dictation and a recording was given; else a typed one.
  const speak = async (n) => {
    const talk = await control(face, /^(talk|speak|listen|hold to talk)/i);
    if (!talk || !spoken) return false;
    copyFileSync(question(existsSync(question(n)) ? n : 1), MIC);
    await pointIn(talk);
    film.spoke(MIC, `question ${n}`);
    await wait(1, async () => (await canvas().getByRole('group', { name: /is listening/ }).count()) === 0, 40);
    log('answer read aloud', { spoken: n, how: await untilSpoken(face) });
    return true;
  };
  await speak(1);
  // The full view, and one more exchange there.
  const full = await control(face, /full|whole|expand|larger|cover/i, /^(larger|full view|whole view|cover the conversation|expand)$/i);
  if (full) await pointIn(full); else if (await seen(button('Maximize canvas'))) await film.point(button('Maximize canvas').first());
  await page.waitForTimeout(2500);
  if (!(await speak(2)) && (await canvas().getAttribute('data-maximized').catch(() => null)) !== 'true') { await say(TYPED[2]); log('answer read aloud', { how: await untilSpoken(face) }); }
  await page.waitForTimeout(1500);
  if (voice) { await voice.save(`${frames}/face.webm`); voice = null; }
  const stop = await control(face, /^(turn off|end|stop(?! reading| speaking)|disconnect|hang up)/i);
  if (stop) await pointIn(stop); else log('NO STOP CONTROL: the session ends when the page closes');
  if ((await canvas().getAttribute('data-maximized').catch(() => null)) === 'true') await page.keyboard.press('Escape');
  writeFileSync(`${frames}/session-2.txt`, page.url().split('/').pop());
  await page.waitForTimeout(3500);
} catch (error) {
  log('THE RUN STOPPED', { error: String(error).slice(0, 400), picture: await shot('stopped') });
  process.exitCode = 1;
}
if (voice) await voice.save(`${frames}/face.webm`).catch(() => {});
await film.stop();
await browser.close();
console.log(`frames in ${frames}: python assemble.py ${frames} voice-demo.mp4`);
