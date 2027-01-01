// Import for effect: `fetch` calls to a CLIO on this computer carry its access key.
//
// CLIO answers every caller only with its key. CLIO_GACT_BEARER_TOKEN names it, else it is read
// from the record the server on that port publishes for this account. The UI's own server
// (serve_web_build.mjs) forwards to AGENT_PORT, so its /v1 takes that server's key.
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const agentPort = String(process.env.AGENT_PORT || 8787);
const uiPorts = new Set([String(process.env.UI_PORT || 5173), "4174"]);
const keys = new Map();

/** The port of the CLIO behind `url`. */
const portOf = (url) => {
  const own = new URL(url).port || "80";
  return uiPorts.has(own) ? agentPort : own;
};

/** The access key of the CLIO behind `url`, or "" when this account has no record of one. */
export function accessKey(url) {
  if (process.env.CLIO_GACT_BEARER_TOKEN) return process.env.CLIO_GACT_BEARER_TOKEN;
  const port = portOf(url);
  if (!keys.get(port)) {
    const asked = spawnSync("uv", ["run", "--no-sync", "python", "-m", "clio_agent.local_api", "token", "--port", port], {
      cwd: root,
      encoding: "utf8",
    });
    keys.set(port, (asked.stdout || "").trim());
  }
  return keys.get(port);
}

/** Takes the key a page got for the CLIO at `endpoint` from its one-use link. */
export async function keyOfPage(page, endpoint) {
  const stored = `clio.access-key:${endpoint.replace(/\/+$/, "")}`;
  const key = await page.evaluate((name) => window.sessionStorage.getItem(name), stored);
  if (key) keys.set(portOf(endpoint), key);
}

/** Gives the pages of a browser context the key of the CLIO at `endpoint`, as `clio web` does. */
export async function signInPages(context, endpoint) {
  await context.addInitScript(
    ([address, key]) => {
      try {
        if (key) window.sessionStorage.setItem(`clio.access-key:${address}`, key);
      } catch {
        // Storage refused (opaque origin): that page asks no CLIO.
      }
    },
    [endpoint.replace(/\/+$/, ""), accessKey(endpoint)],
  );
}

const send = globalThis.fetch;
globalThis.fetch = (input, init = {}) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url);
  const local = ["127.0.0.1", "localhost"].includes(url.hostname) && url.pathname.startsWith("/v1");
  if (!local) return send(input, init);
  const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined));
  const key = headers.has("authorization") ? "" : accessKey(url);
  if (key) headers.set("authorization", `Bearer ${key}`);
  return send(input, { ...init, headers });
};
