#!/usr/bin/env node
// Drive the gact-tui web UI in headless Chromium and capture what it shows.
//
// Run from the repository root after `bash scripts/cloud/stack.sh start`:
//
//   node scripts/cloud/ui_check.mjs                         # connect, screenshot the workspace
//   node scripts/cloud/ui_check.mjs --send "List the plugins you have"
//   node scripts/cloud/ui_check.mjs --steps scripts/cloud/checks/runs_view.mjs
//   node scripts/cloud/ui_check.mjs --label plugins --width 390 --height 844   # phone width
//   node scripts/cloud/ui_check.mjs --width 390 --height 844 --touch --steps FILE  # touch device
//   node scripts/cloud/ui_check.mjs --scale 2 --width 1440 --height 1000 --steps FILE  # docs capture
//
// --video records the whole session to .cloud-run/shots/<label>.webm (live updates,
// not just stills).
//
// --steps names a module whose default export is `async (page, shot, { expect }) => {}`; call
// `await shot("name")` to capture a screenshot at any point. Screenshots land in
// .cloud-run/shots/<label>-<n>-<name>.png, and the script prints their paths, the
// browser console errors and any failed requests so the agent can read the images
// with its file reader and check the run for errors. --touch gives the page a touch
// screen and mobile emulation (`hasTouch`, `isMobile`) so steps can use `locator.tap()`.
//
// CLIO answers only with its access key. The script finds the key of a CLIO this account runs;
// for another one, give --ui the link `clio-agent web-link` prints, as a person would open it.
//
// The browser starts with --agent already remembered as the UI's service, so the UI never
// tries the product default address first, and with software WebGL (SwiftShader) for
// views such as Mol* and trame; checks/apps/webgl.mjs reports what it can draw.

import { createRequire } from "node:module";
import { existsSync, mkdirSync, readdirSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { accessKey, keyOfPage, signInPages } from "./access_key.mjs"; // signs the steps' own fetch calls too

const root = process.env.CLAUDE_PROJECT_DIR || process.cwd();
// CLIO_UI_DIR names another gact-tui checkout, as it does for stack.sh.
const web = path.join(process.env.CLIO_UI_DIR || path.join(root, "external/gact-tui"), "web");
const require = createRequire(path.join(web, "package.json"));
const { chromium, expect } = require("@playwright/test");

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : fallback;
};
const uiUrl = opt("ui", process.env.UI_URL || `http://127.0.0.1:${process.env.UI_PORT || 5173}/`);
const agentUrl = opt("agent", `http://127.0.0.1:${process.env.AGENT_PORT || 8787}`);
const label = opt("label", "ui");
const width = Number(opt("width", 1440));
const height = Number(opt("height", 900));
// --scale: device pixels per CSS pixel; 2 for screenshots people will read (docs), 1 otherwise.
const scale = Number(opt("scale", 1));
const send = opt("send", null);
const stepsFile = opt("steps", null);
const settleMs = Number(opt("settle", 60000));
// --video: record the whole session as <label>.webm in the shots folder (live updates).
const video = args.includes("--video");
// --touch: a touch device (hasTouch, isMobile), so steps can tap and drag with real touches.
const touch = args.includes("--touch");
// --theme light|dark: the UI's stored theme choice before the first load, as its own
// switch saves it (theme/preference.ts), so the app and its views start in that theme.
const theme = opt("theme", null);

const linked = new URL(uiUrl).hash.startsWith("#sign-in=");
if (!linked && !accessKey(agentUrl)) {
  const answer = await fetch(`${agentUrl}/v1/sessions?limit=1`).catch(() => null);
  if (answer?.status === 401) {
    console.error(
      `ui_check: the CLIO at ${agentUrl} answers only with its access key, and this account has no ` +
        "record of it. Pass --ui with the link `clio-agent web-link` prints there, or set CLIO_GACT_BEARER_TOKEN.",
    );
    process.exit(1);
  }
}

