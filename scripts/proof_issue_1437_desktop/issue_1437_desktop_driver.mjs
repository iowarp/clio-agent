/**
 * Isolated proof-only Playwright CDP driver for iowarp/clio-agent#1437 on real
 * Windows CLIO Desktop (WebView2 + real Tauri IPC + real ConPTY + real ssh.exe)
 * against a disposable loopback SSH server.
 *
 * No mocked Tauri bridge, no addInitScript IPC stub, no deployments, no saved profiles.
 */

import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const pwCoreTarget = process.env.PLAYWRIGHT_CORE_DIR || 'playwright-core';
const { chromium } = require(pwCoreTarget);

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    if (!key.startsWith('--')) continue;
    out[key.slice(2)] = argv[i + 1];
    i += 1;
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const cdpUrl = args['cdp-url'];
const sshPort = Number(args['ssh-port']);
const eventsFile = args['events-file'];
const outDir = args['out-dir'];
const passToken = args['pass-token'] || 'synth-test-pass-ok';
const mfaStep1 = args['mfa-step1'] || 'synth-mfa-1';
const mfaStep2 = args['mfa-step2'] || 'synth-mfa-2';

if (!cdpUrl || !Number.isInteger(sshPort) || !eventsFile || !outDir) {
  console.error(
    'Usage: node issue_1437_desktop_driver.mjs --cdp-url <url> --ssh-port <port> --events-file <jsonl> --out-dir <dir>',
  );
  process.exit(2);
}

fs.mkdirSync(outDir, { recursive: true });

function assert(condition, message) {
  if (!condition) throw new Error(`Assertion failed: ${message}`);
}

