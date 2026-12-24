/**
 * Proof-only Playwright CDP driver for gact-tui #128 on the real installed Windows
 * CLIO Desktop (WebView2 + Tauri IPC + its managed clio-agent), against a synthetic
 * Git marketplace served by a loopback `git daemon`.
 *
 * The orchestrator launches the same installed Desktop three times with one profile
 * and calls this driver once per step:
 *
 *   --phase pre    refusals (bad branch, unreachable git, unreachable SSH with and
 *                  without a URL password), Cancel and reopen, install pinned, trust,
 *                  details, Reload while pinned, Follow `next`, Reload to its commit
 *   --phase post   after a UI Quit and relaunch: the marketplace, its trust, branch
 *                  and commit survived; one Greek view; then uninstall and a fresh page
 *   --phase agentdel  same second launch, separate from the Marketplace: Greek
 *                  Settings > Agents in the native window at its narrowest; closing
 *                  real toasts keeps Settings open; the localized Delete action, its
 *                  whole confirmation, the busy state and removal of one disposable
 *                  synthetic agent
 *   --phase final  after a second UI Quit and relaunch: the marketplace and the
 *                  synthetic agent stay gone
 *   --phase quit   Ctrl+W, then the close prompt's Quit button (the real UI path)
 *
 * The person's actions go through the UI only. The managed backend's REST API (its
 * URL and bearer from the Desktop's own get_backend command) is read, never written,
 * except to create the agentdel fixture: one disposable synthetic user agent.
 * No mocked Tauri bridge, no init scripts, no saved SSH profiles, no real credentials.
 */

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE_DIR || 'playwright-core');

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    if (!argv[i].startsWith('--')) continue;
    out[argv[i].slice(2)] = argv[i + 1];
    i += 1;
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const phase = args.phase;
const cdpUrl = args['cdp-url'];
const outDir = args['out-dir'];
const repoDir = args['repo-dir'];
const gitPort = Number(args['git-port']);
const stateFile = args['state-file'];
const poFile = args['el-po'];
const name = args.name || 'mkt-git-desktop';
if (!['seed', 'pre', 'post', 'agentdel', 'final', 'quit'].includes(phase) || !outDir || !stateFile || (phase !== 'seed' && !cdpUrl)) {
  console.error(
    'Usage: node issue_128_desktop_driver.mjs --phase seed|pre|post|agentdel|final|quit --cdp-url <url> ' +
      '--out-dir <dir> --state-file <json> [--repo-dir <dir> --git-port <n>] [--el-po <messages.po>]',
  );
  process.exit(2);
}
if (['seed', 'pre'].includes(phase) && !repoDir) {
  console.error(`--phase ${phase} needs --repo-dir`);
  process.exit(2);
}
if (phase === 'pre' && !Number.isInteger(gitPort)) {
  console.error('--phase pre needs --git-port');
  process.exit(2);
}

fs.mkdirSync(outDir, { recursive: true });
const observationsFile = path.join(outDir, 'observations.json');
const observations = fs.existsSync(observationsFile)
  ? JSON.parse(fs.readFileSync(observationsFile, 'utf8'))
  : {};
const observe = (key, value) => {
  observations[`${phase}.${key}`] = value;
  fs.writeFileSync(observationsFile, JSON.stringify(observations, null, 2));
};
const state = fs.existsSync(stateFile) ? JSON.parse(fs.readFileSync(stateFile, 'utf8')) : {};
const saveState = () => fs.writeFileSync(stateFile, JSON.stringify(state, null, 2));

function assert(condition, message) {
  if (!condition) throw new Error(`Assertion failed: ${message}`);
}

async function poll(read, accept, { timeout = 60_000, interval = 500, what = 'condition' } = {}) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    try {
      last = await read();
      if (accept(last)) return last;
    } catch (error) {
      last = String(error);
    }
    await new Promise((r) => setTimeout(r, interval));
  }
  throw new Error(`Timed out waiting for ${what}; last: ${JSON.stringify(last)}`);
}

// ---------------------------------------------------------------- git (synthetic)
const gitEnv = {
  ...process.env,
  GIT_AUTHOR_NAME: 'proof 128',
  GIT_AUTHOR_EMAIL: 'proof@example.invalid',
  GIT_COMMITTER_NAME: 'proof 128',
  GIT_COMMITTER_EMAIL: 'proof@example.invalid',
};
const git = (cwd, ...a) => execFileSync('git', a, { cwd, env: gitEnv, encoding: 'utf8' }).trim();
function write(file, text) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
}
/** Same synthetic marketplace as web/e2e/proof-128.spec.ts. */
function commitMarketplace(dir, version) {
  write(
    path.join(dir, 'ai.iowarp.clio', 'marketplace.json'),
    JSON.stringify({ name, version: '1.0.0', description: `Synthetic Git marketplace ${name}` }),
  );
  write(
    path.join(dir, 'plugins', 'git-probe', 'plugin.json'),
    JSON.stringify({
      $schema: 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json',
      name: 'git-probe',
      version,
      description: `Synthetic Git probe plugin ${version}.`,
    }),
  );
  write(
    path.join(dir, 'plugins', 'git-probe', 'ai.iowarp.clio', 'prompt', 'probe.md'),
    `---\nid: git-probe.domain\nsection: domain\n---\nGIT_PROMPT ${version}.\n`,
  );
  git(dir, 'add', '-A');
  git(dir, 'commit', '-q', '-m', `git-probe ${version}`);
  return git(dir, 'rev-parse', 'HEAD');
}

