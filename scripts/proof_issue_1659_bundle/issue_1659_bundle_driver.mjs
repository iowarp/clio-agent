import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const playwrightPkgDir = process.env.PLAYWRIGHT_PACKAGE_DIR;
if (!playwrightPkgDir) throw new Error('PLAYWRIGHT_PACKAGE_DIR must be set');
const { chromium } = require(playwrightPkgDir);

const AGENT_BASE_URL = (process.env.CLIO_AGENT_URL || '').replace(/\/+$/, '');
const AUTH_TOKEN = process.env.CLIO_AUTH_TOKEN || '';
const WEB_DIST_DIR = process.env.CLIO_WEB_DIST_DIR || '';
const EVIDENCE_DIR = process.env.CLIO_EVIDENCE_DIR || '';
const WORKSPACE_ROOT = process.env.CLIO_PROOF_WORKSPACE_ROOT || '';
const AGENT_COMMIT = process.env.EXPECTED_CLIO_AGENT_COMMIT || '';
const WEB_COMMIT = process.env.EXPECTED_GACT_TUI_COMMIT || '';

if (!AGENT_BASE_URL || !WEB_DIST_DIR || !EVIDENCE_DIR || !WORKSPACE_ROOT) {
  throw new Error('Missing required env vars');
}
fs.mkdirSync(EVIDENCE_DIR, { recursive: true });

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ico': 'image/x-icon',
};

function assert(cond, msg) {
  if (!cond) throw new Error(`Assertion failed: ${msg}`);
}
function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function apiReq(method, apiPath, body) {
  const headers = { 'X-GACT-Version': '0.3', Accept: 'application/json' };
  if (AUTH_TOKEN) headers.Authorization = `Bearer ${AUTH_TOKEN}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(`${AGENT_BASE_URL}${apiPath}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  return { status: res.status, ok: res.ok, text, json };
}

async function apiJson(method, apiPath, body) {
  const r = await apiReq(method, apiPath, body);
  if (!r.ok) throw new Error(`${method} ${apiPath} -> HTTP ${r.status}: ${r.text.slice(0, 400)}`);
  return r.json;
}

async function waitForAgentReady() {
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    const r = await apiReq('GET', '/v1/health');
    if (r.ok && r.json && r.json.agent_status !== 'starting') return;
    await sleep(400);
  }
  throw new Error('Timed out waiting for agent_status !== starting');
}

