// Real CLIO Web browser steps for e2e/test_ui_answered_add.py.
// Driven through scripts/cloud/ui_check.mjs in three independent cold browser launches:
//   - phase1: send Turn 1, confirm 1 pending Add card, click Add once, verify skill marker used
//   - phase2: after server restart #1 + cold browser, verify resolved Add + 0 pending cards,
//             download real Web native HTML export (pre-rewind), open it offline, send Turn 2,
//             approve optional permission card, and rewind to Turn 1 via Web UI
//   - phase3: after server restart #2 + cold browser, verify retained resolved Add + 0 pending
//             cards + discarded content absent, download real Web native HTML export (post-rewind),
//             and open it offline.

import { writeFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const agentUrl = process.env.E2E_AGENT_URL || "";
const authToken = process.env.E2E_AUTH_TOKEN || "";
const phase = process.env.E2E_PHASE || "";
const pluginId = process.env.E2E_PLUGIN_ID || "inert-checklist";
const skillMarker = process.env.E2E_MARKER || "";
const discardedMarker = process.env.E2E_DISCARDED_MARKER || "";
const stateFile = process.env.E2E_STATE_FILE || "";
const exportHtmlPath = process.env.E2E_EXPORT_HTML_PATH || "";
const sessionIdEnv = process.env.E2E_SESSION_ID || "";

function authHeaders() {
  return authToken ? { Authorization: `Bearer ${authToken}` } : {};
}

async function apiGet(relPath) {
  const resp = await fetch(`${agentUrl}${relPath}`, { headers: authHeaders() });
  if (!resp.ok) throw new Error(`GET ${relPath} failed: HTTP ${resp.status}`);
  return resp.json();
}

async function waitSessionIdle(sid, timeoutMs = 180000, onTick = null) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (onTick) await onTick();
    const row = await apiGet(`/v1/sessions/${encodeURIComponent(sid)}`).catch(() => ({}));
    if (row.status === "idle") return row;
    await new Promise((r) => setTimeout(r, 800));
  }
  throw new Error(`Session ${sid} did not become idle within ${timeoutMs}ms`);
}

async function downloadHtmlViaWebMenu(page, outPath) {
  const menu = page.locator('[role="menu"]').first();
  await page.keyboard.press("Alt+.");
  const openedByKey = await menu
    .waitFor({ state: "visible", timeout: 4000 })
    .then(() => true)
    .catch(() => false);
  if (!openedByKey) {
    const triggers = page.locator('header button[aria-haspopup="menu"]');
    const count = await triggers.count();
    let opened = false;
    for (let i = count - 1; i >= 0; i -= 1) {
      await triggers.nth(i).click();
      const vis = await menu
        .waitFor({ state: "visible", timeout: 3000 })
        .then(() => true)
        .catch(() => false);
      if (vis) {
        const hasExport = await menu.getByRole("menuitem", { name: /^Export/i }).count();
        if (hasExport > 0) {
          opened = true;
          break;
        }
        await page.keyboard.press("Escape");
      }
    }
    if (!opened) throw new Error("Could not open conversation actions menu with Export item");
  }

  const exportItem = page.getByRole("menuitem", { name: /^Export/i }).first();
  await exportItem.waitFor({ state: "visible", timeout: 10000 });
  await exportItem.hover();
  await exportItem.click().catch(() => {});

  const downloadItem = page.getByRole("menuitem", { name: /Download HTML/i }).first();
  await downloadItem.waitFor({ state: "visible", timeout: 15000 });

  const downloadPromise = page.waitForEvent("download", { timeout: 120000 });
  await downloadItem.click();
  const download = await downloadPromise;
  await download.saveAs(outPath);
  return download.suggestedFilename();
}

async function verifyOfflineHtml(context, htmlPath, expect, shot, { mustContain, mustNotContain }) {
  const offline = await context.newPage();
  const offlineErrors = [];
  offline.on("pageerror", (err) => offlineErrors.push(String(err)));
  try {
    await offline.goto(pathToFileURL(path.resolve(htmlPath)).href, {
      waitUntil: "networkidle",
      timeout: 60000,
    });
    await expect(offline.getByText(mustContain).first()).toBeVisible({ timeout: 30000 });
    await expect(
      offline.locator('[data-interaction-kind="connector_setup"][data-intent="add_plugin"]'),
    ).toHaveCount(0);
    await expect(
      offline.locator('[data-slot="connector-setup-activity"][data-interaction-kind="connector_setup"]'),
    ).toHaveCount(1);
    await expect(
      offline
        .locator('[data-slot="connector-setup-activity"][data-interaction-kind="connector_setup"]')
        .first(),
    ).toContainText(/added/i);
    if (mustNotContain) {
      await expect(offline.getByText(mustNotContain)).toHaveCount(0);
    }
    if (offlineErrors.length > 0) {
      throw new Error(`Offline HTML page errors: ${offlineErrors.join("; ")}`);
    }
    await offline.screenshot({
      path: path.join(path.dirname(htmlPath), `${phase}-offline-html.png`),
      fullPage: false,
    });
  } finally {
    await offline.close();
  }
}

