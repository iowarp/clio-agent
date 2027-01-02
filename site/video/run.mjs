/**
 * Film a storyboard against a CLIO that is running on this computer.
 *
 *   CLIO_WEB_LINK="$(clio-agent web-link)" node run.mjs storyboards/word-report.mjs OUT_DIR
 *     [--workspace DIR] [--conversation PATH] [--set name=value]... [--approve-workspace] [--watch]
 *
 * It makes a workspace on DIR (default OUT_DIR/workspace) with the storyboard's input files and a
 * conversation in it, lets the storyboard prepare what is there before the film, puts the app in the
 * state every film starts from, runs the storyboard and writes OUT_DIR/frames. Then `python assemble.py OUT_DIR/frames OUT_DIR/NAME.mp4` makes the film.
 * --conversation films in one that is there, by its address path ("/workspaces/…/sessions/…"), and
 * prepares nothing.
 * --approve-workspace says yes, before the film and in a conversation of its own, where CLIO asks
 * whether programs may run in the new workspace. --watch shows the browser.
 */
import { copyFileSync, existsSync, mkdirSync, readdirSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { chromium } from '@playwright/test';
import { startFilm } from './film.mjs';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    workspace: { type: 'string' },
    conversation: { type: 'string' },
    set: { type: 'string', multiple: true, default: [] },
    'approve-workspace': { type: 'boolean', default: false },
    watch: { type: 'boolean', default: false },
  },
});
const [storyboardFile, outFolder] = positionals;
const link = process.env.CLIO_WEB_LINK;
if (!storyboardFile || !outFolder || !link)
  throw new Error('Give CLIO_WEB_LINK, a storyboard and a folder; the top of run.mjs shows how.');
const out = resolve(outFolder);
const frames = join(out, 'frames');
if (existsSync(frames)) throw new Error(`${frames} is there already: a take is never overwritten.`);
const { default: storyboard } = await import(pathToFileURL(resolve(storyboardFile)).href);
const origin = new URL(link).origin;