async function startWebProxyServer(distDir) {
  const indexHtml = fs.readFileSync(path.join(distDir, 'index.html'));
  const agentUrl = new URL(AGENT_BASE_URL);
  const activeUpstreams = new Set();
  const activeSockets = new Set();

  const server = http.createServer((req, res) => {
    const reqUrl = new URL(req.url || '/', 'http://127.0.0.1');
    if (reqUrl.pathname.startsWith('/v1/') || reqUrl.pathname === '/health') {
      const proxyHeaders = { ...req.headers, host: agentUrl.host };
      if (AUTH_TOKEN && !proxyHeaders.authorization) {
        proxyHeaders.authorization = `Bearer ${AUTH_TOKEN}`;
      }
      const upstream = http.request(
        {
          hostname: agentUrl.hostname,
          port: agentUrl.port,
          path: reqUrl.pathname + reqUrl.search,
          method: req.method,
          headers: proxyHeaders,
        },
        (upRes) => {
          res.writeHead(upRes.statusCode || 502, upRes.headers);
          upRes.pipe(res);
          upRes.once('close', () => activeUpstreams.delete(upstream));
        },
      );
      activeUpstreams.add(upstream);
      const cleanupUpstream = () => {
        activeUpstreams.delete(upstream);
        if (!upstream.destroyed) upstream.destroy();
      };
      req.once('close', cleanupUpstream);
      res.once('close', cleanupUpstream);
      upstream.once('close', () => activeUpstreams.delete(upstream));
      upstream.on('error', (err) => {
        activeUpstreams.delete(upstream);
        if (!res.headersSent) {
          res.writeHead(502, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ error: String(err) }));
        } else if (!res.writableEnded) {
          res.end();
        }
      });
      req.pipe(upstream);
      return;
    }

    const rel = reqUrl.pathname.replace(/^\/+/, '');
    const candidate = path.resolve(distDir, rel);
    const rootPrefix = distDir.endsWith(path.sep) ? distDir : distDir + path.sep;
    if (rel && candidate.startsWith(rootPrefix) && fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      const ext = path.extname(candidate).toLowerCase();
      res.writeHead(200, { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' });
      fs.createReadStream(candidate).pipe(res);
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(indexHtml);
  });

  server.on('connection', (socket) => {
    activeSockets.add(socket);
    socket.once('close', () => activeSockets.delete(socket));
  });

  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const addr = server.address();

  async function close(timeoutMs = 5000) {
    const abortedCount = activeUpstreams.size;
    for (const up of [...activeUpstreams]) {
      try { up.destroy(); } catch {}
    }
    activeUpstreams.clear();
    server.closeIdleConnections?.();
    server.closeAllConnections?.();
    for (const s of [...activeSockets]) {
      try { s.destroy(); } catch {}
    }
    activeSockets.clear();
    let timedOut = false;
    await Promise.race([
      new Promise((resolve) => server.close(() => resolve())),
      new Promise((resolve) => {
        const timer = setTimeout(() => {
          timedOut = true;
          resolve();
        }, timeoutMs);
        timer.unref?.();
      }),
    ]);
    return { abortedUpstreamStreams: abortedCount, timedOut };
  }

  return { server, url: `http://127.0.0.1:${addr.port}`, close };
}

function composerInput(page) {
  return page
    .locator(
      '[data-slot="clio-composer"] [role="textbox"], [data-slot="clio-composer"] textarea, [data-slot="clio-composer"] [contenteditable="true"]',
    )
    .first();
}

function conversationLog(page) {
  return page.getByRole('log').first();
}

async function dismissToasts(page) {
  const buttons = page.locator('[role="status"] button[aria-label*="Close"], [data-sonner-toast] button');
  const count = await buttons.count().catch(() => 0);
  for (let i = 0; i < count; i += 1) {
    await buttons.nth(i).click().catch(() => undefined);
  }
}

async function sendPrompt(page, text) {
  const box = composerInput(page);
  await box.waitFor({ state: 'visible', timeout: 30_000 });
  await box.click();
  await box.fill(text);
  const sendBtn = page.getByRole('button', { name: /^Send/i }).first();
  if (await sendBtn.isVisible().catch(() => false)) {
    await sendBtn.click();
  } else {
    await box.press('Enter');
  }
}

async function waitForVisible(locator, label, timeout = 60_000) {
  await locator.waitFor({ state: 'visible', timeout }).catch((err) => {
    throw new Error(`Timed out waiting for ${label}: ${err.message}`);
  });
}

async function replyRow(page, replyText) {
  const log = conversationLog(page);
  const row = log
    .locator('[data-message-id]:not([data-message-id] [data-message-id])')
    .filter({ hasText: replyText })
    .last();
  await waitForVisible(row, `replyRow(${replyText})`, 30_000);
  await row.scrollIntoViewIfNeeded();
  await row.hover();
  return row;
}

async function listV3Sessions(workspaceId, kinds) {
  const params = new URLSearchParams({ workspace_id: workspaceId });
  if (kinds) params.set('kinds', kinds);
  const body = await apiJson('GET', `/v1/sessions?${params.toString()}`);
  if (Array.isArray(body)) return body;
  return body.sessions || body.items || [];
}

async function main() {
  await waitForAgentReady();
  const proxy = await startWebProxyServer(WEB_DIST_DIR);
  const browser = await chromium.launch({ headless: true });
  const debugEvents = [];

  try {
    const ws = await apiJson('POST', '/v1/workspaces', {
      name: 'Issue 1659 Bundle Recheck',
      root_path: WORKSPACE_ROOT,
    });
    const workspaceId = ws?.workspace?.id || ws?.id;
    assert(workspaceId, `Workspace creation failed: ${JSON.stringify(ws)}`);

    const parentSession = await apiJson('POST', '/v1/sessions', {
      workspace_id: workspaceId,
      title: 'Issue 1659 Parent',
      approval_mode: 'bypass',
    });
    const parentId = parentSession?.session?.id || parentSession?.id;
    assert(parentId, `Session creation failed: ${JSON.stringify(parentSession)}`);

    const context = await browser.newContext({ viewport: { width: 1280, height: 860 } });
    const page = await context.newPage();

    let eventsConnected = false;
    let catalogLoaded = false;
    let modelsLoaded = false;
    page.on('console', (msg) => {
      if (msg.type() === 'error' || msg.type() === 'warning') {
        debugEvents.push(`console.${msg.type()}: ${msg.text()}`);
      }
    });
    page.on('pageerror', (err) => debugEvents.push(`pageerror: ${String(err)}`));
    page.on('requestfailed', (req) => {
      debugEvents.push(`requestfailed: ${req.method()} ${req.url()} (${req.failure()?.errorText})`);
    });
    page.on('response', (res) => {
      const url = res.url();
      if (url.includes('/events') && res.ok()) eventsConnected = true;
      if (url.includes('/v1/provider-catalog') && res.ok()) catalogLoaded = true;
      if (url.includes('/models') && res.ok()) modelsLoaded = true;
      if (res.request().method() !== 'GET' || res.status() >= 400) {
        debugEvents.push(`http ${res.status()} ${res.request().method()} ${url}`);
      }
    });

    const parentUrl = `${proxy.url}/workspaces/${encodeURIComponent(workspaceId)}/sessions/${encodeURIComponent(parentId)}`;
    await page.goto(parentUrl, { waitUntil: 'domcontentloaded' });
    const log = conversationLog(page);

    const readyDeadline = Date.now() + 45_000;
    while (Date.now() < readyDeadline) {
      if (eventsConnected && catalogLoaded && modelsLoaded) break;
      await sleep(250);
    }
    await waitForVisible(composerInput(page), 'parent composer', 30_000);
    await sleep(1000);

    // 1. Two parent turns
    await sendPrompt(page, 'alpha-turn-one');
    await waitForVisible(log.getByText('Parent turn one reply: alpha baseline established.'), 'turn 1 reply');

    await sendPrompt(page, 'beta-turn-two');
    await waitForVisible(log.getByText('Parent turn two reply: beta later work excluded from turn-one branch.'), 'turn 2 reply');
    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '01-parent-two-turns.png') });

    // 2. Branch from Turn 1 assistant reply (mid-history exact cutoff)
    const forkReqP = page.waitForRequest((req) => req.method() === 'POST' && req.url().endsWith('/fork'));
    const forkResP = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith('/fork'));

    const turn1Row = await replyRow(page, 'Parent turn one reply: alpha baseline established.');
    await turn1Row.getByRole('button', { name: 'Fork into a new conversation', exact: true }).click();

    const forkReq = await forkReqP;
    const forkRes = await forkResP;
    assert(forkRes.status() === 201, `Expected 201 from /fork, got ${forkRes.status()}`);
    const forkReqBody = forkReq.postDataJSON() || {};
    assert(typeof forkReqBody.at_message_id === 'string' && forkReqBody.at_message_id.length > 0, `Missing at_message_id: ${JSON.stringify(forkReqBody)}`);
    const branchPayload = await forkRes.json();
    const branchId = branchPayload.id;
    assert(branchId && branchId !== parentId, `Invalid branchId: ${branchId}`);

    await page.waitForURL(new RegExp(`/sessions/${branchId}$`), { timeout: 30_000 });
    await waitForVisible(log.getByText('alpha-turn-one'), 'branch turn 1 user');
    await waitForVisible(log.getByText('Parent turn one reply: alpha baseline established.'), 'branch turn 1 assistant');

    const logTextAfterFork = await log.innerText();
    assert(!logTextAfterFork.includes('beta-turn-two'), 'Branch leaked Turn 2 user message');
    assert(!logTextAfterFork.includes('Parent turn two reply:'), 'Branch leaked Turn 2 assistant message');
    await waitForVisible(log.locator('[data-slot="fork-checkpoint"]'), 'fork checkpoint');

    const bodyTextAfterFork = await page.locator('body').innerText();
    assert(!bodyTextAfterFork.includes('This session has no messages'), 'Branch rendered empty placeholder');
    assert((await page.locator('[data-slot="child-session-return-bar"]').count()) === 0, 'Branch showed delegated return bar');
    assert(!bodyTextAfterFork.includes('read-only record of delegated work'), 'Branch labeled read-only delegated work');
    assert(!bodyTextAfterFork.includes('Delegated conversation'), 'Branch labeled Delegated conversation');
    assert(await composerInput(page).isEditable(), 'Branch composer not editable');

    const branchV3 = await apiJson('GET', `/v1/sessions/${encodeURIComponent(branchId)}`);
    assert(branchV3.session_kind === 'branch', `Expected branch session_kind, got ${branchV3.session_kind}`);
    assert(branchV3.parent_session_id === parentId, `Expected parent ${parentId}, got ${branchV3.parent_session_id}`);
    const forkOrigin = branchV3.metadata?.fork_origin;
    assert(forkOrigin?.session_id === parentId, `fork_origin.session_id mismatch: ${JSON.stringify(forkOrigin)}`);
    assert(forkOrigin?.message_id === forkReqBody.at_message_id, `fork_origin.message_id mismatch`);
    assert(forkOrigin?.message_count === 2, `Expected fork_origin.message_count=2, got ${forkOrigin?.message_count}`);

    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '02-branch-cutoff-composer.png') });

    // 3. Send a new turn in the branch
    await sendPrompt(page, 'branch-next-independent');
    await waitForVisible(log.getByText('Branched continuation reply: independent fork answer confirmed.'), 'branch independent reply');
    await page.waitForFunction(
      () => ![...document.querySelectorAll('button')].some((b) => (b.textContent || '').trim() === 'Stop'),
      null,
      { timeout: 30_000 },
    );
    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '03-branch-after-send.png') });

    // 4. Reload browser, verify persistence + composer editable, AND send one independent reply AFTER reload!
    await page.reload({ waitUntil: 'domcontentloaded' });
    await waitForVisible(log.getByText('Parent turn one reply: alpha baseline established.'), 'reloaded branch turn 1');
    await waitForVisible(log.getByText('Branched continuation reply: independent fork answer confirmed.'), 'reloaded branch turn 2');
    assert(!(await log.innerText()).includes('beta-turn-two'), 'Reloaded branch leaked beta-turn-two');
    assert(await composerInput(page).isEditable(), 'Reloaded branch composer not editable');

    await sendPrompt(page, 'branch-post-reload-check');
    await waitForVisible(log.getByText('Post-reload independent fork reply confirmed.'), 'post-reload branch reply');
    await page.waitForFunction(
      () => ![...document.querySelectorAll('button')].some((b) => (b.textContent || '').trim() === 'Stop'),
      null,
      { timeout: 30_000 },
    );

    // 5. Navigate to parent via sidebar -> verify parent unchanged -> reopen branch via sidebar
    const parentLink = page.locator(`a[href$="/sessions/${parentId}"]`).first();
    const branchLink = page.locator(`a[href$="/sessions/${branchId}"]`).first();
    await waitForVisible(parentLink, 'parent sidebar link', 20_000);
    await waitForVisible(branchLink, 'branch sidebar link', 20_000);

    await parentLink.click();
    await page.waitForURL(new RegExp(`/sessions/${parentId}$`), { timeout: 20_000 });
    await waitForVisible(log.getByText('Parent turn one reply: alpha baseline established.'), 'parent turn 1');
    await waitForVisible(log.getByText('Parent turn two reply: beta later work excluded from turn-one branch.'), 'parent turn 2');
    const parentLogText = await log.innerText();
    assert(!parentLogText.includes('branch-next-independent'), 'Parent leaked branch turn');
    assert(!parentLogText.includes('branch-post-reload-check'), 'Parent leaked post-reload branch turn');
    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '05-parent-unchanged.png') });

    await branchLink.click();
    await page.waitForURL(new RegExp(`/sessions/${branchId}$`), { timeout: 20_000 });
    await waitForVisible(log.getByText('Parent turn one reply: alpha baseline established.'), 'reopened branch turn 1');
    await waitForVisible(log.getByText('Branched continuation reply: independent fork answer confirmed.'), 'reopened branch turn 2');
    await waitForVisible(log.getByText('Post-reload independent fork reply confirmed.'), 'reopened branch post-reload turn');
    assert(!(await log.innerText()).includes('beta-turn-two'), 'Reopened branch leaked beta-turn-two');
    assert((await page.locator('[data-slot="child-session-return-bar"]').count()) === 0, 'Reopened branch showed delegated bar');
    assert(await composerInput(page).isEditable(), 'Reopened branch composer not editable');
    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '04-branch-reopened-after-refresh.png') });

    // 6. Spawn a real delegated child from parent and verify distinctness
    await parentLink.click();
    await page.waitForURL(new RegExp(`/sessions/${parentId}$`), { timeout: 20_000 });
    await waitForVisible(log.getByText('Parent turn two reply: beta later work excluded from turn-one branch.'), 'parent before delegate');
    await sendPrompt(page, 'delegate-specialist');
    await waitForVisible(log.getByText('Delegated specialist launched from parent.'), 'parent delegate launch reply');

    let delegatedChild = null;
    const delegateDeadline = Date.now() + 60_000;
    while (Date.now() < delegateDeadline) {
      const all = await listV3Sessions(workspaceId);
      const found = all.find((s) => s.parent_session_id === parentId && s.session_kind === 'agent');
      if (found && (found.state === 'idle' || found.state === 'completed')) {
        delegatedChild = found;
        break;
      }
      await sleep(1000);
    }
    assert(delegatedChild, 'Delegated child session (session_kind=agent) did not settle within 60s');
    const delegatedId = delegatedChild.id;

    const primarySessions = await listV3Sessions(workspaceId, 'conversation,branch');
    const primaryIds = primarySessions.map((s) => s.id);
    assert(primaryIds.includes(parentId), 'Primary list missing parent');
    assert(primaryIds.includes(branchId), 'Primary list missing branch');
    assert(!primaryIds.includes(delegatedId), 'Primary list should exclude delegated child');

    const sidebar = page.getByRole('navigation', { name: 'Workspace navigation' });
    assert((await sidebar.locator(`a[href$="/sessions/${branchId}"]`).count()) === 1, 'Sidebar missing branch link');
    assert((await sidebar.locator(`a[href$="/sessions/${delegatedId}"]`).count()) === 0, 'Sidebar should not show delegated child');

    const forkDelegated = await apiReq('POST', `/v1/sessions/${encodeURIComponent(delegatedId)}/fork`, {});
    assert(forkDelegated.status === 409, `Expected 409 forking delegated child, got ${forkDelegated.status}`);
    assert(forkDelegated.text.includes('fork_not_allowed'), `Expected fork_not_allowed, got ${forkDelegated.text}`);

    await page.goto(`${proxy.url}/workspaces/${encodeURIComponent(workspaceId)}/sessions/${encodeURIComponent(delegatedId)}`, { waitUntil: 'domcontentloaded' });
    const delegatedBar = page.locator('[data-slot="child-session-return-bar"]');
    await waitForVisible(delegatedBar, 'delegated return bar', 30_000);
    assert((await delegatedBar.innerText()).includes('Delegated conversation:'), 'Missing Delegated conversation label');
    const returnBtn = delegatedBar.getByRole('button', { name: /Return to parent/i });
    await waitForVisible(returnBtn, 'Return to parent button', 15_000);

    await waitForVisible(log.getByText('Delegated specialist completed its isolated check.'), 'delegated child reply');
    const delegatedReply = await replyRow(page, 'Delegated specialist completed its isolated check.');
    assert(
      (await delegatedReply.getByRole('button', { name: 'Fork into a new conversation', exact: true }).count()) === 0,
      'Delegated child reply unexpectedly offered Fork button',
    );
    await dismissToasts(page);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, '06-delegated-child-distinct.png') });

    await returnBtn.click();
    await page.waitForURL(new RegExp(`/sessions/${parentId}$`), { timeout: 20_000 });

    const summary = {
      webHead: WEB_COMMIT,
      agentHead: AGENT_COMMIT,
      parentSessionId: parentId,
      branchSessionId: branchId,
      branchAtMessageId: forkReqBody.at_message_id,
      branchV3: {
        session_kind: branchV3.session_kind,
        parent_session_id: branchV3.parent_session_id,
        fork_origin: forkOrigin,
      },
      delegatedSessionId: delegatedId,
      delegatedV3: {
        session_kind: delegatedChild.session_kind,
        parent_session_id: delegatedChild.parent_session_id,
        state: delegatedChild.state,
      },
      primarySidebarIds: primaryIds,
      forkDelegatedStatus: forkDelegated.status,
      assertions: {
        exactHistoryCutoff: true,
        usableComposerOnBranch: true,
        branchSendAndAnswer: true,
        branchPostReloadSendAndAnswer: true,
        reopenedBranchViaSidebarAfterRefresh: true,
        parentUnchanged: true,
        delegatedChildDistinctAndNonForkable: true,
        returnToParentWorks: true,
      },
    };
    fs.writeFileSync(path.join(EVIDENCE_DIR, 'summary.json'), JSON.stringify(summary, null, 2), 'utf8');
    fs.writeFileSync(
      path.join(EVIDENCE_DIR, 'phase-receipt.json'),
      JSON.stringify({ phase: 'assertions_passed_pre_teardown', completedAt: new Date().toISOString() }, null, 2),
      'utf8',
    );
    console.log('ISSUE_1659_BUNDLE_PROOF_OK');
  } catch (err) {
    let currentUrl = null;
    let bodySnippet = null;
    try {
      const pages = browser.contexts().flatMap((c) => c.pages());
      if (pages[0]) {
        currentUrl = pages[0].url();
        bodySnippet = await pages[0].evaluate(() => (document.body?.innerText || '').slice(0, 1500)).catch(() => null);
        await pages[0].screenshot({ path: path.join(EVIDENCE_DIR, '00-failure.png') }).catch(() => undefined);
      }
    } catch {}
    fs.writeFileSync(
      path.join(EVIDENCE_DIR, 'failure-debug.json'),
      JSON.stringify({ error: String(err?.stack || err), currentUrl, bodySnippet, debugEvents }, null, 2),
      'utf8',
    );
    throw err;
  } finally {
    await browser.close().catch(() => undefined);
    const proxyClose = await proxy.close(5000);
    const receiptPath = path.join(EVIDENCE_DIR, 'phase-receipt.json');
    const prev = fs.existsSync(receiptPath) ? JSON.parse(fs.readFileSync(receiptPath, 'utf8')) : { phase: 'teardown_after_error' };
    fs.writeFileSync(
      receiptPath,
      JSON.stringify({ ...prev, teardownCompletedAt: new Date().toISOString(), proxyClose }, null, 2),
      'utf8',
    );
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