async function waitForDesktopPage(browser, timeoutMs = 45_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    for (const context of browser.contexts()) {
      for (const page of context.pages()) {
        const url = page.url();
        if (url.includes('tauri.localhost') || url.startsWith('tauri://')) {
          const isRealDesktop = await page
            .evaluate(() => Boolean(window.__CLIO_DESKTOP__ && window.__TAURI_INTERNALS__))
            .catch(() => false);
          if (isRealDesktop) return page;
        }
      }
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('Timed out waiting for real CLIO Desktop WebView2 page over CDP');
}

async function answerHostKeyIfPrompted(dialog, screenshotPath) {
  const auth = dialog.locator('[data-slot="ssh-authentication"]');
  await auth.waitFor({ state: 'visible', timeout: 20_000 });
  const heading = (await auth.innerText()).trim();
  if (!/trust this host key/i.test(heading)) {
    return false;
  }
  if (screenshotPath) {
    await dialog.page().screenshot({ path: screenshotPath });
  }
  const input = auth.locator('input');
  await input.fill('yes');
  await auth.getByRole('button', { name: 'Continue' }).click();
  // Wait for either the host-key prompt to transition to the next prompt or disappear.
  await auth
    .locator('input[type="password"]')
    .waitFor({ state: 'visible', timeout: 20_000 });
  return true;
}

async function fillLoopbackHost(dialog, user) {
  await dialog.locator('#ssh-host-address').fill('127.0.0.1');
  await dialog.locator('#ssh-host-port').fill(String(sshPort));
  await dialog.locator('#ssh-host-user').fill(user);
}

async function run() {
  const browser = await chromium.connectOverCDP(cdpUrl);
  const consoleErrors = [];
  const pageErrors = [];
  const observations = {
    cdpUrl,
    sshPort,
    desktopRuntime: null,
    scenarios: {},
    serverEventsSummary: null,
    failureDiagnostics: null,
  };

  let activePage = null;
  try {
    const page = await waitForDesktopPage(browser);
    activePage = page;
    page.on('console', (msg) => {
      if (msg.type() === 'error' || msg.type() === 'warning') {
        consoleErrors.push(`${msg.type()}: ${msg.text()}`);
      }
    });
    page.on('pageerror', (err) => {
      pageErrors.push(String(err));
    });
    observations.desktopRuntime = await page.evaluate(() => ({
      url: window.location.href,
      hasTauriInternals: Boolean(window.__TAURI_INTERNALS__),
      hasDesktopMarker: Boolean(window.__CLIO_DESKTOP__),
      version: window.__CLIO_DESKTOP__?.version ?? null,
    }));

    // Wait for Desktop's first-launch runtime unpack + managed local backend auto-connect to settle on a workspace route.
    await page.waitForURL(/\/workspaces\//, { timeout: 240_000 });
    const initialWorkspaceUrl = page.url();
    observations.initialWorkspaceUrl = initialWorkspaceUrl;

    // ------------------------------------------------------------------
    // Scenario 1: ConnectionPage -> Deploy CLIO -> Remote host -> Add SSH host
    // ------------------------------------------------------------------
    const connectUrl = new URL('/?intent=connect', page.url()).href;
    await page.goto(connectUrl, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /Deploy CLIO/i }).click();

    const deployDialog = page.getByRole('dialog', { name: /Deploy CLIO/i });
    await deployDialog.waitFor({ state: 'visible', timeout: 15_000 });
    // Click the visible Remote host card label (RadioGroupItem itself is sr-only inside label[for="deploy-clio-ssh"]).
    const remoteHostLabel = deployDialog.locator('label[for="deploy-clio-ssh"]');
    await remoteHostLabel.click();
    assert(
      await deployDialog.getByRole('radio', { name: /Remote host/i }).isChecked(),
      'Clicking Remote host card label did not check deploy-clio-ssh radio',
    );
    await deployDialog.getByRole('button', { name: /Add SSH host/i }).click();

    const hostDialog = page.getByRole('dialog', { name: /Add an SSH host/i });
    await hostDialog.waitFor({ state: 'visible', timeout: 15_000 });

    const nestedFormsDeploy = await hostDialog.locator('form form').count();
    assert(nestedFormsDeploy === 0, `Expected 0 nested forms in SshHostDialog, saw ${nestedFormsDeploy}`);

    // Non-invasive diagnostic listener for Tauri clio:ssh-transport-data / state events.
    await page.evaluate(async () => {
      const internals = window.__TAURI_INTERNALS__;
      window.__clioSshEvents = [];
      window.__clioSshData = [];
      if (!internals || typeof internals.invoke !== 'function' || typeof internals.transformCallback !== 'function') {
        window.__clioSshEvents.push({ note: 'no_tauri_internals' });
        return;
      }
      try {
        const stateCb = internals.transformCallback((ev) => {
          if (window.__clioSshEvents.length < 60) {
            window.__clioSshEvents.push({ t: Date.now(), payload: ev?.payload ?? ev });
          }
        });
        await internals.invoke('plugin:event|listen', {
          event: 'clio:ssh-transport-state',
          target: { kind: 'Any' },
          handler: stateCb,
        });
        const dataCb = internals.transformCallback((ev) => {
          if (window.__clioSshData.length < 60) {
            window.__clioSshData.push({ t: Date.now(), payload: ev?.payload ?? ev });
          }
        });
        await internals.invoke('plugin:event|listen', {
          event: 'clio:ssh-transport-data',
          target: { kind: 'Any' },
          handler: dataCb,
        });
      } catch (e) {
        window.__clioSshEvents.push({ note: 'listen_error', error: String(e) });
      }
    });

    // 1A: Real OpenSSH host-key confirmation + synthetic password via Continue button
    await fillLoopbackHost(hostDialog, 'synth-pass');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    const hostKeyPrompted = await answerHostKeyIfPrompted(
      hostDialog,
      path.join(outDir, '01a-deploy-ssh-host-key-prompt.png'),
    );

    const auth = hostDialog.locator('[data-slot="ssh-authentication"]');
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await page.screenshot({ path: path.join(outDir, '01b-deploy-ssh-password-prompt.png') });
    await auth.locator('input[type="password"]').fill(passToken);
    await auth.getByRole('button', { name: 'Continue' }).click();

    const successStatus = hostDialog.getByRole('status');
    await successStatus.filter({ hasText: /Reached 127\.0\.0\.1\./i }).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '02-deploy-ssh-continue-success.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly after Continue');
    assert(page.url() === connectUrl, `URL changed after Continue: ${page.url()}`);

    // 1B: Wrong synthetic password via Enter key
    await fillLoopbackHost(hostDialog, 'synth-fail');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await auth.locator('input[type="password"]').fill('synth-wrong-password');
    await auth.locator('input[type="password"]').press('Enter');

    await hostDialog.getByText(/SSH connection failed/i).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '03-deploy-ssh-enter-failure.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly on Enter failure');
    assert(page.url() === connectUrl, `URL changed after Enter failure: ${page.url()}`);

    // 1C: 2-step keyboard-interactive MFA (Continue on step 1, Enter on step 2)
    await fillLoopbackHost(hostDialog, 'synth-mfa');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    await auth.getByText(/Verification/i).waitFor({ timeout: 20_000 });
    await auth.locator('input[aria-label*="step-1"]').waitFor({ timeout: 20_000 });
    await auth.locator('input').fill(mfaStep1);
    await auth.getByRole('button', { name: 'Continue' }).click();

    await auth.locator('input[aria-label*="step-2"]').waitFor({ timeout: 20_000 });
    await auth.locator('input').fill(mfaStep2);
    await auth.locator('input').press('Enter');

    await successStatus.filter({ hasText: /Reached 127\.0\.0\.1\./i }).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '04-deploy-ssh-mfa-success.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly after MFA');
    assert(page.url() === connectUrl, `URL changed after MFA: ${page.url()}`);

    observations.scenarios.connectionPageDeploy = {
      urlAfterAllChecks: page.url(),
      nestedFormsInDialog: nestedFormsDeploy,
      hostKeyPrompted,
      passContinueVerified: true,
      failEnterVerified: true,
      mfaTwoStepVerified: true,
    };

    // Close host + deploy dialogs without saving or deploying.
    await hostDialog.getByRole('button', { name: /^Cancel$/i }).click();
    await deployDialog.getByRole('button', { name: /^Cancel$/i }).click();

    // ------------------------------------------------------------------
    // Scenario 2: Workspace route -> Machines popover -> Connect a machine -> SSH -> Add SSH host
    // ------------------------------------------------------------------
    await page.goto(initialWorkspaceUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/workspaces\//, { timeout: 20_000 });
    const workspaceUrlBefore = page.url();

    const machineTrigger = page
      .getByRole('button', { name: /Machines|Local|This computer|Switch/i })
      .first();
    await machineTrigger.waitFor({ state: 'visible', timeout: 15_000 });
    await machineTrigger.click();

    const machinesPopover = page.locator('[data-slot="machines-popover"]');
    await machinesPopover.waitFor({ state: 'visible', timeout: 10_000 });
    await machinesPopover.getByRole('button', { name: /Connect a machine/i }).click();
    await machinesPopover.getByRole('button', { name: /Add SSH host/i }).click();

    const machineHostDialog = page.getByRole('dialog', { name: /Add an SSH host/i });
    await machineHostDialog.waitFor({ state: 'visible', timeout: 10_000 });
    const nestedFormsMachine = await machineHostDialog.locator('form form').count();
    assert(nestedFormsMachine === 0, `Nested forms in machine dialog: ${nestedFormsMachine}`);

    await fillLoopbackHost(machineHostDialog, 'synth-pass');
    await machineHostDialog.getByRole('button', { name: /Test connection/i }).click();
    const mAuth = machineHostDialog.locator('[data-slot="ssh-authentication"]');
    await mAuth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await mAuth.locator('input[type="password"]').fill(passToken);
    await mAuth.getByRole('button', { name: 'Continue' }).click();

    await machineHostDialog
      .getByRole('status')
      .filter({ hasText: /Reached 127\.0\.0\.1\./i })
      .waitFor({ timeout: 25_000 });
    await page.screenshot({
      path: path.join(outDir, '05-machine-connect-ssh-continue-success.png'),
    });
    assert(
      page.url() === workspaceUrlBefore,
      `Workspace URL changed during Test Connection: ${page.url()}`,
    );
    observations.scenarios.machineConnectDialog = {
      urlBefore: workspaceUrlBefore,
      urlAfter: page.url(),
      nestedFormsCount: nestedFormsMachine,
      passContinueVerified: true,
    };

    // ------------------------------------------------------------------
    // Audit loopback SSH server telemetry: prove real OpenSSH + zero deploy/forward
    // ------------------------------------------------------------------
    const rawLines = fs
      .readFileSync(eventsFile, 'utf8')
      .split(/\r?\n/)
      .filter((line) => line.trim().length > 0)
      .map((line) => JSON.parse(line));

    const execRequests = rawLines.filter((e) => e.event === 'exec_request');
    const stdinAfterReady = rawLines.filter((e) => e.event === 'stdin_after_ready');
    const forwardRequests = rawLines.filter((e) => e.event === 'forward_request');
    const authFailures = rawLines.filter((e) => e.event === 'auth_attempt' && e.accepted === false);

    observations.serverEventsSummary = {
      totalEvents: rawLines.length,
      execRequests: execRequests.length,
      execAllContainedReadyMarker: execRequests.every((e) => e.contains_ready_marker === true),
      stdinAfterReadyCount: stdinAfterReady.length,
      forwardRequestCount: forwardRequests.length,
      authFailureCount: authFailures.length,
    };

    assert(execRequests.length >= 2, `Expected >=2 real SSH exec completions, saw ${execRequests.length}`);
    assert(stdinAfterReady.length === 0, `Unexpected post-ready commands sent: ${stdinAfterReady.length}`);
    assert(forwardRequests.length === 0, `Unexpected SSH forwards requested: ${forwardRequests.length}`);
    assert(authFailures.length >= 1, `Expected >=1 rejected auth attempt, saw ${authFailures.length}`);
  } catch (err) {
    if (activePage) {
      await activePage
        .screenshot({ path: path.join(outDir, '99-failure-state.png') })
        .catch(() => undefined);
      const dialogs = await activePage
        .locator('[role="dialog"]')
        .allInnerTexts()
        .catch(() => []);
      const bodyText = await activePage
        .locator('body')
        .innerText()
        .catch(() => '');
      const sshDiag = await activePage
        .evaluate(() => ({
          sshEvents: window.__clioSshEvents || [],
          sshData: window.__clioSshData || [],
        }))
        .catch(() => ({ sshEvents: [], sshData: [] }));
      observations.failureDiagnostics = {
        error: err instanceof Error ? err.message : String(err),
        url: activePage.url(),
        dialogs,
        bodySnippet: bodyText.slice(0, 2000),
        sshEvents: sshDiag.sshEvents,
        sshData: sshDiag.sshData,
        consoleErrors: consoleErrors.slice(-30),
        pageErrors: pageErrors.slice(-20),
      };
    }
    throw err;
  } finally {
    fs.writeFileSync(
      path.join(outDir, 'observations.json'),
      JSON.stringify(observations, null, 2),
      'utf8',
    );
    await browser.close().catch(() => undefined);
  }
}

run().catch((error) => {
  console.error(error);
  process.exit(1);
});
