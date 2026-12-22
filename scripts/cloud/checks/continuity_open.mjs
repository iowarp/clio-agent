// Reopen conversations after a restart or update (the continuity grid,
// scripts/acceptance/continuity_check.py) and capture each one as a person sees it.
//
//   CC_WORKSPACE=ws_default CC_SESSIONS=sess_a,sess_b node scripts/cloud/ui_check.mjs \
//     --steps scripts/cloud/checks/continuity_open.mjs --label cc-A
//
// For each conversation it prints the title, the reply-failure lines it shows ("This reply
// didn't load", "This reply didn't finish", "This reply was interrupted") with the reason
// line under each, and whether the composer is editable. With CC_ASK set it also sends
// that text in the last conversation and captures the answer. With CC_REOPEN=1 it presses
// the newest view's Reopen and reports the app frames that load.
export default async function (page, shot, { expect }) {
  const ws = process.env.CC_WORKSPACE || "ws_default";
  const sessions = (process.env.CC_SESSIONS || "").split(",").filter(Boolean);
  const report = [];
  for (const [i, sid] of sessions.entries()) {
    const url = new URL(`/workspaces/${ws}/sessions/${sid}`, page.url()).toString();
    const history = page
      .waitForResponse(
        (r) => r.request().method() === "GET" && r.url().includes(`/v1/sessions/${sid}/messages`),
        { timeout: 60000 },
      )
      .catch(() => null);
    // Navigate inside the app after the first load: a full reload per conversation makes
    // the dev server's module graph exhaust the headless browser.
    if (i === 0) await page.goto(url);
    else
      await page.evaluate((target) => {
        window.history.pushState({}, "", target);
        window.dispatchEvent(new PopStateEvent("popstate"));
      }, url);
    await history;
    const composer = page.locator('[data-slot="clio-composer"] [contenteditable="true"]').first();
    const missing = page.getByText(/not found|couldn.t (load|open)/i).first();
    await expect(composer.or(missing)).toBeVisible({ timeout: 60000 });
    await expect(page.getByText("Syncing history…")).toHaveCount(0, { timeout: 60000 });
    const body = await page.locator("body").innerText();
    const lines = body.split("\n").map((l) => l.trim()).filter(Boolean);
    const failures = [];
    lines.forEach((line, i) => {
      if (/^This reply (didn.t load|didn.t finish|was interrupted)/.test(line))
        failures.push(`${line} | ${lines[i + 1] || ""}`);
    });
    report.push({
      sid,
      failures,
      composerEditable: (await composer.count()) ? await composer.isEditable() : false,
      notFound: /not found|couldn.t (load|open)/i.test(body),
    });
    // The newest turns are what a reopened conversation shows first.
    await shot(sid);
    if (process.env.CC_REOPEN === "1") {
      // A view the restart closed comes back on Reopen (an app view's own frame).
      const reopen = page.getByRole("button", { name: /^Reopen$/ });
      const views = await reopen.count();
      const appFrames = () => page.frames().filter((f) => /\/mcp-apps\/[^/]+\/sandbox/.test(f.url()));
      if (views) {
        await reopen.last().scrollIntoViewIfNeeded().catch(() => undefined);
        await reopen.last().click().catch(() => undefined);
        // Zero frames is a result to report, so the wait ends without failing.
        await expect
          .poll(() => appFrames().length, { timeout: 60000 })
          .toBeGreaterThan(0)
          .catch(() => undefined);
      }
      const frames = appFrames();
      report.at(-1).reopen = { buttons: views, appFrames: frames.length };
      await shot(`${sid}-reopened`);
    }
  }
  if (process.env.CC_ASK && sessions.length) {
    const composer = page.locator('[data-slot="clio-composer"] [contenteditable="true"]').first();
    await composer.click();
    await page.keyboard.type(process.env.CC_ASK);
    await page.keyboard.press("Enter");
    // The turn is over when the composer's Stop button has come and gone.
    const stop = page.locator('[data-slot="clio-composer"]').getByRole("button", { name: "Stop" });
    await expect(stop.first()).toBeVisible({ timeout: 30000 }).catch(() => undefined);
    await expect(stop).toHaveCount(0, { timeout: Number(process.env.CC_ASK_WAIT || 180000) });
    await shot("answer");
  }
  console.log(JSON.stringify({ continuity: report }, null, 2));
}