export default async function (page, shot, { expect }) {
  if (!agentUrl || !phase || !skillMarker) {
    throw new Error("Missing required E2E_* environment variables");
  }

  if (phase === "phase1") {
    const composer = page.locator('[data-slot="clio-composer"] [contenteditable="true"]').first();
    await expect(composer).toBeEditable({ timeout: 60000 });

    const posted = page.waitForRequest(
      (r) => r.method() === "POST" && /\/v1\/sessions\/[^/]+\/messages$/.test(r.url()),
      { timeout: 60000 },
    );
    await composer.click();
    await page.keyboard.type("Please offer and load the inert checklist guide.");
    await page.keyboard.press("Enter");
    const req = await posted;
    const sid = new URL(req.url()).pathname.split("/")[3];
    const sess = await apiGet(`/v1/sessions/${encodeURIComponent(sid)}`);
    const workspaceId = sess.workspace_id || "ws_default";

    // Confirm exactly one pending Add card renders in CLIO Web.
    const card = page.locator(
      `[data-interaction-kind="connector_setup"][data-intent="add_plugin"][data-plugin="${pluginId}"]`,
    );
    await expect(card).toBeVisible({ timeout: 120000 });
    await expect(card).toHaveCount(1);
    await expect(
      page.locator('[data-interaction-kind="connector_setup"][data-intent="add_plugin"]'),
    ).toHaveCount(1);

    // Cross-check pending interaction via live API before clicking Add.
    const livePending = await apiGet(`/v1/sessions/${encodeURIComponent(sid)}/interactions`);
    const pendingAdds = (livePending.interactions || []).filter(
      (row) => row.kind === "connector_setup" && row.status === "pending",
    );
    if (pendingAdds.length !== 1) {
      throw new Error(`Expected 1 pending connector_setup card, got ${pendingAdds.length}`);
    }
    const pendingInteractionId = pendingAdds[0].id;
    await shot("pending-add-card");

    // Click Add ONCE through the real Web UI button.
    const addButton = card.getByRole("button", { name: /^Add$/ });
    await expect(addButton).toBeEnabled({ timeout: 15000 });
    await addButton.click();

    // Pending card resolves, turn finishes, and the newly added skill marker appears in reply.
    await expect(card).toHaveCount(0, { timeout: 60000 });
    await waitSessionIdle(sid, 180000);
    await expect(page.getByText(skillMarker).first()).toBeVisible({ timeout: 60000 });

    const activity = page.locator(
      '[data-slot="connector-setup-activity"][data-interaction-kind="connector_setup"]',
    );
    await expect(activity).toHaveCount(1, { timeout: 30000 });
    await expect(activity.first()).toContainText(/added/i);
    await shot("after-add-and-skill-used");

    writeFileSync(
      stateFile,
      JSON.stringify({ sid, workspaceId, pendingInteractionId }, null, 2),
      "utf-8",
    );
    return;
  }

  if (phase === "phase2") {
    const sid = sessionIdEnv;
    if (!sid || !exportHtmlPath || !discardedMarker) {
      throw new Error("phase2 requires E2E_SESSION_ID, E2E_EXPORT_HTML_PATH, E2E_DISCARDED_MARKER");
    }

    // After full server restart #1 + cold browser launch:
    await expect(page.getByText(skillMarker).first()).toBeVisible({ timeout: 60000 });
    await expect(
      page.locator('[data-interaction-kind="connector_setup"][data-intent="add_plugin"]'),
    ).toHaveCount(0);
    const activity = page.locator(
      '[data-slot="connector-setup-activity"][data-interaction-kind="connector_setup"]',
    );
    await expect(activity).toHaveCount(1, { timeout: 30000 });
    await expect(activity.first()).toContainText(/added/i);
    await shot("cold-reload-after-restart");

    // Download the real Web UI native HTML export before Turn 2 and verify offline rendering.
    const filename = await downloadHtmlViaWebMenu(page, exportHtmlPath);
    await verifyOfflineHtml(page.context(), exportHtmlPath, expect, shot, {
      mustContain: skillMarker,
      mustNotContain: null,
    });

    // Record Turn 1 assistant message ID so we can rewind back to it after Turn 2.
    const msgsBeforeTurn2 = await apiGet(`/v1/sessions/${encodeURIComponent(sid)}/messages`);
    const turn1Assistant = (msgsBeforeTurn2.messages || []).find((m) => m.role === "assistant");
    if (!turn1Assistant) throw new Error("Could not find Turn 1 assistant message");

    // Send Turn 2 (synthetic workspace file edit).
    const composer = page.locator('[data-slot="clio-composer"] [contenteditable="true"]').first();
    await expect(composer).toBeEditable({ timeout: 30000 });
    const postedTurn2 = page.waitForResponse(
      (r) =>
        r.request().method() === "POST" && /\/v1\/sessions\/[^/]+\/messages$/.test(r.url()),
      { timeout: 60000 },
    );
    await composer.click();
    await page.keyboard.type("Please write the synthetic post-add note.");
    await page.keyboard.press("Enter");
    const turn2Resp = await postedTurn2;
    if (!turn2Resp.ok()) {
      throw new Error(`Turn 2 POST /messages failed: HTTP ${turn2Resp.status()}`);
    }

    // Approve the real Web permission card ("Approve once") if prompted, and wait until
    // Turn 2's reply containing discardedMarker is rendered and the session is idle.
    let permissionApproved = false;
    const turn2Deadline = Date.now() + 180000;
    while (Date.now() < turn2Deadline) {
      if (!permissionApproved) {
        const permCard = page.locator('[data-interaction-kind="permission"]').first();
        if ((await permCard.count()) > 0 && (await permCard.isVisible().catch(() => false))) {
          const allowBtn = permCard
            .getByRole("button", { name: /^(Approve|Allow)( once)?$/i })
            .first();
          if (await allowBtn.isVisible().catch(() => false)) {
            await allowBtn.click();
            permissionApproved = true;
          }
        }
      }
      const markerVisible = await page
        .getByText(discardedMarker)
        .first()
        .isVisible()
        .catch(() => false);
      if (markerVisible) {
        const row = await apiGet(`/v1/sessions/${encodeURIComponent(sid)}`).catch(() => ({}));
        if (row.status === "idle") break;
      }
      await new Promise((r) => setTimeout(r, 800));
    }

    await expect(page.getByText(discardedMarker).first()).toBeVisible({ timeout: 15000 });
    await shot("turn2-synthetic-edit-complete");

    // Rewind to Turn 1 assistant message through the real CLIO Web rewind control.
    const targetRow = page.locator(`#message-${turn1Assistant.id}`).first();
    await expect(targetRow).toBeVisible({ timeout: 30000 });
    await targetRow.hover();
    const rewindBtn = targetRow.getByRole("button", { name: /Rewind to here/i }).first();
    await expect(rewindBtn).toBeVisible({ timeout: 15000 });
    await rewindBtn.click();

    const confirmBtn = page.getByRole("button", { name: /Remove later messages/i }).first();
    await expect(confirmBtn).toBeVisible({ timeout: 15000 });
    await confirmBtn.click();

    // Confirm Turn 2 disappears from UI while Turn 1 and resolved Add remain.
    await expect(page.getByText(discardedMarker)).toHaveCount(0, { timeout: 60000 });
    await expect(page.getByText(skillMarker).first()).toBeVisible({ timeout: 30000 });
    await expect(
      page.locator('[data-interaction-kind="connector_setup"][data-intent="add_plugin"]'),
    ).toHaveCount(0);
    await expect(activity).toHaveCount(1, { timeout: 30000 });
    await shot("after-rewind-live");

    writeFileSync(
      stateFile,
      JSON.stringify(
        {
          preRewindExportFilename: filename,
          turn1AssistantId: turn1Assistant.id,
          permissionApproved,
        },
        null,
        2,
      ),
      "utf-8",
    );
    return;
  }

  if (phase === "phase3") {
    if (!exportHtmlPath || !discardedMarker) {
      throw new Error("phase3 requires E2E_EXPORT_HTML_PATH and E2E_DISCARDED_MARKER");
    }

    // After full server restart #2 + cold browser launch post-rewind:
    await expect(page.getByText(skillMarker).first()).toBeVisible({ timeout: 60000 });
    await expect(page.getByText(discardedMarker)).toHaveCount(0);
    await expect(
      page.locator('[data-interaction-kind="connector_setup"][data-intent="add_plugin"]'),
    ).toHaveCount(0);
    const activity = page.locator(
      '[data-slot="connector-setup-activity"][data-interaction-kind="connector_setup"]',
    );
    await expect(activity).toHaveCount(1, { timeout: 30000 });
    await expect(activity.first()).toContainText(/added/i);
    await shot("post-rewind-cold-reload");

    // Download the real Web UI native HTML export post-rewind and verify offline rendering.
    const filename = await downloadHtmlViaWebMenu(page, exportHtmlPath);
    await verifyOfflineHtml(page.context(), exportHtmlPath, expect, shot, {
      mustContain: skillMarker,
      mustNotContain: discardedMarker,
    });

    writeFileSync(stateFile, JSON.stringify({ postRewindExportFilename: filename }, null, 2), "utf-8");
    return;
  }

  throw new Error(`Unknown E2E_PHASE: ${phase}`);
}