function chromiumPath() {
  if (process.env.CLIO_CHROMIUM_EXECUTABLE && existsSync(process.env.CLIO_CHROMIUM_EXECUTABLE)) {
    return process.env.CLIO_CHROMIUM_EXECUTABLE;
  }
  const bases = [process.env.PLAYWRIGHT_BROWSERS_PATH, "/opt/pw-browsers"].filter(Boolean);
  const subs =
    process.platform === "win32"
      ? ["chrome-win64/chrome.exe", "chrome-win/chrome.exe"]
      : ["chrome-linux64/chrome", "chrome-linux/chrome"];
  for (const base of bases) {
    if (!existsSync(base)) continue;
    // The image links its browser here; older images only have versioned dirs.
    if (process.platform !== "win32" && existsSync(path.join(base, "chromium"))) {
      return path.join(base, "chromium");
    }
    const dirs = readdirSync(base)
      .filter((d) => /^chromium-\d+$/.test(d))
      .sort();
    for (const d of dirs.reverse()) {
      for (const sub of subs) {
        const exe = path.join(base, d, sub);
        if (existsSync(exe)) return exe;
      }
    }
  }
  return undefined;
}

const shotsDir = path.join(root, ".cloud-run/shots");
mkdirSync(shotsDir, { recursive: true });

