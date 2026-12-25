/**
 * Isolated before/after Playwright CDP driver for Windows Desktop #1437 ConPTY fix.
 * Drives real WebView2 + real Tauri IPC + real ConPTY + real Windows OpenSSH (ssh.EXE)
 * against the disposable loopback SSH server.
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
const mode = args.mode || 'candidate';
const cdpUrl = args['cdp-url'];
const sshPort = Number(args['ssh-port']);
const eventsFile = args['events-file'];
const outDir = args['out-dir'];
const passToken = args['pass-token'] || 'synth-test-pass-ok';
const mfaStep1 = args['mfa-step1'] || 'synth-mfa-1';
const mfaStep2 = args['mfa-step2'] || 'synth-mfa-2';

if (!cdpUrl || !Number.isInteger(sshPort) || !eventsFile || !outDir) {
  console.error(
    'Usage: node issue_1437_conpty_fix_driver.mjs --mode baseline|candidate --cdp-url <url> --ssh-port <port> --events-file <jsonl> --out-dir <dir>',
  );
  process.exit(2);
}

fs.mkdirSync(outDir, { recursive: true });

function assert(condition, message) {
  if (!condition) throw new Error(`Assertion failed: ${message}`);
}

function readServerEvents() {
  if (!fs.existsSync(eventsFile)) return [];
  return fs
    .readFileSync(eventsFile, 'utf8')
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0)
    .map((line) => JSON.parse(line));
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

async function installSshDiagnosticListeners(page) {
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
        if (window.__clioSshEvents.length < 120) {
          window.__clioSshEvents.push({ t: Date.now(), payload: ev?.payload ?? ev });
        }
      });
      await internals.invoke('plugin:event|listen', {
        event: 'clio:ssh-transport-state',
        target: { kind: 'Any' },
        handler: stateCb,
      });
      const dataCb = internals.transformCallback((ev) => {
        if (window.__clioSshData.length < 120) {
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
}

async function openDeployAddSshHost(page) {
  const connectUrl = new URL('/?intent=connect', page.url()).href;
  await page.goto(connectUrl, { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: /Deploy CLIO/i }).click();

  const deployDialog = page.getByRole('dialog', { name: /Deploy CLIO/i });
  await deployDialog.waitFor({ state: 'visible', timeout: 15_000 });
  await deployDialog.locator('label[for="deploy-clio-ssh"]').click();
  assert(
    await deployDialog.getByRole('radio', { name: /Remote host/i }).isChecked(),
    'Clicking Remote host card label did not check deploy-clio-ssh radio',
  );
  await deployDialog.getByRole('button', { name: /Add SSH host/i }).click();

  const hostDialog = page.getByRole('dialog', { name: /Add an SSH host/i });
  await hostDialog.waitFor({ state: 'visible', timeout: 15_000 });
  return { connectUrl, deployDialog, hostDialog };
}

async function fillLoopbackHost(dialog, user) {
  await dialog.locator('#ssh-host-address').fill('127.0.0.1');
  await dialog.locator('#ssh-host-port').fill(String(sshPort));
  await dialog.locator('#ssh-host-user').fill(user);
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
  await auth.locator('input').fill('yes');
  await auth.getByRole('button', { name: 'Continue' }).click();
  await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
  return true;
}

async function run() {
  const browser = await chromium.connectOverCDP(cdpUrl);
  const consoleErrors = [];
  const pageErrors = [];
  const observations = {
    mode,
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
    page.on('pageerror', (err) => pageErrors.push(String(err)));

    observations.desktopRuntime = await page.evaluate(() => ({
      url: window.location.href,
      hasTauriInternals: Boolean(window.__TAURI_INTERNALS__),
      hasDesktopMarker: Boolean(window.__CLIO_DESKTOP__),
      version: window.__CLIO_DESKTOP__?.version ?? null,
    }));

    await page.waitForURL(/\/workspaces\//, { timeout: 240_000 });
    const initialWorkspaceUrl = page.url();
    observations.initialWorkspaceUrl = initialWorkspaceUrl;

    const { connectUrl, deployDialog, hostDialog } = await openDeployAddSshHost(page);
    await installSshDiagnosticListeners(page);

    if (mode === 'baseline') {
      const eventsBefore = readServerEvents().length;
      await fillLoopbackHost(hostDialog, 'synth-pass');
      await hostDialog.getByRole('button', { name: /Test connection/i }).click();
      await new Promise((r) => setTimeout(r, 10_000));

      const diag = await page.evaluate(() => ({
        sshEvents: window.__clioSshEvents || [],
        sshData: window.__clioSshData || [],
      }));
      const authVisible = await hostDialog.locator('[data-slot="ssh-authentication"]').isVisible().catch(() => false);
      const reachedVisible = await hostDialog.getByRole('status').filter({ hasText: /Reached 127\.0\.0\.1\./i }).isVisible().catch(() => false);
      const eventsAfter = readServerEvents();
      const sawCursorRequest = diag.sshData.some((item) => String(item?.payload?.data || '').includes('\u001b[6n'));

      await page.screenshot({ path: path.join(outDir, '00-before-baseline-hang.png') });
      observations.scenarios.baselineHangCheck = {
        waitedMs: 10_000,
        sawCursorRequest,
        authPromptAppeared: authVisible,
        reachedAppeared: reachedVisible,
        loopbackTcpConnectionsDuringWait: eventsAfter.length - eventsBefore,
        sshData: diag.sshData,
        sshEvents: diag.sshEvents,
      };
      assert(sawCursorRequest, 'Baseline did not emit expected ConPTY ESC[6n cursor request');
      assert(!authVisible, 'Baseline unexpectedly showed auth prompt despite unpatched ConPTY hang');
      assert(!reachedVisible, 'Baseline unexpectedly succeeded');
      assert(eventsAfter.length === eventsBefore, `Baseline unexpectedly opened ${eventsAfter.length - eventsBefore} loopback SSH events`);

      await hostDialog.getByRole('button', { name: /^Cancel$/i }).click();
      await deployDialog.getByRole('button', { name: /^Close$/i }).click();
      return;
    }

    // ------------------------------------------------------------------
    // Candidate mode: verify ALL 6 scenarios with real OpenSSH
    // ------------------------------------------------------------------
    const nestedFormsDeploy = await hostDialog.locator('form form').count();
    assert(nestedFormsDeploy === 0, `Expected 0 nested forms in SshHostDialog, saw ${nestedFormsDeploy}`);
    const auth = hostDialog.locator('[data-slot="ssh-authentication"]');
    const successStatus = hostDialog.getByRole('status');

    // 1A: Host-key confirmation (if first connect) + password via Continue button
    await fillLoopbackHost(hostDialog, 'synth-pass');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    const hostKeyPrompted = await answerHostKeyIfPrompted(
      hostDialog,
      path.join(outDir, '01a-host-key-prompt.png'),
    );
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await page.screenshot({ path: path.join(outDir, '01b-password-prompt.png') });
    await auth.locator('input[type="password"]').fill(passToken);
    await auth.getByRole('button', { name: 'Continue' }).click();

    await successStatus.filter({ hasText: /Reached 127\.0\.0\.1\./i }).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '02a-pass-continue-success.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly after Continue');
    assert(page.url() === connectUrl, `URL changed after Continue: ${page.url()}`);

    // 1B: Password via Enter key (must NOT submit outer host form, close dialog, deploy, or switch to chat)
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await auth.locator('input[type="password"]').fill(passToken);
    await auth.locator('input[type="password"]').press('Enter');

    await successStatus.filter({ hasText: /Reached 127\.0\.0\.1\./i }).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '02b-pass-enter-success.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly after Enter success');
    assert(page.url() === connectUrl, `URL changed after Enter success: ${page.url()}`);

    // 1C: Auth failure (wrong password via Enter key)
    await fillLoopbackHost(hostDialog, 'synth-fail');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await auth.locator('input[type="password"]').fill('synth-wrong-password');
    await auth.locator('input[type="password"]').press('Enter');

    await hostDialog.getByText(/SSH connection failed/i).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '03-pass-enter-failure.png') });
    assert(await hostDialog.isVisible(), 'Host dialog closed unexpectedly on failure');
    assert(page.url() === connectUrl, `URL changed after failure: ${page.url()}`);

    // 1D: Cancellation while waiting on an active OpenSSH prompt
    await fillLoopbackHost(hostDialog, 'synth-pass');
    await hostDialog.getByRole('button', { name: /Test connection/i }).click();
    await auth.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 20_000 });
    await page.screenshot({ path: path.join(outDir, '04a-before-cancel-prompt.png') });
    await hostDialog.getByRole('button', { name: /^Cancel$/i }).click();
    await hostDialog.waitFor({ state: 'hidden', timeout: 10_000 });
    assert(page.url() === connectUrl, `URL changed after Cancel during prompt: ${page.url()}`);
    assert(await deployDialog.isVisible(), 'Deploy dialog unexpectedly closed after cancelling host dialog');
    await page.screenshot({ path: path.join(outDir, '04b-after-cancel-prompt.png') });
    await new Promise((r) => setTimeout(r, 800));

    // Reopen Add SSH host to verify cancellation released the auth lock cleanly
    await deployDialog.getByRole('button', { name: /Add SSH host/i }).click();
    const reopenedHostDialog = page.getByRole('dialog', { name: /Add an SSH host/i });
    await reopenedHostDialog.waitFor({ state: 'visible', timeout: 15_000 });
    const reopenedAuth = reopenedHostDialog.locator('[data-slot="ssh-authentication"]');
    const reopenedSuccess = reopenedHostDialog.getByRole('status');

    // 1E: Multi-step 2-step keyboard-interactive MFA (Continue on step 1, Enter on step 2)
    await fillLoopbackHost(reopenedHostDialog, 'synth-mfa');
    await reopenedHostDialog.getByRole('button', { name: /Test connection/i }).click();
    await reopenedAuth.locator('[data-slot="alert-title"]').getByText('Verification', { exact: true }).waitFor({ timeout: 20_000 });
    await reopenedAuth.locator('input[aria-label*="step-1"]').waitFor({ timeout: 20_000 });
    await page.screenshot({ path: path.join(outDir, '05a-mfa-step1-prompt.png') });
    await reopenedAuth.locator('input').fill(mfaStep1);
    await reopenedAuth.getByRole('button', { name: 'Continue' }).click();

    await reopenedAuth.locator('input[aria-label*="step-2"]').waitFor({ timeout: 20_000 });
    await page.screenshot({ path: path.join(outDir, '05b-mfa-step2-prompt.png') });
    await reopenedAuth.locator('input').fill(mfaStep2);
    await reopenedAuth.locator('input').press('Enter');

    await reopenedSuccess.filter({ hasText: /Reached 127\.0\.0\.1\./i }).waitFor({ timeout: 25_000 });
    await page.screenshot({ path: path.join(outDir, '05c-mfa-multistep-success.png') });
    assert(await reopenedHostDialog.isVisible(), 'Host dialog closed unexpectedly after MFA');
    assert(page.url() === connectUrl, `URL changed after MFA: ${page.url()}`);

    const candidateDiag = await page.evaluate(() => ({
      sshDataCount: (window.__clioSshData || []).length,
      sawCursorRequestInStartup: (window.__clioSshData || []).some((item) =>
        String(item?.payload?.data || '').includes('\u001b[6n'),
      ),
    }));

    observations.scenarios.connectionPageDeploy = {
      urlAfterAllChecks: page.url(),
      nestedFormsInDialog: nestedFormsDeploy,
      hostKeyPrompted,
      passContinueVerified: true,
      passEnterVerified: true,
      failEnterVerified: true,
      cancelDuringPromptVerified: true,
      mfaTwoStepVerified: true,
      sawCursorRequestInStartup: candidateDiag.sawCursorRequestInStartup,
    };

    await reopenedHostDialog.getByRole('button', { name: /^Cancel$/i }).click();
    await deployDialog.getByRole('button', { name: /^Close$/i }).click();

    // ------------------------------------------------------------------
    // Scenario 2: Workspace route -> Machines popover -> Connect a machine -> Add SSH host
    // ------------------------------------------------------------------
    await page.goto(initialWorkspaceUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/workspaces\//, { timeout: 20_000 });
    const workspaceUrlBefore = page.url();

    const machineTrigger = page.locator('[data-slot="machine-picker"]').first();
    await machineTrigger.waitFor({ state: 'visible', timeout: 15_000 });
    await machineTrigger.click();

    const machinesPopover = page.locator('[data-slot="machines-popover"]');
    await machinesPopover.waitFor({ state: 'visible', timeout: 10_000 });
    await machinesPopover.locator('[data-slot="connect-machine"]').click();
    await machinesPopover.getByRole('button', { name: /Add SSH host/i }).click();

    const machineHostDialog = page.getByRole('dialog', { name: /Add an SSH host/i });
    await machineHostDialog.waitFor({ state: 'visible', timeout: 10_000 });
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
    await page.screenshot({ path: path.join(outDir, '06-machine-connect-continue-success.png') });
    assert(
      page.url() === workspaceUrlBefore,
      `Workspace URL changed during Test Connection: ${page.url()}`,
    );
    await machineHostDialog.getByRole('button', { name: /^Cancel$/i }).click();

    observations.scenarios.machineConnectDialog = {
      urlBefore: workspaceUrlBefore,
      urlAfter: page.url(),
      passContinueVerified: true,
    };

    // Audit loopback SSH server telemetry
    const rawLines = readServerEvents();
    const execRequests = rawLines.filter((e) => e.event === 'exec_request');
    const stdinAfterReady = rawLines.filter((e) => e.event === 'stdin_after_ready');
    const forwardRequests = rawLines.filter((e) => e.event === 'forward_request');
    const authFailures = rawLines.filter((e) => e.event === 'auth_attempt' && e.accepted === false);
    const kbdintChallenges = rawLines.filter((e) => e.event === 'kbdint_challenge');

    observations.serverEventsSummary = {
      totalEvents: rawLines.length,
      execRequests: execRequests.length,
      execAllContainedReadyMarker: execRequests.every((e) => e.contains_ready_marker === true),
      stdinAfterReadyCount: stdinAfterReady.length,
      forwardRequestCount: forwardRequests.length,
      authFailureCount: authFailures.length,
      kbdintChallengeCount: kbdintChallenges.length,
    };

    assert(
      execRequests.length >= 4,
      `Expected >=4 real SSH exec completions (Continue, Enter, MFA, Machine), saw ${execRequests.length}`,
    );
    assert(stdinAfterReady.length === 0, `Unexpected post-ready commands sent: ${stdinAfterReady.length}`);
    assert(forwardRequests.length === 0, `Unexpected SSH forwards requested: ${forwardRequests.length}`);
    assert(authFailures.length >= 1, `Expected >=1 rejected auth attempt, saw ${authFailures.length}`);
    assert(kbdintChallenges.length >= 2, `Expected >=2 MFA challenge steps, saw ${kbdintChallenges.length}`);
  } catch (err) {
    if (activePage) {
      await activePage.screenshot({ path: path.join(outDir, `99-${mode}-failure-state.png`) }).catch(() => undefined);
      const dialogs = await activePage.locator('[role="dialog"]').allInnerTexts().catch(() => []);
      const bodyText = await activePage.locator('body').innerText().catch(() => '');
      const sshDiag = await activePage
        .evaluate(() => ({ sshEvents: window.__clioSshEvents || [], sshData: window.__clioSshData || [] }))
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
    const outFile =
      mode === 'baseline' ? 'before-baseline-observations.json' : 'after-candidate-observations.json';
    fs.writeFileSync(path.join(outDir, outFile), JSON.stringify(observations, null, 2), 'utf8');
    await browser.close().catch(() => undefined);
  }
}

run().catch((error) => {
  console.error(error);
  process.exit(1);
});