// ---------------------------------------------------------------- labels
const greek = (() => {
  const table = new Map();
  if (!poFile || !fs.existsSync(poFile)) return table;
  const po = fs.readFileSync(poFile, 'utf8');
  // Entries with a msgctxt (e.g. the "Delete" key name, "Del") are other strings.
  const pattern =
    /^(msgctxt "(?:[^"\\]|\\.)*"\r?\n)?msgid "((?:[^"\\]|\\.)*)"\r?\nmsgstr "((?:[^"\\]|\\.)*)"/gmu;
  for (const m of po.matchAll(pattern)) if (!m[1] && m[3]) table.set(m[2], m[3]);
  return table;
})();
const label = (locale, text, value = '') =>
  (locale === 'el' ? (greek.get(text) ?? text) : text).replace('{name}', value);

// ---------------------------------------------------------------- desktop + backend
async function waitForDesktopPage(browser, timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    for (const context of browser.contexts()) {
      for (const page of context.pages()) {
        const url = page.url();
        if (url.includes('tauri.localhost') || url.startsWith('tauri://')) {
          const real = await page
            .evaluate(() => Boolean(window.__CLIO_DESKTOP__ && window.__TAURI_INTERNALS__))
            .catch(() => false);
          if (real) return page;
        }
      }
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('Timed out waiting for the real CLIO Desktop WebView2 page over CDP');
}

async function backend(page) {
  const handle = await poll(
    () => page.evaluate(() => window.__TAURI_INTERNALS__.invoke('get_backend')),
    (h) => h && typeof h.url === 'string' && h.url.length > 0 && Boolean(h.bearer_token),
    { timeout: 180_000, interval: 1000, what: 'the managed backend handle' },
  );
  return { url: handle.url.replace(/\/$/, ''), token: handle.bearer_token, status: handle.status };
}

async function marketplaces(api) {
  const response = await fetch(`${api.url}/v1/plugins/marketplaces`, {
    headers: { Authorization: `Bearer ${api.token}` },
  });
  assert(response.ok, `GET /v1/plugins/marketplaces answered ${response.status}`);
  return (await response.json()).marketplaces;
}
const find = async (api) => (await marketplaces(api)).find((entry) => entry.name === name);

// ---------------------------------------------------------------- UI helpers
async function shot(page, file) {
  await page.screenshot({ path: path.join(outDir, `${file}.png`) });
}
async function settle(page) {
  await page.evaluate(() =>
    Promise.all(document.getAnimations().map((a) => a.finished.catch(() => undefined))),
  );
}
const openToasts = (page) => page.locator('[data-sonner-toast]:not([data-removed="true"])');
const toasts = (page) => openToasts(page).allInnerTexts();
async function dismissToasts(page, locale) {
  const open = openToasts(page);
  while ((await open.count()) > 0) {
    await open
      .first()
      .getByRole('button', { name: label(locale, 'Close notification') })
      .click();
    await page.waitForTimeout(150);
  }
}

async function openPlugins(page, locale) {
  const target = new URL('/settings/plugins', page.url());
  target.searchParams.set('locale', locale);
  await page.goto(target.href, { waitUntil: 'domcontentloaded' });
  const segment = page.locator('[data-segment-value="marketplaces"]:visible').first();
  const moreTypes = page.getByRole('button', { name: label(locale, 'More types'), exact: true });
  await segment.or(moreTypes).first().waitFor({ state: 'visible', timeout: 90_000 });
  if (await segment.isVisible()) await segment.click();
  else {
    await moreTypes.click();
    await page.getByRole('menuitemradio', { name: label(locale, 'Marketplaces') }).click();
  }
  await page.locator('[data-slot="item-row"]').first().waitFor({ state: 'visible', timeout: 60_000 });
}
const rowFor = (page) =>
  page
    .locator('[data-slot="item-row"]')
    .filter({ has: page.locator('[data-slot="item-row-title"]', { hasText: name }) })
    .first();
const confirmation = (page, button) =>
  page
    .getByRole('dialog')
    .filter({ has: page.getByRole('button', { name: button, exact: true }) })
    .last();
async function openDetails(page) {
  const row = rowFor(page);
  await row.waitFor({ state: 'visible', timeout: 60_000 });
  const trigger = row.locator('[data-slot="item-row-trigger"]');
  await ((await trigger.count()) ? trigger.first() : row).click();
  const pane = page.locator('[data-slot="detail-pane"]').first();
  await pane.waitFor({ state: 'visible', timeout: 30_000 });
  return { row, pane };
}

// ---------------------------------------------------------------- phases
async function phasePre(page, api) {
  const url = `git://127.0.0.1:${gitPort}/${name}`;
  const first = git(repoDir, 'rev-parse', 'HEAD');
  await poll(
    () => git(path.dirname(repoDir), 'ls-remote', url, 'refs/heads/main').split(/\s/)[0],
    (head) => head === first,
    { what: 'the git daemon to serve main' },
  );
  assert(!(await find(api)), `${name} is not installed before the journey`);
  await openPlugins(page, 'en');

  const dialog = page.getByRole('dialog', { name: 'Install a marketplace' });
  const alert = dialog.getByRole('alert');
  const openForm = async () => {
    await page.getByRole('button', { name: 'Add', exact: true }).first().click();
    await dialog.waitFor({ state: 'visible' });
    await settle(page);
  };
  const fill = async ({ source, ref = '', commit = '' }) => {
    await dialog.getByLabel('Source', { exact: true }).fill(source);
    await dialog.getByLabel('Branch or tag').fill(ref);
    await dialog.getByLabel('Pinned commit').fill(commit);
    await dialog.getByLabel('Name', { exact: true }).fill(name);
  };
  // Desktop sends REST through Tauri IPC, which the page cannot observe or hold, so
  // an attempt's outcome is what the person sees: the form closes, or it shows a reason.
  const submit = async () => {
    await dialog.getByRole('button', { name: 'Install', exact: true }).click();
    const closed = await poll(
      async () => {
        if (!(await dialog.isVisible())) return 'closed';
        if ((await alert.count()) > 0 && (await alert.innerText()).trim()) return 'refused';
        return null;
      },
      Boolean,
      { timeout: 120_000, interval: 300, what: 'the install outcome in the form' },
    );
    return { closed: closed === 'closed' };
  };
  const reopenForm = async () => {
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await dialog.waitFor({ state: 'detached', timeout: 15_000 });
    await openForm();
  };

  // Refused sources stay in the form with the service's own reason; nothing installs.
  const sshSecret = 'Proof128SshPassword_4417';
  const refused = [
    { key: 'bad-branch', source: url, ref: 'no-such-branch' },
    { key: 'unreachable-git', source: `git://127.0.0.1:1/${name}` },
    { key: 'unreachable-ssh', source: `ssh://git@127.0.0.1:1/${name}.git`, ssh: true },
    {
      key: 'unreachable-ssh-password',
      source: `ssh://alice:${sshSecret}@127.0.0.1:1/${name}.git`,
      ssh: true,
      secret: sshSecret,
    },
  ];
  const refusals = {};
  await openForm();
  for (const [index, attempt] of refused.entries()) {
    // Each attempt starts from a fresh form, so the reason shown belongs to it alone.
    if (index > 0) await reopenForm();
    assert((await alert.count()) === 0, `${attempt.key} starts without an earlier refusal`);
    await fill(attempt);
    const outcome = await submit();
    assert(!outcome.closed, `${attempt.key} keeps the form open`);
    const text = await alert.innerText();
    const lower = text.toLowerCase();
    // The page cannot see IPC bodies; ask the service itself with the same request.
    const direct = attempt.secret
      ? await rest(api, 'POST', '/v1/plugins/marketplaces', {
          source: attempt.source,
          ...(attempt.ref ? { ref: attempt.ref } : {}),
          name,
        })
      : undefined;
    const record = {
      service_status: direct?.status,
      alert: text,
      // The actual cause from git/ssh, not only its last line.
      cause_shown: attempt.ssh
        ? /ssh:|connect to host|connection refused/.test(lower) &&
          lower.includes('could not read from remote repository')
        : true,
      truncated_to_last_line: /failed:\s*and the repository exists\.?\s*$/i.test(text.trim()),
      secret_in_alert: attempt.secret ? text.includes(attempt.secret) : false,
      secret_in_response: direct ? direct.text.includes(attempt.secret) : false,
    };
    refusals[attempt.key] = record;
    observe('refusals', refusals);
    await shot(page, `pre-1-refused-${attempt.key}`);
    if (direct) assert(direct.status >= 400, `${attempt.key} is refused by the service (${direct.status})`);
    assert(!(await find(api)), `${attempt.key} installs nothing`);
    assert(record.cause_shown, `${attempt.key} shows the SSH cause: ${text}`);
    assert(!record.truncated_to_last_line, `${attempt.key} is not cut to its last line`);
    assert(!record.secret_in_alert && !record.secret_in_response, `${attempt.key} hides the URL password`);
  }

  // Cancel, then Add again: a new form, not the last attempt's refusal.
  await reopenForm();
  const reopened = {
    source: await dialog.getByLabel('Source', { exact: true }).inputValue(),
    alerts: await alert.count(),
  };
  observe('reopened', reopened);
  await shot(page, 'pre-2-reopened');
  assert(reopened.alerts === 0, 'a reopened form shows no earlier refusal');
  assert(reopened.source === '', 'a reopened form starts empty');

  // Install pinned to the first commit on main.
  await fill({ source: url, ref: 'main', commit: first });
  const install = await submit();
  if (!install.closed) {
    await shot(page, 'pre-3-install-refused');
    throw new Error(`install was refused: ${await alert.innerText()}`);
  }
  observe('install.toasts', await toasts(page));
  await shot(page, 'pre-3-installed');
  await dismissToasts(page, 'en');
  const installed = await poll(() => find(api), Boolean, { what: 'the installed marketplace' });
  observe('install.api', installed);
  assert(installed.commit === first && installed.pinned === true, 'installed pinned to the first commit');
  assert(installed.trusted === false, 'a new marketplace is not trusted yet');

  // Trust from the row.
  const row = rowFor(page);
  await row.waitFor({ state: 'visible', timeout: 60_000 });
  assert((await row.innerText()).includes('Not trusted'), 'the row says it is not trusted');
  await row.getByRole('button', { name: `Trust ${name}` }).click();
  const trustDialog = confirmation(page, 'Trust marketplace');
  await trustDialog.waitFor({ state: 'visible' });
  await shot(page, 'pre-4-trust-confirm');
  await trustDialog.getByRole('button', { name: 'Trust marketplace' }).click();
  await poll(() => find(api), (m) => m?.trusted === true, { what: 'trust' });

  // Provenance: source, pinned commit and its plugin.
  const { pane } = await openDetails(page);
  const pinnedText = await poll(
    () => pane.innerText(),
    (t) => t.includes(url) && t.includes('Pinned commit') && t.includes(first.slice(0, 12)) && t.includes('git-probe'),
    { what: 'pinned provenance in the details' },
  );
  observe('pinned.pane', pinnedText);
  await shot(page, 'pre-5-pinned-details');

  // A new commit on main and a branch `next`; Reload keeps the pin.
  const second = commitMarketplace(repoDir, '2.0.0');
  git(repoDir, 'switch', '-q', '-c', 'next');
  const third = commitMarketplace(repoDir, '3.0.0');
  git(repoDir, 'switch', '-q', 'main');
  // Reload's result is read from its notice and the service, below.
  const reload = async () => {
    await pane.getByRole('button', { name: 'Reload', exact: true }).click();
    return 'clicked';
  };
  const pinnedReload = await reload();
  const pinnedToasts = await poll(
    () => toasts(page),
    (list) => list.join('\n').includes(`${name} stays pinned`),
    { what: 'the stays-pinned notice' },
  );
  const afterPinnedReload = await find(api);
  observe('pinned.reload', { status: pinnedReload, toasts: pinnedToasts, api: afterPinnedReload });
  assert(afterPinnedReload.commit === first, 'Reload keeps the pin');
  await shot(page, 'pre-6-reload-stays-pinned');
  await dismissToasts(page, 'en');

  // Follow `next`, then Reload to its commit.
  await pane.getByLabel('Followed branch').fill('next');
  await pane.getByRole('button', { name: 'Follow branch' }).click();
  await poll(() => find(api), (m) => m?.ref === 'next' && m?.pinned === false, { what: 'follow next' });
  observe('follow.toasts', await toasts(page));
  await dismissToasts(page, 'en');
  const followReload = await reload();
  await poll(() => find(api), (m) => m?.commit === third, { what: 'the commit on next' });
  const followText = await poll(
    () => pane.innerText(),
    (t) => t.includes(third.slice(0, 12)) && !t.includes('Pinned commit') && t.includes('next'),
    { timeout: 30_000, what: 'the followed branch in the details' },
  );
  observe('follow.reload', { status: followReload, toasts: await toasts(page), api: await find(api), pane: followText, second });
  await shot(page, 'pre-7-following-next');
  const trustUpdate = pane.getByRole('button', { name: `Trust the update from ${name}` });
  if (await trustUpdate.count()) {
    await trustUpdate.first().click();
    await confirmation(page, 'Trust update').getByRole('button', { name: 'Trust update' }).click();
    await poll(() => trustUpdate.count(), (n) => n === 0, { what: 'the update trust' });
    observe('follow.trusted_update', true);
  }
  await dismissToasts(page, 'en');

  state.url = url;
  state.first = first;
  state.second = second;
  state.third = third;
  state.before_restart = await find(api);
  saveState();
}

async function phasePost(page, api) {
  // What the person set up survives a real Quit and relaunch.
  const entry = await poll(() => find(api), Boolean, { timeout: 120_000, what: 'the marketplace after restart' });
  observe('api', entry);
  assert(entry.trusted === true, 'still trusted after restart');
  assert(entry.ref === 'next' && entry.pinned === false, 'still following next after restart');
  assert(entry.commit === state.third, 'still at the commit on next after restart');
  await openPlugins(page, 'en');
  const { row, pane } = await openDetails(page);
  assert(!(await row.innerText()).includes('Not trusted'), 'the row does not ask for trust again');
  const text = await poll(
    () => pane.innerText(),
    (t) => t.includes(state.url) && t.includes(state.third.slice(0, 12)) && t.includes('next') && !t.includes('Pinned commit'),
    { what: 'provenance after restart' },
  );
  observe('pane', text);
  await shot(page, 'post-1-after-restart');

  // One Greek view of the same details (best effort; the Web proof covers el in full).
  try {
    await openPlugins(page, 'el');
    const greekPane = (await openDetails(page)).pane;
    const greekText = await greekPane.innerText();
    observe('el', {
      followed_branch_label: greekText.includes(label('el', 'Followed branch')),
      reload_label: greekText.includes(label('el', 'Reload')),
      text: greekText,
    });
    await shot(page, 'post-2-after-restart-el');
  } catch (error) {
    observe('el.error', String(error));
  }

  // Uninstall from the details; a fresh page does not bring it back.
  await openPlugins(page, 'en');
  const details = await openDetails(page);
  await details.pane.getByRole('button', { name: 'Uninstall', exact: true }).click();
  const dialog = confirmation(page, 'Uninstall');
  await dialog.waitFor({ state: 'visible' });
  await shot(page, 'post-3-uninstall-confirm');
  await dialog.getByRole('button', { name: 'Uninstall' }).click();
  await poll(() => find(api), (m) => !m, { what: 'removal' });
  await dismissToasts(page, 'en');
  await openPlugins(page, 'en');
  await page.waitForTimeout(1000);
  assert((await rowFor(page).count()) === 0, 'a fresh page does not list the removed marketplace');
  await shot(page, 'post-4-uninstalled-fresh');
  state.removed = true;
  saveState();
}

async function phaseFinal(page, api) {
  await page.waitForTimeout(2000);
  const entry = await find(api);
  observe('api', entry ?? null);
  assert(!entry, 'the removed marketplace stays removed after a second restart');
  await openPlugins(page, 'en');
  await page.waitForTimeout(1000);
  assert((await rowFor(page).count()) === 0, 'the list does not bring it back');
  await shot(page, 'final-1-still-removed');

  // The synthetic agent deleted in Greek stays deleted after a restart.
  if (state.agent_probe?.deleted) {
    const back = (await agentsList(api)).some((agent) => agent.ref === state.agent_probe.ref);
    observe('agent_probe_absent', !back);
    assert(!back, 'the deleted synthetic agent stays deleted after a restart');
    await openAgentSettings(page, 'el');
    await page.waitForTimeout(1000);
    assert(
      (await agentRow(page, state.agent_probe.ref).count()) === 0,
      'Settings > Agents does not bring the synthetic agent back',
    );
    await shot(page, 'final-2-agent-still-deleted-el');
  }
}

// ---------------------------------------------------------------- agentdel (Greek)
/** The synthetic agent; disposable, created in this run's own fresh home. */
const PROBE_AGENT = { id: 'desktop-delete-probe', name: 'Desktop delete probe' };
/** desktop/src-tauri/tauri.conf.json minWidth: no native window is narrower. */
const NATIVE_MIN_WIDTH = 960;

async function rest(api, method, route, body) {
  const response = await fetch(`${api.url}${route}`, {
    method,
    headers: {
      Authorization: `Bearer ${api.token}`,
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await response.text();
  let json = null;
  try {
    json = JSON.parse(text);
  } catch {
    json = null;
  }
  return { status: response.status, ok: response.ok, json, text };
}
async function agentsList(api) {
  const response = await rest(api, 'GET', '/v1/agents');
  assert(response.ok, `GET /v1/agents answered ${response.status}`);
  return response.json?.agents ?? [];
}
const agentRow = (page, ref) => page.locator(`[data-agent-ref="${ref.replace(/"/g, '\\"')}"]`);
async function openAgentSettings(page, locale) {
  const target = new URL('/settings/agents', page.url());
  target.searchParams.set('locale', locale);
  await page.goto(target.href, { waitUntil: 'domcontentloaded' });
  // The section heading renders at every width; the sidebar link becomes a menu when narrow.
  const dialog = page.getByRole('dialog');
  const name = label(locale, 'Agents');
  await dialog
    .getByRole('heading', { name, exact: true })
    .or(dialog.getByRole('link', { name, exact: true }))
    .first()
    .waitFor({ state: 'visible', timeout: 90_000 });
}
const escapeRegExp = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

async function windowMetrics(page) {
  return page.evaluate(() => ({
    window_label: window.__TAURI_INTERNALS__?.metadata?.currentWindow?.label ?? null,
    inner_width: window.innerWidth,
    inner_height: window.innerHeight,
    outer_width: window.outerWidth,
    outer_height: window.outerHeight,
    device_pixel_ratio: window.devicePixelRatio,
    screen_avail_width: window.screen.availWidth,
    screen_avail_height: window.screen.availHeight,
  }));
}
/** The native window's own resize (core:window:allow-set-size), clamped by Tauri's minimum. */
function setNativeSize(page, width, height) {
  return page.evaluate(
    ({ width, height }) =>
      window.__TAURI_INTERNALS__
        .invoke('plugin:window|set_size', {
          label: window.__TAURI_INTERNALS__.metadata?.currentWindow?.label ?? 'main',
          value: { Logical: { width, height } },
        })
        .then(
          () => 'ok',
          (error) => String(error),
        ),
    { width, height },
  );
}

/** Whether the whole question and both buttons are on screen, unclipped and uncovered. */
async function installPageHelpers(page) {
  await page.evaluate(() => {
    if (window.__proof128Measure) return;
    window.__proof128Measure = (group) => {
    const alert = group.querySelector('[role="alert"]');
    const rect = alert.getBoundingClientRect();
    const inside = (r, box, slack = 1) =>
      r.left >= box.left - slack && r.right <= box.right + slack && r.top >= box.top - slack && r.bottom <= box.bottom + slack;
    const viewport = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
    let clippedByAncestor = null;
    for (let node = alert.parentElement; node && node !== document.body; node = node.parentElement) {
      const style = getComputedStyle(node);
      if ([style.overflowX, style.overflowY].some((v) => v !== 'visible') && !inside(rect, node.getBoundingClientRect())) {
        clippedByAncestor = `${node.tagName.toLowerCase()}.${String(node.className).slice(0, 80)}`;
        break;
      }
    }
    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + Math.min(rect.height / 2, 8));
    const lineHeight = parseFloat(getComputedStyle(alert).lineHeight) || rect.height || 1;
    const buttons = [...group.querySelectorAll('button')].map((button) => {
      const r = button.getBoundingClientRect();
      // Disabled buttons take `pointer-events: none`, which hit testing skips; enable them
      // for the measurement only so a real overlay is still detected.
      const inline = button.style.pointerEvents;
      button.style.pointerEvents = 'auto';
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      button.style.pointerEvents = inline;
      return {
        text: button.textContent,
        inside_viewport: inside(r, viewport),
        clipped: button.scrollWidth > button.clientWidth + 1,
        covered: !button.contains(top),
      };
    });
    return {
      viewport_width: window.innerWidth,
      question: alert.textContent,
      question_lines: Math.round(rect.height / lineHeight),
      question_clipped: alert.scrollWidth > alert.clientWidth + 1 || alert.scrollHeight > alert.clientHeight + 1,
      question_inside_viewport: inside(rect, viewport),
      question_covered: !(hit && (hit === alert || alert.contains(hit))),
      clipped_by_ancestor: clippedByAncestor,
      row_overflows: group.scrollWidth > group.clientWidth + 1,
      buttons,
    };
    };
  });
}
async function measureConfirm(confirm) {
  await installPageHelpers(confirm.page());
  return confirm.evaluate((group) => window.__proof128Measure(group));
}
/** Records the first render of the busy button, however brief, with a measurement. */
async function watchBusy(page, { busyLabel, keepLabel }) {
  await installPageHelpers(page);
  await page.evaluate(({ busyLabel, keepLabel }) => {
    window.__proof128BusyObserver?.disconnect();
    window.__proof128Busy = null;
    const name = (b) => (b.getAttribute('aria-label') || b.textContent || '').trim();
    const off = (b) => Boolean(b?.disabled || b?.getAttribute('aria-disabled') === 'true');
    const check = () => {
      if (window.__proof128Busy) return;
      const button = [...document.querySelectorAll('button')].find((b) => name(b) === busyLabel);
      if (!button) return;
      const group = button.closest('[role="group"]');
      const keep = group && [...group.querySelectorAll('button')].find((b) => name(b) === keepLabel);
      window.__proof128Busy = {
        label: button.textContent.trim(),
        disabled: off(button),
        keep_disabled: keep ? off(keep) : null,
        confirm: group ? window.__proof128Measure(group) : null,
      };
      window.__proof128BusyObserver.disconnect();
    };
    window.__proof128BusyObserver = new MutationObserver(check);
    window.__proof128BusyObserver.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
    });
  }, { busyLabel, keepLabel });
}
function assertWholeConfirm(m, question, where) {
  assert(m.question === question, `${where}: the question reads "${question}" (got "${m.question}")`);
  assert(!m.question_clipped, `${where}: the whole question is visible`);
  assert(m.question_inside_viewport, `${where}: the question is inside the window`);
  assert(!m.question_covered, `${where}: nothing covers the question`);
  assert(!m.clipped_by_ancestor, `${where}: no container clips the question (${m.clipped_by_ancestor})`);
  assert(!m.row_overflows, `${where}: the confirmation fits its row`);
  for (const b of m.buttons) {
    assert(b.inside_viewport && !b.clipped && !b.covered, `${where}: "${b.text}" is whole and reachable`);
  }
}

async function phaseAgentDelete(page, api) {
  const verdict = { locale: false, native_narrow: false, reasons: [] };
  const finish = (result) => {
    observe('verdict', { ...verdict, result });
    state.agent_delete_verdict = result;
    saveState();
  };
  if (greek.size === 0) {
    verdict.reasons.push('no Greek catalog (--el-po) was available');
    return finish('unverified');
  }

  // Fixture: one disposable synthetic user agent, extending an installed one.
  const before = await agentsList(api);
  assert(!before.some((agent) => agent.ref?.includes(PROBE_AGENT.id)), 'no earlier synthetic agent');
  const base = before.find((agent) => agent.kind !== 'user');
  assert(base, 'an installed agent to extend');
  const created = await rest(api, 'POST', '/v1/agents/user', {
    id: PROBE_AGENT.id,
    extends: base.ref,
    name: PROBE_AGENT.name,
    create_only: true,
  });
  assert(created.ok && created.json?.ref, `creating the synthetic agent answered ${created.status}: ${created.text}`);
  const ref = created.json.ref;
  const probeName = created.json.name || PROBE_AGENT.name;
  state.agent_probe = { ref, name: probeName, extends: base.ref, deleted: false };
  saveState();
  observe('fixture', state.agent_probe);

  // Greek Settings > Agents, established from what the window renders.
  const settings = page.getByRole('dialog').first();
  const deleteName = label('el', 'Delete {name}', probeName);
  const deleteButton = page.getByRole('button', { name: deleteName, exact: true }).first();
  let localeState;
  try {
    await openAgentSettings(page, 'el');
    await deleteButton.waitFor({ state: 'attached', timeout: 60_000 });
    localeState = {
      // `?locale=el` renders Greek and sets <html lang> without changing the stored choice.
      html_lang: await page.evaluate(() => document.documentElement.lang),
      stored: await page.evaluate(() => window.localStorage.getItem('clio.locale.v1')),
      agents_link: label('el', 'Agents'),
      delete_accessible_name: deleteName,
      english_name_absent:
        (await page.getByRole('button', { name: `Delete ${probeName}`, exact: true }).count()) === 0,
    };
  } catch (error) {
    localeState = { error: String(error) };
  }
  observe('locale', localeState);
  verdict.locale =
    !localeState.error &&
    localeState.html_lang === 'el' &&
    localeState.english_name_absent &&
    deleteName !== `Delete ${probeName}`;
  if (!verdict.locale) {
    verdict.reasons.push('Greek Settings > Agents could not be established');
    await shot(page, 'agentdel-0-locale-unverified');
    return finish('unverified');
  }

  // The native window at its narrowest: ask for a phone width; Tauri holds its minimum.
  const wide = await windowMetrics(page);
  const setSize = await setNativeSize(page, 390, 700);
  const narrow = await poll(
    () => windowMetrics(page),
    (m) => m.inner_width <= NATIVE_MIN_WIDTH + 40,
    { timeout: 15_000, what: 'the native window at its narrowest' },
  ).catch(() => windowMetrics(page));
  await settle(page);
  verdict.native_narrow = setSize === 'ok' && narrow.inner_width <= NATIVE_MIN_WIDTH + 40;
  observe('window', {
    before: wide,
    requested: { width: 390, height: 700 },
    set_size: setSize,
    after: narrow,
    configured_min_width: NATIVE_MIN_WIDTH,
    // set_size is not bound by minWidth; a person dragging the edge stops at the minimum.
    phone_width_reached_natively: narrow.inner_width <= 400,
  });
  if (!verdict.native_narrow) verdict.reasons.push(`the native window stayed ${narrow.inner_width}px wide`);

  // Closing an actual toast answers the toast only: Settings stays open where it was.
  const closed = [];
  const closeToast = async (source) => {
    const toast = openToasts(page).first();
    const text = (await toast.innerText()).trim();
    await toast.getByRole('button', { name: label('el', 'Close notification') }).click();
    await poll(() => openToasts(page).count(), (n) => n === 0 || closed.length > 5, {
      timeout: 10_000,
      what: 'the toast to close',
    }).catch(() => undefined);
    await page.waitForTimeout(400);
    const after = {
      source,
      text,
      settings_open: await settings.isVisible(),
      path: new URL(page.url()).pathname,
      row_attached: (await agentRow(page, ref).count()) > 0,
    };
    closed.push(after);
    observe('toasts_closed', closed);
    assert(after.settings_open, `closing "${text}" keeps Settings open`);
    assert(after.path.startsWith('/settings/agents'), `closing a toast stays on Settings > Agents (${after.path})`);
    assert(after.row_attached, 'the synthetic agent row is still listed');
  };
  for (let i = 0; i < 5 && (await openToasts(page).count()) > 0; i += 1) await closeToast('already shown');
  // One toast raised from this row: More actions > Copy reference.
  const more = page
    .getByRole('button', { name: label('el', 'More actions for {name}', probeName), exact: true })
    .first();
  await more.focus();
  await page.keyboard.press('Enter');
  const copy = page
    .getByRole('menuitem', { name: new RegExp(`^${escapeRegExp(label('el', 'Copy reference'))}`) })
    .first();
  await copy.waitFor({ state: 'visible', timeout: 10_000 });
  await copy.click();
  await openToasts(page).first().waitFor({ state: 'visible', timeout: 15_000 });
  await settle(page);
  await shot(page, 'agentdel-1-toast-el-narrow');
  await closeToast('copy reference');
  assert(closed.length >= 1, 'at least one actual toast was closed');
  await shot(page, 'agentdel-2-toast-closed-settings-open-el-narrow');

  // The localized Delete action, then its whole confirmation.
  const question = label('el', 'Delete {name}?', probeName);
  const confirm = page.getByRole('group', { name: question, exact: true });
  const ask = async () => {
    if (await confirm.isVisible().catch(() => false)) return;
    await deleteButton.focus();
    await page.keyboard.press('Enter');
    await confirm.waitFor({ state: 'visible', timeout: 10_000 });
  };
  observe('delete_action', {
    accessible_name: deleteName,
    aria_label: await deleteButton.getAttribute('aria-label'),
  });
  await ask();
  await confirm.evaluate((node) => node.scrollIntoView({ block: 'center' }));
  await settle(page);
  const action = confirm.getByRole('button', { name: label('el', 'Delete'), exact: true });
  const keep = confirm.getByRole('button', { name: label('el', 'Keep'), exact: true });
  assert((await action.count()) === 1 && (await keep.count()) === 1, 'Greek Keep and Delete in the confirmation');
  const native = await measureConfirm(confirm);
  observe('confirm_native', native);
  await shot(page, 'agentdel-3-confirm-el-narrow');
  assertWholeConfirm(native, question, `native ${native.viewport_width}px`);

  // Supplementary only: phone width by CDP emulation inside the same WebView2.
  const cdp = await page.context().newCDPSession(page);
  try {
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 0, mobile: false });
    await settle(page);
    await page.waitForTimeout(500);
    await ask();
    await confirm.evaluate((node) => node.scrollIntoView({ block: 'center' }));
    await settle(page);
    const emulated = await measureConfirm(confirm);
    observe('confirm_emulated_390', { note: 'CDP device-metrics emulation, not a native window width', ...emulated });
    await shot(page, 'agentdel-4-confirm-el-emulated-390');
  } catch (error) {
    observe('confirm_emulated_390', { error: String(error) });
  } finally {
    await cdp.send('Emulation.clearDeviceMetricsOverride').catch(() => undefined);
    await cdp.detach().catch(() => undefined);
    await settle(page);
    await page.waitForTimeout(500);
  }

  // Delete. Desktop's request goes through IPC and cannot be held from the page, so an
  // observer records the busy state when it renders, and a screenshot follows if it lasts.
  await ask();
  const busyLabel = label('el', 'Deleting…');
  await watchBusy(page, { busyLabel, keepLabel: label('el', 'Keep') });
  await action.click();
  const busyButton = confirm.getByRole('button', { name: busyLabel, exact: true });
  const busyShot = await busyButton
    .waitFor({ state: 'visible', timeout: 2_000 })
    .then(() => shot(page, 'agentdel-5-deleting-busy-el-narrow').then(() => true))
    .catch(() => false);
  const busy = await poll(() => page.evaluate(() => window.__proof128Busy), Boolean, {
    timeout: 30_000,
    interval: 100,
    what: 'the Greek busy state to render',
  }).catch(() => null);
  observe('busy', { ...busy, screenshot: busyShot });
  assert(busy, `the busy label "${busyLabel}" rendered while deleting`);
  assert(busy.disabled && busy.keep_disabled, 'both buttons wait while deleting');
  assert(busy.confirm, 'the busy state stays inside its confirmation');
  assertWholeConfirm(busy.confirm, question, 'while deleting');

  // The intended removal: only the synthetic agent, gone from the list and the service.
  await confirm.waitFor({ state: 'detached', timeout: 30_000 });
  await poll(() => agentsList(api), (list) => !list.some((agent) => agent.ref === ref), {
    what: 'the synthetic agent to be removed',
  });
  const after = await agentsList(api);
  const untouched = before.every((agent) => after.some((other) => other.ref === agent.ref));
  observe('removal', { removed: ref, others_untouched: untouched, settings_open: await settings.isVisible() });
  assert(untouched, 'only the synthetic agent was removed');
  assert((await agentRow(page, ref).count()) === 0, 'its row is gone');
  await openAgentSettings(page, 'el');
  await page.waitForTimeout(1000);
  assert((await agentRow(page, ref).count()) === 0, 'a fresh Settings > Agents does not bring it back');
  await shot(page, 'agentdel-6-removed-el-narrow');
  state.agent_probe.deleted = true;
  saveState();

  observe('restore_window', await setNativeSize(page, 1280, 800));
  finish(verdict.locale && verdict.native_narrow ? 'verified' : 'unverified');
}