// Mol* and trame's local view draw with WebGL. Headless Chromium 153 here falls back to
// SwiftShader (WebGL 1 and 2) on its own; Chrome is deprecating that automatic fallback,
// so the software renderer is asked for explicitly (apps ledger, grounds).
const launchArgs = ["--enable-unsafe-swiftshader"];
let browser;
try {
  browser = await chromium.launch({
    args: launchArgs,
    ...(process.env.CLIO_CHROMIUM_EXECUTABLE
      ? { executablePath: process.env.CLIO_CHROMIUM_EXECUTABLE }
      : {}),
  });
} catch {
  const exe = chromiumPath();
  browser = await chromium.launch({ args: launchArgs, ...(exe ? { executablePath: exe } : {}) });
}
const context = await browser.newContext({
  viewport: { width, height },
  deviceScaleFactor: scale,
  ...(theme ? { colorScheme: theme === "dark" ? "dark" : "light" } : {}),
  ...(touch ? { hasTouch: true, isMobile: true } : {}),
  ...(video ? { recordVideo: { dir: path.join(root, ".cloud-run/video-tmp"), size: { width, height } } } : {}),
});
await signInPages(context, agentUrl);
// Start the UI already pointed at this stack's agent: seed the remembered service before
// the first load, so the UI never tries the product default address (127.0.0.1:17800)
// first. Only the UI's own origin is touched, and a service a step file saved is kept.
await context.addInitScript(
  ([origin, endpoint]) => {
    if (window.location.origin !== origin) return;
    try {
      if (!window.localStorage.getItem("clio.recent-connections")) {
        window.localStorage.setItem("clio.recent-connections", JSON.stringify([{ endpoint, label: "cloud" }]));
      }
    } catch {
      // Storage refused (opaque origin): the connect form below still handles it.
    }
  },
  [new URL(uiUrl).origin, agentUrl],
);
if (theme) {
  await context.addInitScript(
    ([origin, choice]) => {
      if (window.location.origin !== origin) return;
      try {
        const record = JSON.parse(window.localStorage.getItem("clio.appearance.v1") || "{}");
        window.localStorage.setItem("clio.appearance.v1", JSON.stringify({ ...record, theme: choice }));
      } catch {
        // Storage refused: the UI keeps its default theme.
      }
    },
    [new URL(uiUrl).origin, theme],
  );
}
const page = await context.newPage();
const consoleErrors = [];
const failedRequests = [];
page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text().slice(0, 300)));
page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${String(e).slice(0, 300)}`));
// Polling requests cancelled by navigation or browser shutdown report ERR_ABORTED; they are not failures.
page.on("requestfailed", (r) => {
  const reason = r.failure()?.errorText ?? "";
  if (!reason.includes("ERR_ABORTED")) failedRequests.push(`${r.method()} ${r.url()} ${reason}`);
});
page.on("response", (r) => {
  if (r.status() >= 400 && r.url().startsWith(agentUrl)) {
    failedRequests.push(`${r.request().method()} ${r.url()} HTTP ${r.status()}`);
  }
});

let n = 0;
const shots = [];
const shot = async (name) => {
  n += 1;
  const file = path.join(shotsDir, `${label}-${n}-${name}.png`);
  await page.screenshot({ path: file, fullPage: false });
  shots.push(file);
  return file;
};

// `timeout 100 node ui_check.mjs` ends it with SIGTERM, on which Playwright closes the browser:
// say that, not that the page or the browser died.
let stopped = false;
process.once("SIGTERM", () => {
  stopped = true;
});

try {
  // The app keeps its event streams open, so its network is never idle: what tells that it is
  // there is the form or the workspace appearing below.
  await page.goto(uiUrl, { waitUntil: "domcontentloaded", timeout: 120000 });

  // First run shows the "Add an agent service" form; later runs restore the saved service.
  // The form's address starts empty, so it is always filled with --agent.
  const name = page.locator("#endpoint");
  const composer = page.locator('textarea, [contenteditable="true"]').first();
  // Wait for whichever renders: the connect form (first run) or a restored workspace.
  const first = await Promise.race([
    name.waitFor({ timeout: 120000 }).then(() => "form"),
    composer.waitFor({ timeout: 120000 }).then(() => "workspace"),
  ]).catch(() => "neither");
  if (first === "neither") throw new Error("the UI showed neither the connect form nor a workspace");
  if (first === "form") {
    await name.fill(agentUrl);
    await page.locator("#service-name").fill("cloud").catch(() => {});
    await page.getByRole("button", { name: /Connect/ }).click();
    await name.waitFor({ state: "hidden", timeout: 30000 }).catch(() => {
      throw new Error(`could not connect to ${agentUrl}; is the stack running?`);
    });
  }
  await expect(composer).toBeEditable({ timeout: 60000 });
  if (linked) await keyOfPage(page, agentUrl);
  await shot("connected");

  if (send) {
    // The UI posts the message to /v1/sessions/<id>/messages; the turn has finished when
    // the agent reports that session idle again. Give up after --settle ms.
    const posted = page
      .waitForRequest((r) => r.method() === "POST" && /\/v1\/sessions\/[^/]+\/messages$/.test(r.url()), {
        timeout: 30000,
      })
      .catch(() => null);
    await composer.click();
    await page.keyboard.type(send);
    await page.keyboard.press("Enter");
    const request = await posted;
    const sid = request ? new URL(request.url()).pathname.split("/")[3] : "";
    const deadline = Date.now() + settleMs;
    while (sid && Date.now() < deadline) {
      await page.waitForTimeout(1000);
      const state = await fetch(`${agentUrl}/v1/sessions/${sid}`).then((r) => r.json()).catch(() => ({}));
      if (state.status === "idle") break;
    }
    if (!sid) consoleErrors.push("ui_check: the UI posted no message to the agent");
    await page.waitForTimeout(1000);
    await shot("after-send");
  }

  if (stepsFile) {
    const mod = await import(pathToFileURL(path.resolve(stepsFile)).href);
    await mod.default(page, shot, { expect });
  }
} catch (error) {
  const what = error.message.split("\n")[0];
  consoleErrors.push(
    stopped ? `ui_check: stopped from outside (SIGTERM, a time limit?) during ${what}` : `ui_check: ${what}`,
  );
  await shot("failure").catch(() => {});
  process.exitCode = 1;
} finally {
  const recording = video && browser.isConnected() ? page.video() : null;
  await context.close().catch(() => {}); // flushes the recording
  if (recording) {
    const file = path.join(shotsDir, `${label}.webm`);
    await recording.saveAs(file);
    await recording.delete();
    shots.push(file);
  }
  await browser.close();
}

// A Docker network created or removed on this machine (another stack's containers) makes
// Chromium abort every request in flight with ERR_NETWORK_CHANGED. That is the shared
// machine, not the UI: say so, so the run is repeated rather than debugged.
const networkChanged = failedRequests.some((r) => r.includes("ERR_NETWORK_CHANGED"));
if (networkChanged) {
  console.error("ui_check: the host's network changed during the run (ERR_NETWORK_CHANGED); run it again");
}
console.log(JSON.stringify({ shots, consoleErrors, failedRequests, ...(networkChanged ? { networkChanged } : {}) }, null, 2));