const browser = await chromium.launch({ headless: !values.watch });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    colorScheme: 'dark',
    acceptDownloads: true,
  });
  const page = await context.newPage();
  await page.goto(link);
  const composer = page.locator('textarea, [contenteditable="true"]').first();
  await composer.waitFor({ timeout: 120_000 });

  /** Ask CLIO's service as the signed-in page does. */
  const api = (method, path, body) =>
    page.evaluate(
      async ([verb, address, data]) => {
        const name = Object.keys(sessionStorage).find((key) => key.startsWith('clio.access-key:'));
        const answer = await fetch(address, {
          method: verb,
          headers: {
            authorization: `Bearer ${sessionStorage.getItem(name)}`,
            'content-type': 'application/json',
          },
          body: data && JSON.stringify(data),
        });
        if (!answer.ok) throw new Error(`${verb} ${address}: ${answer.status} ${await answer.text()}`);
        return answer.json();
      },
      [method, path, body],
    );

  const button = (name) => page.getByRole('button', { name, exact: typeof name === 'string' });
  /** Until the conversation's turn is over; `asked` runs when CLIO asks for an approval. */
  const settled = async (conversation, asked, minutes = 20) => {
    const session = conversation.split('/').at(-1);
    const until = Date.now() + minutes * 60_000;
    const working = async () => (await api('GET', `/v1/sessions/${session}`)).status !== 'idle';
    // A turn is not yet working in the moment after it was sent.
    for (let tries = 0; tries < 10 && !(await working()); tries++) await page.waitForTimeout(300);
    while (await working()) {
      if (Date.now() > until) throw new Error(`No answer within ${minutes} minutes.`);
      if (await button('Approve').count()) await asked();
      await page.waitForTimeout(700);
    }
  };

  /** Off camera: send a request in `conversation` and wait until it is answered. */
  const ask = async (conversation, text, asked) => {
    await page.goto(`${origin}${conversation}`);
    await composer.click({ timeout: 120_000 });
    await page.keyboard.type(text);
    await button('Send').click();
    await settled(conversation, asked);
  };
  const unexpected = () => {
    throw new Error('CLIO asks something the storyboard does not expect. Answer it off camera.');
  };

  let path = values.conversation;
  if (!path) {
    const folder = resolve(values.workspace ?? join(out, 'workspace'));
    mkdirSync(folder, { recursive: true });
    if (readdirSync(folder).length) throw new Error(`${folder} is not empty: give a new folder.`);
    const inputs = join(dirname(fileURLToPath(import.meta.url)), 'storyboards', 'inputs');
    for (const file of storyboard.files)
      copyFileSync(resolve(inputs, file), join(folder, basename(file)));
    const workspace = await api('POST', '/v1/workspaces', {
      name: storyboard.workspace,
      root_path: folder,
      metadata: {},
    });
    const conversation = async () => {
      const made = { workspace_id: workspace.id, title: '', approval_mode: 'bypass' };
      const { id } = await api('POST', '/v1/sessions', made);
      return `/workspaces/${workspace.id}/sessions/${id}`;
    };
    if (values['approve-workspace']) {
      const first = await conversation();
      await ask(first, 'Reply with the word ready.', () => button('Approve').click());
    }
    path = await conversation();
    if (storyboard.before) await ask(path, storyboard.before, unexpected);
  }
  await page.goto(`${origin}${path}`);
  await composer.waitFor({ timeout: 120_000 });
  // The state every film starts from: no notice on top, the left bar folded.
  const notice = page.getByRole('button', { name: 'Dismiss notice' });
  await page.waitForTimeout(3000);
  if (await notice.count()) await notice.first().click();
  await page.locator('button[data-sidebar="trigger"]').first().click();
  await page.waitForTimeout(1500);
  // Notifications of earlier work (a memory made from the last conversation) arrive in the first
  // seconds and would lie over the film: wait for them and close each.
  const notification = page.getByRole('button', { name: 'Close notification' });
  for (let quiet = 0; quiet < 6; ) {
    if (await notification.count()) {
      await notification.first().click().catch(() => {});
      quiet = 0;
    } else quiet += 1;
    await page.waitForTimeout(500);
  }

  const film = await startFilm(page, frames);
  /** The toolbar of the file that is open beside the conversation. */
  const viewer = page.locator('[data-slot="frame-bar"]').filter({ visible: true }).last();
  /** What a person could press when a take ended: the file's toolbar, an open menu, the page. */
  const onScreen = async () => {
    const names = (within, roles) =>
      within
        .locator(roles.map((role) => `${role}:visible`).join(','))
        .evaluateAll((found) =>
          found.map((one) => (one.getAttribute('aria-label') ?? one.textContent).trim()),
        );
    const lists = [
      ["the open file's toolbar", await names(page.locator('[data-slot="frame-bar"]'), ['button'])],
      ['the open menu', await names(page, ['[role="menuitem"]', '[role="menuitemradio"]'])],
      ['the page', await names(page, ['button'])],
    ];
    return lists
      .filter(([, found]) => found.some(Boolean))
      .map(([where, found]) => `  In ${where}: ${found.filter(Boolean).join(' | ')}`)
      .join('\n');
  };
  const scene = {
    page,
    film,
    button,
    /** What `--set name=value` gave, which the storyboard needs and cannot know. */
    given: Object.fromEntries(
      values.set.map((item) => [item.slice(0, item.indexOf('=')), item.slice(item.indexOf('=') + 1)]),
    ),
    /** Type a request and send it. */
    async say(text) {
      await film.point(composer);
      await film.type(text);
      await film.point(button('Send'));
    },
    /** Wait for the agent, played `speed` times as fast. */
    async answered(speed) {
      await film.waiting(speed, () => settled(path, unexpected));
    },
    /** Wait until a thing is on screen, or end the take with what is missing. */
    async see(locator, missing, seconds = 20) {
      try {
        await locator.first().waitFor({ timeout: seconds * 1000 });
      } catch {
        throw new Error(missing);
      }
      return locator;
    },
    /** Press what makes a file, wait for it, and give the saved file's path. */
    async download(press) {
      const coming = page.waitForEvent('download', { timeout: 180_000 });
      const refused = page.locator('[data-sonner-toast][data-type="error"]').first();
      const told = refused.waitFor({ timeout: 180_000 }).then(async () => {
        throw new Error(`CLIO made no file. It says: ${await refused.innerText()}`);
      });
      // Of the two, one never comes, and a press that fails ends the take before either.
      coming.catch(() => {});
      told.catch(() => {});
      await press();
      const saved = await film.waiting(4, () => Promise.race([coming, told]), 'the file');
      const file = join(out, saved.suggestedFilename());
      await saved.saveAs(file);
      return file;
    },
    /** Show a file of the workspace beside the conversation. */
    async openFile(name) {
      const show = button('Show the workbench');
      if (await show.count()) await film.point(show);
      const row = page.getByText(name, { exact: true }).last();
      if (!(await row.isVisible().catch(() => false))) await film.point(button('Files').last());
      await film.point(row);
    },
    /** Open the newest file card of the conversation whose name ends with `ending`. */
    async openCard(ending) {
      const name = new RegExp(`^Open .*${ending.replaceAll('.', '\\.')}$`);
      await film.point(button(name).last());
    },
    /**
     * Press a control of the open file, as a person finds it: in the file's toolbar or, where a
     * long title or a narrow panel folded it away, in **File actions** (the three dots). `row` is
     * its name in that menu, and `menu` the button of the toolbar whose menu has it otherwise.
     */
    async control(name, { row = name, menu } = {}) {
      // A folded control stays in the page, hidden.
      const shown = viewer
        .locator(`button[aria-label="${menu ?? name}"]`)
        .filter({ visible: true });
      const actions = viewer.getByRole('button', { name: 'File actions', exact: true });
      await scene.see(shown.or(actions), `The open file has no "${menu ?? name}".`);
      const inBar = await shown.isVisible();
      await film.point(inBar ? shown : actions);
      if (inBar && !menu) return;
      const item = page
        .getByRole('menuitem', { name: row })
        .or(page.getByRole('menuitemradio', { name: row }));
      await scene.see(item, `The open file's menu has no "${row}".`);
      await film.rest(1);
      await film.point(item);
    },
    /** The open file's pages: where to point to scroll them. */
    async overDocument() {
      const size = page.viewportSize();
      await film.glide({ x: size.width * 0.73, y: size.height * 0.6 });
    },
  };
  try {
    await storyboard.film(scene);
  } catch (error) {
    await page.screenshot({ path: join(out, 'ended.png') });
    throw new Error(
      `${error.message}\nThis take cannot be used. What was on screen (${join(out, 'ended.png')}):\n${await onScreen()}`,
      { cause: error },
    );
  }
  await film.stop();
  console.log(`conversation: ${path}`);
  console.log(`python assemble.py ${frames} ${join(out, `${storyboard.name}.mp4`)}`);
} finally {
  await browser.close();
}
