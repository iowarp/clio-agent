#!/usr/bin/env node
/**
 * Activity backlog proof driver against the exact verified candidate bundle
 * (unpacked shipped gact-runtime + unpacked artifacts.web_dist web-dist/index.html, zero rebuild).
 *
 * Reuses the 51533483142 201-pending backlog case and additionally verifies:
 * - Both recent succeeded AND failed tasks stay reachable at the top of Recent in exact finish order.
 * - Zero duplicate or dropped entries across continuation (Load more tasks + 200->201 active paging)
 *   and across both Refresh activity button and full browser reload.
 * - Zero horizontal overflow at desktop (1280x800) and narrow (390x844) widths in EN and EL (?locale=el).
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import { createRequire } from 'node:module';
import path from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const require = createRequire(import.meta.url);
const pwTarget = process.env.PLAYWRIGHT_PACKAGE_DIR || 'playwright';
const { chromium } = require(pwTarget);

const AGENT_URL = process.env.CLIO_AGENT_URL;
const AUTH_TOKEN = process.env.CLIO_AUTH_TOKEN || '';
const WEB_DIST_DIR = process.env.CLIO_WEB_DIST_DIR;
const WORKSPACE_ROOT = process.env.CLIO_PROOF_WORKSPACE_ROOT;
const EVIDENCE_DIR = process.env.EVIDENCE_DIR;

if (!AGENT_URL || !WEB_DIST_DIR || !WORKSPACE_ROOT || !EVIDENCE_DIR) {
  console.error('Set CLIO_AGENT_URL, CLIO_WEB_DIST_DIR, CLIO_PROOF_WORKSPACE_ROOT, and EVIDENCE_DIR');
  process.exit(2);
}

fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
fs.mkdirSync(WORKSPACE_ROOT, { recursive: true });

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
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

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (AUTH_TOKEN) headers.Authorization = `Bearer ${AUTH_TOKEN}`;
  return headers;
}

async function apiJson(method, route, body) {
  const init = {
    method,
    headers: authHeaders(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  };
  const res = await fetch(`${AGENT_URL}${route}`, init);
  const text = await res.text();
  let parsed = null;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    parsed = text;
  }
  if (!res.ok) {
    throw new Error(`${method} ${route} -> HTTP ${res.status}: ${text.slice(0, 400)}`);
  }
  return parsed;
}

async function startWebProxyServer(distDir) {
  const indexHtmlPath = path.join(distDir, 'index.html');
  assert(fs.existsSync(indexHtmlPath), `Missing shipped web-dist index.html at ${indexHtmlPath}`);
  const taskQueryLog = [];
  const sseEventLog = [];
  const sessionDefaultsLog = [];
  const activeControllers = new Set();
  const activeSockets = new Set();

  const server = http.createServer(async (req, res) => {
    const reqUrl = new URL(req.url || '/', 'http://127.0.0.1');
    if (reqUrl.pathname.startsWith('/v1/')) {
      if (reqUrl.pathname === '/v1/tasks/query') {
        taskQueryLog.push({
          order: reqUrl.searchParams.get('order'),
          cursor: reqUrl.searchParams.get('cursor'),
          active_only: reqUrl.searchParams.get('active_only'),
          limit: reqUrl.searchParams.get('limit'),
          ts: Date.now(),
        });
      } else if (reqUrl.pathname === '/v1/session-defaults') {
        sessionDefaultsLog.push({ method: req.method, ts: Date.now() });
      }
      const isGlobalEventsStream = reqUrl.pathname === '/v1/events';
      const ac = new AbortController();
      activeControllers.add(ac);
      const onClientClose = () => {
        if (!res.writableEnded) ac.abort();
      };
      res.once('close', onClientClose);
      try {
        const target = new URL(req.url || '/', AGENT_URL);
        const chunks = [];
        for await (const c of req) chunks.push(c);
        const forwardHeaders = { ...req.headers };
        delete forwardHeaders.host;
        if (AUTH_TOKEN) forwardHeaders.authorization = `Bearer ${AUTH_TOKEN}`;
        const upstream = await fetch(target, {
          method: req.method,
          headers: forwardHeaders,
          body: req.method === 'GET' || req.method === 'HEAD' ? undefined : Buffer.concat(chunks),
          signal: ac.signal,
        });
        const outHeaders = {};
        upstream.headers.forEach((v, k) => {
          if (k.toLowerCase() === 'transfer-encoding' || k.toLowerCase() === 'content-encoding') return;
          outHeaders[k] = v;
        });
        res.writeHead(upstream.status, outHeaders);
        if (isGlobalEventsStream) {
          sseEventLog.push({ kind: 'connect', status: upstream.status, contentType: upstream.headers.get('content-type'), ts: Date.now() });
        }
        let sseBuf = '';
        if (upstream.body) {
          const reader = upstream.body.getReader();
          try {
            while (true) {
              const { done, value } = await reader.read();
              if (done || ac.signal.aborted) break;
              const buf = Buffer.from(value);
              if (isGlobalEventsStream) {
                sseBuf += buf.toString('utf8');
                const lines = sseBuf.split(/\r?\n/);
                sseBuf = lines.pop() || '';
                for (const line of lines) {
                  if (line.startsWith('event:')) {
                    sseEventLog.push({ kind: 'event', type: line.slice(6).trim(), ts: Date.now() });
                  } else if (line.startsWith('data:')) {
                    try {
                      const parsed = JSON.parse(line.slice(5).trim());
                      if (parsed && typeof parsed.type === 'string') {
                        sseEventLog.push({ kind: 'data', type: parsed.type, ts: Date.now() });
                      }
                    } catch {}
                  }
                }
              }
              if (!res.writableEnded) res.write(buf);
            }
          } finally {
            await reader.cancel().catch(() => undefined);
          }
        }
        if (!res.writableEnded) res.end();
      } catch (err) {
        if (!ac.signal.aborted && !res.headersSent) {
          res.writeHead(502, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ error: String(err) }));
        } else if (!res.writableEnded) {
          res.end();
        }
      } finally {
        activeControllers.delete(ac);
        res.off('close', onClientClose);
      }
      return;
    }

    const rel = decodeURIComponent(reqUrl.pathname).replace(/^\/+/, '');
    const candidate = path.resolve(distDir, rel);
    const inside = candidate === distDir || candidate.startsWith(distDir + path.sep);
    const filePath = inside && fs.existsSync(candidate) && fs.statSync(candidate).isFile()
      ? candidate
      : indexHtmlPath;
    const ext = path.extname(filePath).toLowerCase();
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
    fs.createReadStream(filePath).pipe(res);
  });

  server.on('connection', (socket) => {
    activeSockets.add(socket);
    socket.once('close', () => activeSockets.delete(socket));
  });

  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve());
  });
  const addr = server.address();

  async function close(timeoutMs = 5000) {
    const abortedCount = activeControllers.size;
    for (const ac of [...activeControllers]) {
      try { ac.abort(); } catch {}
    }
    activeControllers.clear();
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

  return { server, url: `http://127.0.0.1:${addr.port}`, taskQueryLog, sseEventLog, sessionDefaultsLog, close };
}

async function createSession(workspaceId, title) {
  const created = await apiJson('POST', '/v1/sessions', {
    workspace_id: workspaceId,
    title,
  });
  const sid = created?.session?.id || created?.id;
  assert(sid, `Session create returned no id for ${title}: ${JSON.stringify(created)}`);
  return sid;
}

async function waitForSessionTerminalTask(sessionId, expectedStatus, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const page = await apiJson('GET', '/v1/tasks/query?order=finished&limit=200');
    const found = (page.tasks || []).find(
      (t) =>
        t.kind === 'Session' &&
        t.owner?.session_id === sessionId &&
        Boolean(t.terminal_at) &&
        (!expectedStatus || t.status === expectedStatus),
    );
    if (found) return found;
    await sleep(200);
  }
  throw new Error(`Timed out waiting for Session task on ${sessionId} (expected status=${expectedStatus})`);
}

async function submitMessage(sessionId, text) {
  const deadline = Date.now() + 120_000;
  while (true) {
    const msgId = `msg_${crypto.randomUUID().replace(/-/g, '')}`;
    const res = await fetch(`${AGENT_URL}/v1/sessions/${encodeURIComponent(sessionId)}/messages`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${AUTH_TOKEN}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        parts: [{ type: 'text', text }],
        client_message_id: msgId,
        idempotency_key: msgId,
        delivery: 'start',
        behavior: {
          execution_mode: 'execute',
          confirmation_policy: 'bypass',
        },
      }),
    });
    const raw = await res.text();
    let parsed = null;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch {
      parsed = null;
    }
    if (res.ok) return parsed;
    if (
      res.status === 503 &&
      parsed?.error?.details?.agent_status === 'starting' &&
      Date.now() < deadline
    ) {
      await sleep(1000);
      continue;
    }
    throw new Error(`POST /v1/sessions/${sessionId}/messages -> HTTP ${res.status}: ${raw.slice(0, 600)}`);
  }
}

async function runSessionTurn(workspaceId, title, promptText, expectedStatus) {
  const sid = await createSession(workspaceId, title);
  await submitMessage(sid, promptText);
  const task = await waitForSessionTerminalTask(sid, expectedStatus);
  return { sessionId: sid, task };
}

async function fetchAllServerTasks(queryPrefix) {
  const all = [];
  const seen = new Set();
  let cursor = null;
  let pages = 0;
  let reportedTotal = null;
  while (true) {
    const qs = cursor ? `${queryPrefix}&cursor=${encodeURIComponent(cursor)}` : queryPrefix;
    const page = await apiJson('GET', `/v1/tasks/query?${qs}`);
    pages += 1;
    if (pages === 1) reportedTotal = page.total ?? null;
    for (const task of page.tasks || []) {
      assert(!seen.has(task.handle), `Server continuation duplicated handle ${task.handle} on page ${pages}`);
      seen.add(task.handle);
      all.push(task);
    }
    const next = page.cursor || null;
    if (!next || next === cursor || (page.tasks || []).length === 0) break;
    cursor = next;
    assert(pages < 30, `Server continuation exceeded 30 pages for ${queryPrefix}`);
  }
  return { tasks: all, pages, reportedTotal };
}

function isTopLevelRecentServerTask(task) {
  const activeOrWaiting = new Set([
    'running',
    'recovering',
    'stopping',
    'cancellation_requested',
    'pause_requested',
    'waiting_user',
    'waiting_permission',
    'pending',
    'queued',
  ]);
  if (activeOrWaiting.has(task.status) || !task.terminal_at) return false;
  if (task.kind === 'MCP' && (task.backend?.placement === 'remote' || task.backend?.server === 'relay')) {
    return false;
  }
  if (
    ['Code', 'Shell', 'Question', 'MCP'].includes(task.kind) &&
    task.owner?.parent_handle
  ) {
    return false;
  }
  return true;
}

function sortRecentComparator(a, b) {
  const at = Date.parse(a.terminal_at || a.updated_at || a.created_at || '') || 0;
  const bt = Date.parse(b.terminal_at || b.updated_at || b.created_at || '') || 0;
  if (bt !== at) return bt - at;
  return b.handle.localeCompare(a.handle);
}

async function seedBacklogAndHistory() {
  const ws = await apiJson('POST', '/v1/workspaces', {
    name: 'Activity Backlog Proof',
    root_path: WORKSPACE_ROOT,
  });
  const workspaceId = ws?.workspace?.id || ws?.id;
  assert(workspaceId, `Workspace creation failed: ${JSON.stringify(ws)}`);

  // 1. Seed 5 distinct older archive top-level sessions (4 succeeded + 1 failed) strictly on page 2.
  const archiveSessions = [];
  const archiveFailed = await runSessionTurn(
    workspaceId,
    'Archive failed 00',
    'TRIGGER_TURN_FAILURE Archive failed 00',
    'failed',
  );
  archiveSessions.push({ label: 'Archive failed 00', status: 'failed', ...archiveFailed });
  for (let i = 0; i < 4; i += 1) {
    const label = `Archive run ${String(i).padStart(2, '0')}`;
    const res = await runSessionTurn(workspaceId, label, label, 'completed');
    archiveSessions.push({ label, status: 'completed', ...res });
  }

  // 2. Seed 180 older answered archive questions so server total terminal > 200 (real page 2 cursor).
  const archiveQuestionSid = await createSession(workspaceId, 'Archive history');
  for (let i = 0; i < 180; i += 1) {
    const q = await apiJson('POST', `/v1/sessions/${archiveQuestionSid}/questions`, {
      prompt: `Archive entry ${String(i).padStart(3, '0')}`,
      allow_freeform: true,
    });
    const qHandle = q?.id || q?.handle || q?.question?.id || q?.question?.handle || q?.task?.handle;
    assert(qHandle, `Archive question ${i} missing handle: ${JSON.stringify(q)}`);
    await apiJson('POST', `/v1/sessions/${archiveQuestionSid}/questions/${qHandle}/answer`, {
      answer: 'archived',
    });
  }

  // 3. Create 3 older sessions BEFORE the 201 pending backlog and BEFORE the 36 newer sessions:
  //    - Weather forecast A (older pending question -> answered & completed LAST)
  //    - Weather forecast B (older pending question -> answered & completed #3 from top)
  //    - Older failing diagnostic C (older session -> fails #2 from top)
  const olderSidA = await createSession(workspaceId, 'Weather forecast A');
  const olderQA = await apiJson('POST', `/v1/sessions/${olderSidA}/questions`, {
    prompt: 'Older weather parent A',
    allow_freeform: true,
  });
  const olderHandleA = olderQA?.id || olderQA?.handle || olderQA?.question?.id || olderQA?.question?.handle || olderQA?.task?.handle;
  assert(olderHandleA, 'Missing olderHandleA');

  const olderSidB = await createSession(workspaceId, 'Weather forecast B');
  const olderQB = await apiJson('POST', `/v1/sessions/${olderSidB}/questions`, {
    prompt: 'Older weather child B',
    allow_freeform: true,
  });
  const olderHandleB = olderQB?.id || olderQB?.handle || olderQB?.question?.id || olderQB?.question?.handle || olderQB?.task?.handle;
  assert(olderHandleB, 'Missing olderHandleB');

  const olderFailSidC = await createSession(workspaceId, 'Older failing diagnostic C');

  // 4. Create the exact 201 pending open Question tasks (matching 51533483142 backlog).
  const backlogSid = await createSession(workspaceId, 'Station backlog');
  const pendingHandles = [];
  for (let i = 0; i < 201; i += 1) {
    const q = await apiJson('POST', `/v1/sessions/${backlogSid}/questions`, {
      prompt: `Select station ${String(i).padStart(3, '0')}`,
      allow_freeform: true,
    });
    const h = q?.id || q?.handle || q?.question?.id || q?.question?.handle || q?.task?.handle;
    assert(h, `Pending question ${i} missing handle`);
    pendingHandles.push(h);
  }

  // 5. Run 36 newer sessions (Station log 00..35, with Station log 18 failing) that finish BEFORE older A/B/C.
  const stationSessions = [];
  for (let i = 0; i < 36; i += 1) {
    const label = `Station log ${String(i).padStart(2, '0')}`;
    const isFail = i === 18;
    const prompt = isFail ? `TRIGGER_TURN_FAILURE ${label}` : label;
    const res = await runSessionTurn(workspaceId, label, prompt, isFail ? 'failed' : 'completed');
    stationSessions.push({ label, status: isFail ? 'failed' : 'completed', ...res });
  }

  // 6. Now settle the 3 older-created tasks LAST (with small spacing for distinct terminal_at):
  //    B (succeeded) -> C (failed) -> A (succeeded).
  await sleep(1100);
  await apiJson('POST', `/v1/sessions/${olderSidB}/questions/${olderHandleB}/answer`, { answer: 'clear' });
  await submitMessage(olderSidB, 'Older weather child B answered');
  await waitForSessionTerminalTask(olderSidB, 'completed');

  await sleep(1100);
  await submitMessage(olderFailSidC, 'TRIGGER_TURN_FAILURE Older failing diagnostic C');
  const olderFailTaskC = await waitForSessionTerminalTask(olderFailSidC, 'failed');

  await sleep(1100);
  await apiJson('POST', `/v1/sessions/${olderSidA}/questions/${olderHandleA}/answer`, { answer: 'sunny' });
  await submitMessage(olderSidA, 'Older weather parent A answered');
  await waitForSessionTerminalTask(olderSidA, 'completed');

  return {
    workspaceId,
    archiveSessions,
    stationSessions,
    olderSidA,
    olderHandleA,
    olderSidB,
    olderHandleB,
    olderFailSidC,
    olderFailTaskC,
    pendingHandles,
  };
}

async function readRecentRows(page) {
  return page.evaluate(() => {
    const section = [...document.querySelectorAll('section')].find((s) =>
      Boolean(s.querySelector(':scope > button[aria-expanded]')),
    );
    if (!section) return { found: false, rows: [], hasLoadMore: false, badgeText: null };
    const headerBtn = section.querySelector(':scope > button[aria-expanded]');
    const badge = headerBtn ? headerBtn.querySelector('span.rounded-full') : null;
    const listContainer = section.querySelector(':scope > div.flex.flex-col.gap-1');
    const items = listContainer
      ? [...listContainer.children]
          .filter((el) => el.getAttribute('role') !== 'status' && el.getAttribute('role') !== 'alert')
          .map((el) => ({
            text: (el.innerText || '').replace(/\s+/g, ' ').trim(),
            rectRight: Math.round(el.getBoundingClientRect().right),
          }))
      : [];
    const statusBox = section.querySelector('[role="status"]');
    const loadMoreBtn = statusBox ? statusBox.querySelector('button') : null;
    return {
      found: true,
      expanded: headerBtn?.getAttribute('aria-expanded') === 'true',
      badgeText: badge ? badge.textContent.trim() : null,
      rows: items,
      hasLoadMore: Boolean(loadMoreBtn),
    };
  });
}

async function checkHorizontalOverflow(page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const docOverflow = document.documentElement.scrollWidth > document.documentElement.clientWidth + 1;
    const bodyOverflow = document.body.scrollWidth > document.body.clientWidth + 1;
    let maxRight = 0;
    let offendingText = null;
    for (const el of document.querySelectorAll('main *, section *, header *')) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.right > maxRight) {
        maxRight = r.right;
        if (r.right > vw + 2) offendingText = (el.textContent || '').trim().slice(0, 80);
      }
    }
    return {
      viewportWidth: vw,
      docScrollWidth: document.documentElement.scrollWidth,
      docClientWidth: document.documentElement.clientWidth,
      horizontalOverflow: docOverflow || bodyOverflow || maxRight > vw + 2,
      maxRight: Math.round(maxRight),
      offendingText,
    };
  });
}

async function expandRecent(page) {
  const toggle = page.locator('section button[aria-expanded]').last();
  await toggle.waitFor({ state: 'visible', timeout: 20000 });
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') {
    await toggle.click();
  }
  await page.waitForTimeout(300);
  await toggle.evaluate((el) => el.scrollIntoView({ block: 'start' }));
  await page.waitForTimeout(200);
}

async function loadAllRecentContinuationPages(page, taskQueryLog) {
  let clicks = 0;
  while (true) {
    const state = await readRecentRows(page);
    if (!state.hasLoadMore) break;
    const beforeCursorCalls = taskQueryLog.filter((q) => q.order === 'finished' && q.cursor).length;
    const btn = page.locator('section [role="status"] button').last();
    await btn.click();
    await page.waitForFunction(
      () => {
        const status = document.querySelectorAll('section [role="status"] button');
        if (status.length === 0) return true;
        return !status[status.length - 1].disabled;
      },
      null,
      { timeout: 20000 },
    );
    await page.waitForTimeout(300);
    const afterCursorCalls = taskQueryLog.filter((q) => q.order === 'finished' && q.cursor).length;
    assert(
      afterCursorCalls > beforeCursorCalls,
      `Clicking Load more tasks (#${clicks + 1}) did not issue GET /v1/tasks/query?order=finished&cursor=...`,
    );
    clicks += 1;
    assert(clicks <= 10, 'Too many Load more tasks clicks');
  }
  return clicks;
}

function assertExpectedMarkersInOrder(rows, markers, contextLabel) {
  const texts = rows.map((r) => r.text);
  let lastIdx = -1;
  const positions = {};
  for (const marker of markers) {
    const matches = texts
      .map((t, idx) => (t.includes(marker) ? idx : -1))
      .filter((idx) => idx >= 0);
    assert(matches.length > 0, `${contextLabel}: missing expected row '${marker}'`);
    const first = matches[0];
    assert(
      first > lastIdx,
      `${contextLabel}: order violation for '${marker}' (index ${first} <= previous ${lastIdx})`,
    );
    lastIdx = first;
    positions[marker] = first;
  }
  return positions;
}

function assertNoDuplicateUniqueLabels(rows, uniqueLabels, contextLabel) {
  const texts = rows.map((r) => r.text);
  for (const label of uniqueLabels) {
    const count = texts.filter((t) => t.includes(label)).length;
    assert(count === 1, `${contextLabel}: expected exactly 1 row matching '${label}', got ${count}`);
  }
}

async function main() {
  const proxy = await startWebProxyServer(WEB_DIST_DIR);
  const browser = await chromium.launch({ headless: true });
  try {
    const seeded = await seedBacklogAndHistory();

    // Server ground-truth verification across all continuation pages.
    const finishedAll = await fetchAllServerTasks('order=finished&limit=200');
    const activeAll = await fetchAllServerTasks('active_only=true&limit=200');
    const newestPage1 = await apiJson('GET', '/v1/tasks/query?order=newest&limit=200');

    // Verify strict (terminal_at desc, handle desc) across server finished continuation.
    for (let i = 1; i < finishedAll.tasks.length; i += 1) {
      assert(
        sortRecentComparator(finishedAll.tasks[i - 1], finishedAll.tasks[i]) <= 0,
        `Server order=finished sort violation at index ${i}`,
      );
    }
    assert(finishedAll.pages >= 2, `Expected >=2 server finished pages (>200 terminal), got ${finishedAll.pages}`);
    assert(activeAll.pages >= 2, `Expected >=2 server active pages (201 pending), got ${activeAll.pages}`);
    assert(
      activeAll.tasks.filter((t) => t.kind === 'Question').length === 201,
      `Expected 201 active questions, got ${activeAll.tasks.filter((t) => t.kind === 'Question').length}`,
    );

    const newestHandles = new Set((newestPage1.tasks || []).map((t) => t.handle));
    assert(!newestHandles.has(seeded.olderHandleA), 'Expected order=newest page 1 to be starved of olderHandleA');
    assert(!newestHandles.has(seeded.olderHandleB), 'Expected order=newest page 1 to be starved of olderHandleB');

    const expectedTopLevelRecent = finishedAll.tasks
      .filter(isTopLevelRecentServerTask)
      .sort(sortRecentComparator);
    // Activity's buildRows() (runs-rows.ts:461) maps active parent Session tasks that own
    // active Question rows (here Station backlog) to state='yielded' so they don't duplicate
    // Needs you, which places those parent Session rows in Recent finished and failed.
    const activeQuestionParentHandles = new Set(
      activeAll.tasks
        .filter((t) => t.kind === 'Question' && t.owner?.parent_handle)
        .map((t) => t.owner.parent_handle),
    );
    const yieldedParentSessions = activeAll.tasks.filter(
      (t) =>
        t.kind === 'Session' &&
        activeQuestionParentHandles.has(t.handle) &&
        ['active', 'running', 'waiting_user', 'waiting_permission', 'queued'].includes(t.status),
    );
    const expectedRecentDomCount = expectedTopLevelRecent.length + yieldedParentSessions.length;
    const failedServerTasks = expectedTopLevelRecent.filter((t) => t.status === 'failed');
    assert(
      failedServerTasks.length >= 3,
      `Expected >=3 real failed top-level tasks (Older failing diagnostic C, Station log 18, Archive failed 00), got ${failedServerTasks.length}`,
    );

    const page1OrderedMarkers = [
      'Weather forecast A',
      'Older failing diagnostic C',
      'Weather forecast B',
      'Station log 35',
      'Station log 18',
      'Station log 00',
    ];
    const fullOrderedMarkers = [
      ...page1OrderedMarkers,
      'Archive run 03',
      'Archive run 00',
      'Archive failed 00',
    ];
    const uniqueSessionLabels = [
      'Older failing diagnostic C',
      ...Array.from({ length: 36 }, (_, i) => `Station log ${String(i).padStart(2, '0')}`),
      ...Array.from({ length: 4 }, (_, i) => `Archive run ${String(i).padStart(2, '0')}`),
      'Archive failed 00',
    ];

    const observations = {
      serverGroundTruth: {
        finishedTotal: finishedAll.tasks.length,
        finishedPages: finishedAll.pages,
        activeTotal: activeAll.tasks.length,
        activePages: activeAll.pages,
        expectedTopLevelRecentCount: expectedTopLevelRecent.length,
        yieldedParentSessionCount: yieldedParentSessions.length,
        expectedRecentDomCount,
        failedTopLevelCount: failedServerTasks.length,
        newestPage1StarvedOlderA: !newestHandles.has(seeded.olderHandleA),
        newestPage1StarvedOlderB: !newestHandles.has(seeded.olderHandleB),
      },
      checks: {},
    };

    // 1. Desktop 1280x800 (EN)
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await context.newPage();
    const browserErrors = [];
    page.on('pageerror', (err) => browserErrors.push({ kind: 'pageerror', message: String(err) }));
    page.on('console', (msg) => {
      if (msg.type() === 'error') browserErrors.push({ kind: 'console.error', message: msg.text() });
    });
    await page.goto(`${proxy.url}/activity`, { waitUntil: 'domcontentloaded' });
    await page.locator('h1', { hasText: 'Needs you' }).waitFor({ state: 'visible', timeout: 30000 });
    await page.waitForFunction(
      () => (document.querySelector('h1')?.textContent || '').includes('201'),
      null,
      { timeout: 30000 },
    );

    // Check 201 pending rows in Needs you (zero duplicates / drops across 200->201 active paging).
    const needsYouCount = await page.evaluate(() => {
      const sec = document.querySelector('section[aria-label="Needs you"]');
      const list = sec?.querySelector(':scope > div.flex.flex-col.gap-1');
      return list ? list.children.length : 0;
    });
    assert(needsYouCount === 201, `Expected 201 Needs you rows in DOM, got ${needsYouCount}`);

    await expandRecent(page);
    const page1En1280 = await readRecentRows(page);
    assert(page1En1280.hasLoadMore, 'Expected Load more tasks button on page 1');
    const page1OrderEn1280 = assertExpectedMarkersInOrder(page1En1280.rows, page1OrderedMarkers, 'EN 1280 page1');
    // Verify Failed status text rendered on both recent failed rows.
    const rowC = page1En1280.rows.find((r) => r.text.includes('Older failing diagnostic C'));
    const row18 = page1En1280.rows.find((r) => r.text.includes('Station log 18'));
    assert(rowC && /\bFailed\b/.test(rowC.text), `Expected Failed badge on Older failing diagnostic C: ${rowC?.text}`);
    assert(row18 && /\bFailed\b/.test(row18.text), `Expected Failed badge on Station log 18: ${row18?.text}`);
    const overflowEn1280Page1 = await checkHorizontalOverflow(page);
    assert(!overflowEn1280Page1.horizontalOverflow, `Horizontal overflow on EN 1280 page1: ${JSON.stringify(overflowEn1280Page1)}`);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-1280-page1.png'), fullPage: false });

    // Reachability: dismiss any floating notice toast that could obscure bottom rows,
    // then click a recent failed row and a recent succeeded row to open the detail pane.
    const toastClose = page.locator('[role="status"] button[aria-label*="Close"], [data-sonner-toast] button').first();
    if (await toastClose.isVisible().catch(() => false)) {
      await toastClose.click().catch(() => undefined);
    }
    const failedRowBtn = page.locator('section[aria-label="Recent finished and failed"] [role="button"]', { hasText: 'Older failing diagnostic C' }).first();
    await failedRowBtn.scrollIntoViewIfNeeded();
    await failedRowBtn.click();
    await page.waitForTimeout(300);
    const succeededRowBtn = page.locator('section[aria-label="Recent finished and failed"] [role="button"]', { hasText: 'Weather forecast A' }).first();
    await succeededRowBtn.scrollIntoViewIfNeeded();
    await succeededRowBtn.click();
    await page.waitForTimeout(300);
    const closeDetailBtn = page.locator('button[aria-label*="Close"], button[title*="Close"]').first();
    if (await closeDetailBtn.isVisible().catch(() => false)) await closeDetailBtn.click();

    // Continuation via Load more tasks -> verify zero duplicates, zero drops, exact count & order.
    const loadMoreClicks1280 = await loadAllRecentContinuationPages(page, proxy.taskQueryLog);
    const continuedEn1280 = await readRecentRows(page);
    assert(continuedEn1280.rows.length > page1En1280.rows.length, 'Continuation did not add older rows');
    if (continuedEn1280.rows.length !== expectedRecentDomCount) {
      const dump = {
        domCount: continuedEn1280.rows.length,
        expectedTopLevelRecentCount: expectedTopLevelRecent.length,
        yieldedParentSessionCount: yieldedParentSessions.length,
        domRows: continuedEn1280.rows.map((r, i) => ({ i, text: r.text })),
        serverRecent: expectedTopLevelRecent.map((t, i) => ({
          i,
          handle: t.handle,
          kind: t.kind,
          status: t.status,
          parent: t.owner?.parent_handle || null,
          session: t.owner?.session_id || null,
          terminal_at: t.terminal_at || null,
        })),
        activeNonQuestion: activeAll.tasks
          .filter((t) => t.kind !== 'Question')
          .map((t) => ({ handle: t.handle, kind: t.kind, status: t.status, parent: t.owner?.parent_handle || null })),
      };
      fs.writeFileSync(path.join(EVIDENCE_DIR, 'observations.json'), JSON.stringify(dump, null, 2), 'utf8');
      console.error('COUNT_MISMATCH_SUMMARY:', JSON.stringify({
        domCount: dump.domCount,
        serverCount: dump.expectedTopLevelRecentCount,
        activeNonQuestion: dump.activeNonQuestion,
        first5Dom: dump.domRows.slice(0, 5),
        last5Dom: dump.domRows.slice(-5),
      }));
    }
    assert(
      continuedEn1280.rows.length === expectedRecentDomCount,
      `EN 1280 continued row count ${continuedEn1280.rows.length} !== expected recent DOM count ${expectedRecentDomCount}`,
    );
    assertExpectedMarkersInOrder(continuedEn1280.rows, fullOrderedMarkers, 'EN 1280 continued');
    assertNoDuplicateUniqueLabels(continuedEn1280.rows, uniqueSessionLabels, 'EN 1280 continued');
    const archiveFailRow = continuedEn1280.rows.find((r) => r.text.includes('Archive failed 00'));
    assert(archiveFailRow && /\bFailed\b/.test(archiveFailRow.text), `Archive failed 00 missing Failed badge: ${archiveFailRow?.text}`);
    const overflowEn1280Cont = await checkHorizontalOverflow(page);
    assert(!overflowEn1280Cont.horizontalOverflow, `Horizontal overflow on EN 1280 continued: ${JSON.stringify(overflowEn1280Cont)}`);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-1280-continued.png'), fullPage: false });

    // Refresh via Refresh activity toolbar button -> verify zero duplicates/drops & exact order.
    const beforeRefreshPage1 = proxy.taskQueryLog.filter((q) => q.order === 'finished' && !q.cursor).length;
    const beforeRefreshCursor = proxy.taskQueryLog.filter((q) => q.order === 'finished' && q.cursor).length;
    await page.locator('button[aria-label="Refresh activity"]').click();
    const refreshDeadline = Date.now() + 20000;
    while (Date.now() < refreshDeadline) {
      const p1 = proxy.taskQueryLog.filter((q) => q.order === 'finished' && !q.cursor).length;
      const p2 = proxy.taskQueryLog.filter((q) => q.order === 'finished' && q.cursor).length;
      if (p1 > beforeRefreshPage1 && (loadMoreClicks1280 === 0 || p2 > beforeRefreshCursor)) break;
      await sleep(150);
    }
    await page.waitForTimeout(400);
    const afterRefreshCalls = proxy.taskQueryLog.filter((q) => q.order === 'finished' && !q.cursor).length;
    assert(afterRefreshCalls > beforeRefreshPage1, 'Refresh activity did not trigger fresh order=finished request');
    const refreshedEn1280 = await readRecentRows(page);
    assert(
      refreshedEn1280.rows.length === expectedRecentDomCount,
      `EN 1280 after Refresh button row count ${refreshedEn1280.rows.length} !== ${expectedRecentDomCount}`,
    );
    assertExpectedMarkersInOrder(refreshedEn1280.rows, fullOrderedMarkers, 'EN 1280 Refresh button');
    assertNoDuplicateUniqueLabels(refreshedEn1280.rows, uniqueSessionLabels, 'EN 1280 Refresh button');
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-1280-refreshed.png'), fullPage: false });

    // Full browser reload -> verify page 1 order + continuation zero duplicates/drops.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForFunction(
      () => (document.querySelector('h1')?.textContent || '').includes('201'),
      null,
      { timeout: 30000 },
    );
    await expandRecent(page);
    const reloadedPage1 = await readRecentRows(page);
    assertExpectedMarkersInOrder(reloadedPage1.rows, page1OrderedMarkers, 'EN 1280 reload page1');
    await loadAllRecentContinuationPages(page, proxy.taskQueryLog);
    const reloadedContinued = await readRecentRows(page);
    assert(
      reloadedContinued.rows.length === expectedRecentDomCount,
      `EN 1280 reload+continued count ${reloadedContinued.rows.length} !== ${expectedRecentDomCount}`,
    );
    assertExpectedMarkersInOrder(reloadedContinued.rows, fullOrderedMarkers, 'EN 1280 reload continued');
    assertNoDuplicateUniqueLabels(reloadedContinued.rows, uniqueSessionLabels, 'EN 1280 reload continued');

    // 1b. Verify global /v1/events live-stream + live completions arriving while /activity is open (Web b0c5f84c7 + Agent 70936568b).
    const sseConnects = proxy.sseEventLog.filter((e) => e.kind === 'connect' && e.status === 200);
    assert(sseConnects.length >= 1, `Expected active /v1/events SSE connection (200 OK), got: ${JSON.stringify(proxy.sseEventLog.slice(0, 10))}`);
    const sseLiveDeadline = Date.now() + 15000;
    while (Date.now() < sseLiveDeadline) {
      if (proxy.sseEventLog.some((e) => e.type === 'stream.live')) break;
      await sleep(150);
    }
    const sawStreamLive = proxy.sseEventLog.some((e) => e.type === 'stream.live');
    assert(sawStreamLive, `Expected stream.live frame on /v1/events, got: ${JSON.stringify(proxy.sseEventLog.slice(0, 20))}`);

    // Trigger real PATCH /v1/session-defaults -> verify session_defaults.updated arrives on /v1/events cleanly.
    const currentDefaults = await apiJson('GET', '/v1/session-defaults');
    const nextMode = currentDefaults?.mode === 'plan' ? 'edit' : 'plan';
    const sseCountBeforePatch = proxy.sseEventLog.length;
    await apiJson('PATCH', '/v1/session-defaults', { mode: nextMode });
    const defaultsEventDeadline = Date.now() + 15000;
    while (Date.now() < defaultsEventDeadline) {
      const recentSse = proxy.sseEventLog.slice(sseCountBeforePatch);
      if (recentSse.some((e) => e.type === 'session_defaults.updated')) break;
      await sleep(150);
    }
    const sawSessionDefaultsUpdated = proxy.sseEventLog
      .slice(sseCountBeforePatch)
      .some((e) => e.type === 'session_defaults.updated');
    assert(sawSessionDefaultsUpdated, 'Expected session_defaults.updated on /v1/events after PATCH /v1/session-defaults');

    // Trigger two live completions (1 succeeded, 1 failed) while /activity remains open with 201 pending active!
    await page.goto(`${proxy.url}/activity`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(
      () => (document.querySelector('h1')?.textContent || '').includes('201'),
      null,
      { timeout: 30000 },
    );
    await expandRecent(page);

    const liveSidOk = await createSession(seeded.workspaceId, 'Live arrival succeeded Z1');
    const liveSidFail = await createSession(seeded.workspaceId, 'Live arrival failed Z2');
    await runTurnAndWait(liveSidOk, 'Complete live arrival succeeded Z1', 'succeeded');
    await sleep(300);
    await runTurnAndWait(liveSidFail, 'FAIL_TURN live arrival failed Z2', 'failed');

    // Wait for Activity live refresh (no manual click) to surface BOTH live arrivals at top of Recent.
    const liveArrivalDeadline = Date.now() + 25000;
    let liveRowsEn1280 = null;
    while (Date.now() < liveArrivalDeadline) {
      const current = await readRecentRows(page);
      const hasZ1 = current.rows.some((r) => r.text.includes('Live arrival succeeded Z1'));
      const hasZ2 = current.rows.some((r) => r.text.includes('Live arrival failed Z2'));
      if (hasZ1 && hasZ2) {
        liveRowsEn1280 = current;
        break;
      }
      await sleep(250);
    }
    assert(liveRowsEn1280, 'Live succeeded/failed tasks did not appear automatically in open /activity Recent section');

    page1OrderedMarkers.unshift('Live arrival failed Z2', 'Live arrival succeeded Z1');
    fullOrderedMarkers.unshift('Live arrival failed Z2', 'Live arrival succeeded Z1');
    uniqueSessionLabels.unshift('Live arrival failed Z2', 'Live arrival succeeded Z1');
    const expectedRecentDomCountFinal = expectedRecentDomCount + 2;

    assertExpectedMarkersInOrder(liveRowsEn1280.rows, page1OrderedMarkers, 'EN 1280 live arrival page1');
    const liveZ2Row = liveRowsEn1280.rows.find((r) => r.text.includes('Live arrival failed Z2'));
    assert(liveZ2Row && /\bFailed\b/.test(liveZ2Row.text), `Live arrival failed Z2 missing Failed badge: ${liveZ2Row?.text}`);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-1280-live-arrivals.png'), fullPage: false });

    // Continue loading all older history after live arrivals -> verify exact count (+2), zero duplicates, zero drops!
    await loadAllRecentContinuationPages(page, proxy.taskQueryLog);
    const liveContinuedEn1280 = await readRecentRows(page);
    assert(
      liveContinuedEn1280.rows.length === expectedRecentDomCountFinal,
      `EN 1280 post-live continued count ${liveContinuedEn1280.rows.length} !== ${expectedRecentDomCountFinal}`,
    );
    assertExpectedMarkersInOrder(liveContinuedEn1280.rows, fullOrderedMarkers, 'EN 1280 post-live continued');
    assertNoDuplicateUniqueLabels(liveContinuedEn1280.rows, uniqueSessionLabels, 'EN 1280 post-live continued');

    // Refresh activity button + full reload after live arrivals
    const beforePostLiveRefresh = proxy.taskQueryLog.filter((q) => q.order === 'finished' && !q.cursor).length;
    await page.locator('button[aria-label="Refresh activity"]').click();
    const postLiveRefDeadline = Date.now() + 20000;
    while (Date.now() < postLiveRefDeadline) {
      if (proxy.taskQueryLog.filter((q) => q.order === 'finished' && !q.cursor).length > beforePostLiveRefresh) break;
      await sleep(150);
    }
    await page.waitForTimeout(400);
    const liveRefreshedEn1280 = await readRecentRows(page);
    assert(
      liveRefreshedEn1280.rows.length === expectedRecentDomCountFinal,
      `EN 1280 post-live Refresh count ${liveRefreshedEn1280.rows.length} !== ${expectedRecentDomCountFinal}`,
    );
    assertExpectedMarkersInOrder(liveRefreshedEn1280.rows, fullOrderedMarkers, 'EN 1280 post-live Refresh');
    assertNoDuplicateUniqueLabels(liveRefreshedEn1280.rows, uniqueSessionLabels, 'EN 1280 post-live Refresh');

    observations.checks.en1280 = {
      needsYouCount,
      page1Count: page1En1280.rows.length,
      continuedCount: continuedEn1280.rows.length,
      refreshedCount: refreshedEn1280.rows.length,
      reloadedContinuedCount: reloadedContinued.rows.length,
      loadMoreClicks: loadMoreClicks1280,
      page1Order: page1OrderEn1280,
      overflowPage1: overflowEn1280Page1,
      overflowContinued: overflowEn1280Cont,
    };
    observations.checks.liveStream = {
      sseConnectCount: sseConnects.length,
      sawStreamLive,
      sawSessionDefaultsUpdated,
      liveArrivalPage1Count: liveRowsEn1280.rows.length,
      liveContinuedCount: liveContinuedEn1280.rows.length,
      liveRefreshedCount: liveRefreshedEn1280.rows.length,
      sseEventTypesSeen: [...new Set(proxy.sseEventLog.filter((e) => e.type).map((e) => e.type))],
      sessionDefaultsRequests: proxy.sessionDefaultsLog.length,
    };

    // 2. Narrow 390x844 (EN)
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${proxy.url}/activity`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(
      () => (document.querySelector('h1')?.textContent || '').includes('201'),
      null,
      { timeout: 30000 },
    );
    await expandRecent(page);
    const page1En390 = await readRecentRows(page);
    assertExpectedMarkersInOrder(page1En390.rows, page1OrderedMarkers, 'EN 390 page1');
    const overflowEn390Page1 = await checkHorizontalOverflow(page);
    assert(!overflowEn390Page1.horizontalOverflow, `Horizontal overflow on EN 390 page1: ${JSON.stringify(overflowEn390Page1)}`);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-390-page1.png'), fullPage: false });

    await loadAllRecentContinuationPages(page, proxy.taskQueryLog);
    const continuedEn390 = await readRecentRows(page);
    assert(
      continuedEn390.rows.length === expectedRecentDomCountFinal,
      `EN 390 continued count ${continuedEn390.rows.length} !== ${expectedRecentDomCountFinal}`,
    );
    assertExpectedMarkersInOrder(continuedEn390.rows, fullOrderedMarkers, 'EN 390 continued');
    assertNoDuplicateUniqueLabels(continuedEn390.rows, uniqueSessionLabels, 'EN 390 continued');
    const overflowEn390Cont = await checkHorizontalOverflow(page);
    assert(!overflowEn390Cont.horizontalOverflow, `Horizontal overflow on EN 390 continued: ${JSON.stringify(overflowEn390Cont)}`);
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'activity-en-390-continued.png'), fullPage: false });

    observations.checks.en390 = {
      page1Count: page1En390.rows.length,
      continuedCount: continuedEn390.rows.length,
      overflowPage1: overflowEn390Page1,
      overflowContinued: overflowEn390Cont,
    };

    // 3. Wide locale Greek (?locale=el) at 1280x800 and 390x844
    for (const [label, vp, shot] of [
      ['el1280', { width: 1280, height: 800 }, 'activity-el-1280-page1.png'],
      ['el390', { width: 390, height: 844 }, 'activity-el-390-page1.png'],
    ]) {
      await page.setViewportSize(vp);
      await page.goto(`${proxy.url}/activity?locale=el`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(
        () => (document.querySelector('h1')?.textContent || '').includes('201'),
        null,
        { timeout: 30000 },
      );
      await expandRecent(page);
      const rowsEl = await readRecentRows(page);
      assertExpectedMarkersInOrder(rowsEl.rows, page1OrderedMarkers, `${label} page1`);
      const ov = await checkHorizontalOverflow(page);
      assert(!ov.horizontalOverflow, `Horizontal overflow on ${label}: ${JSON.stringify(ov)}`);
      await page.screenshot({ path: path.join(EVIDENCE_DIR, shot), fullPage: false });
      observations.checks[label] = {
        page1Count: rowsEl.rows.length,
        overflow: ov,
      };
    }

    observations.browserErrors = browserErrors;
    assert(browserErrors.length === 0, `Browser errors observed: ${JSON.stringify(browserErrors)}`);

    fs.writeFileSync(
      path.join(EVIDENCE_DIR, 'observations.json'),
      JSON.stringify(observations, null, 2),
      'utf8',
    );
    fs.writeFileSync(
      path.join(EVIDENCE_DIR, 'phase-receipt.json'),
      JSON.stringify({ phase: 'assertions_passed_pre_teardown', completedAt: new Date().toISOString() }, null, 2),
      'utf8',
    );
    console.log('ACTIVITY_BACKLOG_PROOF_OK');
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
