// Send one plain request (CHECK_ASK) in the UI, answer each permission question the way a
// person would (allow, for the session), wait for the turn to end, and capture the
// conversation and whatever the workbench shows. Run through scripts/cloud/ui_check.mjs:
//
//   CHECK_ASK="..." [CHECK_SESSION_PATH=/...] [CHECK_SETTLE_MS=...] \
//     node scripts/cloud/ui_check.mjs --label mq1 --steps docs/design/evidence/<this folder>/ask.mjs
//
// UNFINISHED: the UI's approval card has the buttons "Approve once" and "More ways to
// approve" (menu items "Approve for this conversation", "Approve for this workspace"). The
// ALLOW pattern below does not match them, so the first run of MQ1 sat at its first
// question. Whoever continues changes the pattern and the duration choice to those names.
// It prints {"session", "answered", "pages", "answer"} on stderr. The request is typed as
// given: it names no tool and no steps.
const ALLOW =
  /^(Allow once|Allow for session|Allow for workspace|Allow for the rest of this script)$/;
const AGENT = `http://127.0.0.1:${process.env.AGENT_PORT || 8787}`;
const api = (path) => fetch(`${AGENT}${path}`).then((r) => r.json());

export default async function (page, shot) {
  const ask = process.env.CHECK_ASK;
  const settle = Number(process.env.CHECK_SETTLE_MS || 1500000);
  if (process.env.CHECK_SESSION_PATH) {
    await page.goto(new URL(process.env.CHECK_SESSION_PATH, page.url()).toString());
    await page.waitForTimeout(5000);
  }
  const posted = page.waitForRequest(
    (r) => r.method() === "POST" && /\/v1\/sessions\/[^/]+\/messages$/.test(r.url()),
    { timeout: 60000 },
  );
  const composer = page.locator('textarea, [contenteditable="true"]').first();
  await composer.click();
  await page.keyboard.type(ask);
  await page.keyboard.press("Enter");
  const sid = new URL((await posted).url()).pathname.split("/")[3];
  const deadline = Date.now() + settle;
  await page.waitForTimeout(4000);
  const answered = [];
  let idleFor = 0;
  while (Date.now() < deadline) {
    const allow = page.getByRole("button", { name: ALLOW });
    if (await allow.count()) {
      const text = (await page.locator("body").innerText()).slice(-1500);
      await allow.first().scrollIntoViewIfNeeded().catch(() => {});
      if (answered.length < 6) await shot(`question-${answered.length + 1}`);
      const picker = page.getByRole("combobox", { name: "Permission duration" }).first();
      if (await picker.count()) {
        await picker.click();
        await page.getByRole("option", { name: "This session" }).click().catch(() => {});
      }
      await page.getByRole("button", { name: ALLOW }).first().click();
      answered.push(text.split("\n").filter((line) => line.trim()).slice(-12, -1).join(" / ").slice(0, 300));
      await page.waitForTimeout(1500);
      idleFor = 0;
      continue;
    }
    const state = await api(`/v1/sessions/${sid}`).catch(() => ({}));
    idleFor = state.status === "idle" ? idleFor + 1 : 0;
    if (idleFor >= 3) break;
    await page.waitForTimeout(2000);
  }
  await page.waitForTimeout(2500);
  await shot("turn-ended");
  const answer = await page
    .locator('[data-slot="message-response"], [data-role="assistant"]')
    .last()
    .innerText()
    .catch(() => "");
  const pages = await api(`/v1/sessions/${sid}/browser/pages`).catch(() => ({}));
  console.error(
    JSON.stringify(
      {
        session: sid,
        url: page.url(),
        timed_out: Date.now() >= deadline,
        answered,
        pages: (pages.pages || []).map((p) => ({
          id: p.id,
          label: p.label,
          presentation: p.presentation,
          url: p.url.replace(/access_token=[^&]+/, "access_token=<token>"),
          title: p.title,
        })),
        answer: answer.slice(0, 4000),
      },
      null,
      1,
    ),
  );
}
