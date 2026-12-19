// Send one plain request (CHECK_ASK) in the UI, answer each permission question the way a
// person would (approve for this conversation when offered, else approve once), wait for
// the turn to end, and capture the conversation and whatever the workbench shows. Run
// through scripts/cloud/ui_check.mjs:
//
//   CHECK_ASK="..." [CHECK_SESSION_PATH=/...] [CHECK_SETTLE_MS=...] \
//     node scripts/cloud/ui_check.mjs --label mq1 --steps docs/design/evidence/marimo-app-2026-12/checks/ask.mjs
//
// It prints {"session", "answered", "pages", "answer"} on stderr. The request is typed as
// given: it names no tool and no steps.
import { existsSync, readdirSync } from "node:fs";
import path from "node:path";

const MORE_APPROVE = /^More ways to approve$/i;
const APPROVE_SCOPE = /^(Approve for this conversation|Approve for this workspace)$/i;
const APPROVE_FALLBACK =
  /^(Approve once|Approve|Allow for this session|Allow for session|Allow for workspace|Allow for the rest of this script|Allow once)$/i;
const AGENT = `http://127.0.0.1:${process.env.AGENT_PORT || 8787}`;
const api = (endpoint) => fetch(`${AGENT}${endpoint}`).then((r) => r.json());

export function resolveChromiumExecutable() {
  if (process.env.CLIO_CHROMIUM_EXECUTABLE && existsSync(process.env.CLIO_CHROMIUM_EXECUTABLE)) {
    return process.env.CLIO_CHROMIUM_EXECUTABLE;
  }
  const bases = [process.env.PLAYWRIGHT_BROWSERS_PATH, "/opt/pw-browsers"].filter(Boolean);
  const candidates =
    process.platform === "win32"
      ? ["chrome-win64/chrome.exe", "chrome-win/chrome.exe"]
      : ["chrome-linux64/chrome", "chrome-linux/chrome"];
  for (const base of bases) {
    if (!existsSync(base)) continue;
    if (process.platform !== "win32" && existsSync(path.join(base, "chromium"))) {
      return path.join(base, "chromium");
    }
    const dirs = readdirSync(base)
      .filter((d) => /^chromium-\d+$/.test(d))
      .sort()
      .reverse();
    for (const d of dirs) {
      for (const sub of candidates) {
        const exe = path.join(base, d, sub);
        if (existsSync(exe)) return exe;
      }
    }
  }
  return undefined;
}

export async function launchChromium(chromium, options = {}) {
  const executablePath = resolveChromiumExecutable();
  try {
    return await chromium.launch({
      headless: true,
      ...options,
      ...(executablePath ? { executablePath } : {}),
    });
  } catch {
    return await chromium.launch({ headless: true, ...options });
  }
}

async function answer(page, shot, answered) {
  const more = page.getByRole("button", { name: MORE_APPROVE });
  const fallback = page.getByRole("button", { name: APPROVE_FALLBACK });
  const hasMore = (await more.count()) > 0;
  const hasFallback = (await fallback.count()) > 0;
  if (!hasMore && !hasFallback) return false;

  const text = (await page.locator("body").innerText()).slice(-1500);
  const anchor = hasMore ? more.first() : fallback.first();
  await anchor.scrollIntoViewIfNeeded().catch(() => {});
  if (answered.length < 6) await shot(`question-${answered.length + 1}`);

  let clicked = false;
  if (hasMore) {
    await more.first().click();
    const item = page.locator('[role="menuitem"]').filter({ hasText: APPROVE_SCOPE });
    await item.first().waitFor({ state: "visible", timeout: 2000 }).catch(() => {});
    if ((await item.count()) > 0) {
      await item.first().click();
      clicked = true;
    } else {
      await page.keyboard.press("Escape").catch(() => {});
    }
  }
  if (!clicked && (await fallback.count()) > 0) {
    const picker = page.getByRole("combobox", { name: "Permission duration" }).first();
    if (await picker.count()) {
      await picker.click();
      await page.getByRole("option", { name: "This session" }).click().catch(() => {});
    }
    await fallback.first().click();
    clicked = true;
  }
  if (!clicked) return false;

  answered.push(
    text
      .split("\n")
      .filter((line) => line.trim())
      .slice(-12, -1)
      .join(" / ")
      .slice(0, 300),
  );
  await page.waitForTimeout(1500);
  return true;
}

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
    if (await answer(page, shot, answered)) {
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