async function phaseQuit(page) {
  // Leave Settings so the window's own shortcut reaches the lifecycle handler.
  await page.goto(new URL('/', page.url()).href, { waitUntil: 'domcontentloaded' });
  await page.waitForURL(/\/workspaces\//, { timeout: 60_000 }).catch(() => undefined);
  await page.locator('body').click({ position: { x: 5, y: 5 } }).catch(() => undefined);
  await page.keyboard.press('Control+w');
  const prompt = page.getByRole('alertdialog').filter({ hasText: /Keep .+ running\?/ });
  await prompt.waitFor({ state: 'visible', timeout: 15_000 });
  await shot(page, `quit-${state.quits ?? 0}-prompt`);
  const quit = prompt.getByRole('button', { name: /^Quit\b/ });
  const quitLabel = await quit.innerText();
  state.quits = (state.quits ?? 0) + 1;
  state.quit_label = quitLabel;
  saveState();
  observe(`quit-${state.quits}`, { label: quitLabel, at: new Date().toISOString() });
  // The window and its WebView go away; a dropped CDP connection is the expected end.
  await quit.click({ noWaitAfter: true }).catch(() => undefined);
}

async function run() {
  if (phase === 'seed') {
    fs.mkdirSync(repoDir, { recursive: true });
    git(repoDir, 'init', '-q', '-b', 'main');
    state.seeded = commitMarketplace(repoDir, '1.0.0');
    saveState();
    observe('first', state.seeded);
    return;
  }
  const browser = await chromium.connectOverCDP(cdpUrl);
  try {
    const page = await waitForDesktopPage(browser);
    // The real window size; no viewport emulation.
    observe('desktop', await page.evaluate(() => ({
      url: window.location.href,
      version: window.__CLIO_DESKTOP__?.version ?? null,
      width: window.innerWidth,
      height: window.innerHeight,
    })));
    if (phase === 'quit') return await phaseQuit(page);
    // A fresh launch lands in a workspace; a phase that follows another in the same
    // window starts wherever that phase left it.
    if (!/\/(workspaces|settings)\//.test(new URL(page.url()).pathname + '/')) {
      await page.waitForURL(/\/workspaces\//, { timeout: 180_000 });
    }
    const api = await backend(page);
    observe('backend', { url: api.url, status: api.status });
    if (phase === 'pre') await phasePre(page, api);
    else if (phase === 'post') await phasePost(page, api);
    else if (phase === 'agentdel') await phaseAgentDelete(page, api);
    else await phaseFinal(page, api);
    observe('result', 'passed');
  } catch (error) {
    observe('result', 'failed');
    observe('error', String(error?.stack ?? error));
    for (const context of browser.contexts()) {
      for (const p of context.pages()) await shot(p, `${phase}-failure`).catch(() => undefined);
    }
    throw error;
  } finally {
    await browser.close().catch(() => undefined);
  }
}

run().catch((error) => {
  console.error(error);
  process.exit(1);
});
