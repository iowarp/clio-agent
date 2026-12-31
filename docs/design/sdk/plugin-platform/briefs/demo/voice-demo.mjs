// The storyboard of voice-demo.md as a script. Run it with Node and Playwright against a CLIO that
// is already running; it films with film.mjs and leaves frames for assemble.py.
//
//   CLIO_URL=http://127.0.0.1:5173 WORKSPACE=<workspace id> QUESTIONS=/path/to/wavs \
//   node voice-demo.mjs /path/to/frames
//
// Written in a session that could not receive the face's picture or sound, so everything after
// the card is untested against the real service: expect to adapt names (CLIO designs the tab
// anew each time). Nothing here helps CLIO: it only types what a person would and presses what a
// person would. The person gives the key themselves when CLIO asks (the script waits for that).
import { chromium } from '@playwright/test';
import { startFilm } from './film.mjs';

const [frames] = process.argv.slice(2);
const { CLIO_URL = 'http://127.0.0.1:5173', WORKSPACE, QUESTIONS = '' } = process.env;
const ASK = "I have a key for Anam, the talking-avatar service. I'd like you to have a voice and a face: a tab where a face reads your answers aloud, and where I can talk to you instead of typing. I want it in every conversation of this workspace.";
const question = (n) => (QUESTIONS ? `${QUESTIONS}/question-${n}.wav` : '');

const browser = await chromium.launch({
  headless: false, // a person watches the take, gives the key and hears the rehearsal
  args: [
    '--autoplay-policy=no-user-gesture-required',
    ...(QUESTIONS ? ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', `--use-file-for-fake-audio-capture=${question(1)}%noloop`] : []),
  ],
});
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
const button = (name) => page.getByRole('button', { name });
const composer = () => page.locator('textarea, [contenteditable="true"]').first();
const working = async () => (await button(/^Stop/).count()) > 0;

await page.goto(`${CLIO_URL}/workspaces/${WORKSPACE}/new`, { waitUntil: 'domcontentloaded' });
await composer().waitFor({ timeout: 120_000 });
for (const name of ['Dismiss notice', 'Toggle Sidebar']) if (await button(name).count()) await button(name).first().click().catch(() => {});

const film = await startFilm(page, frames);
const say = async (text) => { await film.point(composer()); await page.keyboard.type(text, { delay: 32 }); await page.waitForTimeout(700); await page.keyboard.press('Enter'); };
const approve = async () => { for (const name of [/^Approve for this conversation$/, /^Allow$/]) if (await button(name).count()) { await film.point(button(name).first()); return true; } return false; };
/** Wait, played fast, until `until` says so; ordinary approvals are given as a person would. */
const wait = (speed, until, seconds = 900) => film.waiting(speed, async () => { for (let i = 0; i < seconds / 1.5; i++) { if (await until()) return true; await approve(); await page.waitForTimeout(1500); } return false; });
/** The plugin's page is a frame inside a frame: the one that has the face. */
const facePage = () => page.frames().find((frame) => frame !== page.mainFrame() && frame.childFrames().length === 0 && frame.url() !== 'about:blank') ?? null;

// Conversation 1: the plain request, and CLIO writes the plugin.
await say(ASK);
if (await button('Show the workbench').count()) await film.point(button('Show the workbench').first());
if (!(await wait(5, async () => (await button(/^Accept$/).count()) > 0))) throw new Error('no card came: read the timeline and report');
await page.waitForTimeout(2500);
for (const text of [/Connects to/, /live audio, video/, /as they are written/, /Use it in/]) { const line = page.getByText(text).first(); if (await line.count()) await film.point(line, { click: false, rest: 2000 }); }
if (await film.point(button(/See its code/).first())) { await page.waitForTimeout(2500); const dialog = page.getByRole('dialog').last(); const box = await dialog.boundingBox(); if (box) { await film.glide({ x: box.x + box.width * 0.65, y: box.y + box.height * 0.55 }); for (let i = 0; i < 9; i++) { await page.mouse.wheel(0, 190); await page.waitForTimeout(520); } } await film.point(dialog.getByRole('button', { name: /Close/i }).first()); }
if (await film.point(button(/Have CLIO review it/).first())) await wait(4, async () => (await page.getByText(/reviewed|review of/i).count()) > 0, 300);
// The person types the key into the card's field now; the script only waits until Accept is pressed.
console.log('Give the key in the card and press Accept yourself (the script films, it does not type the key).');
await wait(1, async () => (await button(/^Accept$/).count()) === 0, 600);
await wait(5, async () => !(await working()));

// Conversation 2: a new conversation of the same workspace; the tab is already there.
await film.point(button(/^New conversation/).first());
await composer().waitFor({ timeout: 60_000 });
const tab = page.getByRole('button', { name: /face|voice|talk/i }).first(); // the tab's name is CLIO's choice
if (await tab.count()) await film.point(tab);
await page.waitForTimeout(3000);
let face = facePage();
if (!face) throw new Error('the tab of the plugin did not open in the new conversation: report it');
await film.point(face.getByRole('button', { name: /^Start/i }).first());
await wait(1, async () => (await face.locator('video').count()) > 0 && (await face.locator('video').first().evaluate((v) => v.readyState >= 2).catch(() => false)), 120);
const voice = await film.hear(face, 'face');
await say('What is in this workspace? Two sentences.');
await wait(1, async () => !(await working()), 180); // never fast: the face is speaking
await page.waitForTimeout(6000);
const talk = face.getByRole('button', { name: /^Talk/i }).first();
if (await talk.count() && question(1)) { film.spoke(question(1)); await film.point(talk); await wait(1, async () => await working(), 60); await wait(1, async () => !(await working()), 180); await page.waitForTimeout(6000); }
const full = face.getByRole('button', { name: /Full view/i }).first();
if (await full.count()) { await film.point(full); await page.waitForTimeout(2500); }
if (await talk.count() && question(2)) console.log('A second spoken question needs the browser restarted with question-2.wav as its microphone, or the owner speaking live: see voice-demo.md.');
await page.waitForTimeout(4000);
if (voice) await voice.save(`${frames}/face.webm`);
const stop = face.getByRole('button', { name: /^Stop/i }).first();
if (await stop.count()) await film.point(stop);
await page.waitForTimeout(2500);
await film.stop();
await browser.close();
console.log(`frames in ${frames}: python assemble.py ${frames} voice-demo.mp4`);
