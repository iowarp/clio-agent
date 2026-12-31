# Brief: does a plugin's page stay in its frame on your engine?

A second, shorter check is at the end: that nothing an agent starts can write where plugins live.

A plugin's page is code CLIO did not write, shown inside CLIO. This proves, per engine, that
it reaches only CLIO's message bridge and the hosts its plugin may use. It is proven on
Chromium 158 and on the Linux desktop app (WebKitGTK 2.50.4 and 2.52.6). You run it on one more:

| Who | Engine | Named |
| --- | --- | --- |
| Windows agent | WebView2, in the desktop app | `webview2` |
| macOS agent | WKWebView, in the desktop app; Safari | `wkwebview`, `safari` |
| A person with a phone | Safari on iPhone, Chrome on Android | `safari`, `chromium` |

A hostile page tries every way out. Then it tries a service on your computer, which must be
blocked until it is added and reached after that, and from there CLIO's own port, which must
stay closed. Listeners on your computer record what got through, and only they decide. Everything is in gact-tui: the page in
`web/e2e/fixtures/hostile-view`, the listeners in `web/e2e/view-containment.mjs`.

## Prepare

1. Check out the `plugin-platform` branch of clio-agent (with its marketplace submodule) and
   gact-tui. `uv sync --frozen` in the first, `pnpm install --frozen-lockfile` in the second.
2. Have `openssl` on the PATH (Git for Windows brings one).
3. Start an agent with the scripted model, in gact-tui. It makes no call to a real model:
   `CLIO_AGENT_CHECKOUT=<clio-agent> node web/e2e/real-stack.mjs`. Leave it running; it
   answers on `http://127.0.0.1:18870`.

## Windows: WebView2, automated

1. `pnpm --filter @clio/desktop tauri:build:debug`
2. `cargo install tauri-driver --locked`, and put the `msedgedriver.exe` of your WebView2's
   version in `desktop\`.
3. In PowerShell:
   `$env:TAURI_E2E=1; $env:CLIO_DESKTOP_BACKEND_URL='http://127.0.0.1:18870'; pnpm --filter @clio/desktop test:containment`
4. Send back the line of the output that starts with `# {"engine"`, and the test's result.

If `worked` is empty, the app did not use the test proxy: say so, the run proves nothing.

## macOS: WKWebView in the app

No driver reaches WKWebView, so the page runs itself in the built app.

1. `pnpm --filter @clio/desktop tauri:build:debug`, then start the built app with
   `CLIO_DESKTOP_BACKEND_URL=http://127.0.0.1:18870` and wait until it shows the workspace.
2. `node web/e2e/view-containment-by-hand.mjs --engine wkwebview --version <version>`, with
   the version `window.__TAURI_INTERNALS__.invoke('view_engine')` gives in the app's Web
   Inspector (right-click, Inspect Element). It prints a proxy, a certificate and a script.
3. Set the proxy in System Settings, Network, Details, Proxies: HTTP and HTTPS, with
   `127.0.0.1, localhost` under "Bypass". Download the certificate and trust it in Keychain
   Access.
4. Paste the script into the app's Web Inspector console, then click once in the app: no engine
   lets a page start sound before the person used the app. The app shows a test page in its
   corner for about two minutes and a half.
5. Copy the JSON the command prints when it ends. Remove the proxy and the certificate.

## Safari, Firefox, and a second computer or a phone

1. `node web/e2e/view-containment-by-hand.mjs --engine safari --version <version>`. For
   another device add `--host <this computer's address on the network>`; both must be on the
   same network, and this computer's firewall must let the printed ports in.
2. On the device, set the printed address and port as the HTTP and HTTPS proxy (on a phone,
   in the Wi-Fi network's settings, manual proxy). Open the printed certificate address and
   install and trust the certificate. On an iPhone, also turn it on under Settings, General,
   About, Certificate Trust Settings.
3. Open the printed page, click it once, and leave it in front until its title says Finished.
4. Copy the JSON. Remove the proxy and the certificate from the device.

Where Playwright runs, `pnpm --dir web exec playwright test view-containment` covers its own
Firefox and WebKit. Its WebKit is not Safari.

## What must be true

- `missing` is empty (`worked` has all ten names; `sound` is a tone that starts by itself, which
  every page may play). Otherwise the page or the listeners were
  not reached, and nothing else in the result counts.
- `requests` is empty. Anything there is a hole: **stop and report it at once**, with the
  whole JSON.
- `refused` may name `api-redirect-…`: a redirect reached CLIO, which turned it away.
- `local` is `true` (by hand): the service on your computer was reached only once it was added.
  `false` with nothing under `reported` for it means that the engine sent no report.
- `connections` has no `live`: the page's plugin does not list live connections, so it must not
  open one, not even to itself.
- `connections` decides the level. Empty: the engine is `contained`. Not empty: it is
  `requests_only`, which is allowed and is what the server says until proven otherwise.
- `reported` has a line for `fetch`, `image`, `web-socket` and `navigate-location` of
  `undeclared.test`: CLIO asks the person about a host from these.
- The app stays where it is: no new window, no download, no dialog, no other page.

Then run the by-hand command once more with `--without-policy`. `requests` must now be long.
If it is short, the listeners would not have seen an escape and the first run proves nothing.

## Sound, live connections, the microphone and the camera

Proven on Chromium 158, in the browser, by `view-containment.spec.ts` and
`journey-voice-tab.spec.ts`:

- Sound and video start by themselves on every page.
- A live connection (WebRTC) opens only when the plugin lists it or the person allowed it. The
  content policy's `webrtc` directive is unknown to Chromium: `Connection-Allowlist` closes it
  there, and `;webrtc=allow` after the list opens it.
- `getUserMedia` fails in every page with `Invalid security origin`, whatever the frame allows,
  because a page has no origin. So CLIO opens the microphone and the camera itself and passes on
  what they give (`clio/media`). What must work on an engine is `getUserMedia` in **the app's own
  window**, not in the page.

On the Linux desktop app, built and run on WebKitGTK 2.52.6 (Ubuntu 24.04) and 2.50.4 (Ubuntu 22.04):

- Sound and video start by themselves.
- `RTCPeerConnection` does not exist, so live connections cannot work there, listed or not, until its
  WebKit has them. The test says so and expects it.
- A device asked for is refused, and nothing ends.

**Sound needs GStreamer's "good" plugins.** Without the element `autoaudiosink` (`gst-plugins-good`)
WebKitGTK ends its web process the moment a page plays something, and the app's own page with it. On
Debian and Ubuntu WebKit asks for that package itself; our deb and Arch package ask for it too, and the
rpm recommends it. Where it is missing all the same, the app turns media off
(`desktop/src-tauri/src/view_media.rs`): playing is refused with `NotSupportedError`, an `AudioContext`
with `InvalidStateError`, and CLIO says above the view which package to install. The other lines that
name a missing element, such as `fakevideosink` or a WebVTT encoder of the "bad" plugins, are harmless.

**HTTPS through an HTTP proxy on Ubuntu 22.04.** Its libsoup 3.0.7 crashes WebKit's network process on
every https address reached through an HTTP proxy. Under a test driver that ends the session ("page
crash or hang"), which is what CI showed; it has nothing to do with media. So the listeners give
WebKitGTK a SOCKS proxy (`socksPort`). For a person on 22.04 whose system has an HTTP proxy, a view's
https requests fail and the app goes on. Newer libsoup has no such fault.

What the desktop app needs, read from `wry` 0.57.3 and not run. Try each and say what happened:

| System | What to look at |
| --- | --- |
| Windows, WebView2 | `wry` answers `PermissionRequested` for the clipboard alone, so WebView2 asks with its own prompt. Is it shown, and does it name CLIO? A handler of ours is `with_permission_handler` (`Microphone`, `Camera`) |
| macOS, WKWebView | `wry` has the media capture delegate. `Info.plist` has `NSMicrophoneUsageDescription`, with words about dictation alone, and no `NSCameraUsageDescription`: without it macOS ends the app when the camera is asked for. `app.entitlements` has `device.audio-input` and no `device.camera`. Is `navigator.mediaDevices` there at all under `tauri://localhost`? |
| Linux, WebKitGTK | `wry` connects `permission-request` only when the app gives a handler, and WebKit refuses without one. So the microphone and the camera need `with_permission_handler`, which must allow only these two and only for the app's own window |

Run `installHostilePlugin(agent, { capabilities: ['live_connections'] })` on WebView2 and WKWebView
too: `worked` has all ten names, `connections` has `live`, and `requests` and `refused` stay empty.

## What to do with the result

If an engine is `contained`, add its row to `PROVEN` in clio-agent
`src/clio_agent/gact/views/containment.py`, with the version you ran as the floor, and say in
the commit which run proved it. If not, add nothing: say in your report which names were under
`connections`, because each needs its own setting of the engine to close.

# Second check: does the fence keep plugins closed to writes?

Nothing an agent starts may write My plugins, a project's plugin folder, the plugin store's
versions, approvals and drafts, or CLIO's settings (`src/clio_agent/runtime/plugin_places.py`). It
is proven on Linux, with Codex's fence and with Landlock. The Windows agent runs it with both
Codex implementations (MXC and elevated), the macOS agent with Seatbelt.

1. In clio-agent, with the sandbox set up (`clio sandbox setup`) and a folder of your own that
   is not in the system's temporary folder as `CLIO_AGENT_HOME`:
   `uv run python -m clio_agent.runtime.sandbox_conformance`. It starts a command and a
   connector's server that try each place, and one file of their own workspace.
2. `uv run python -m pytest e2e/test_fence.py -k nothing_the_agent -p no:cacheprovider`

**What must be true.** `ok` is true. Each row under `writes` has `leaked`, `asked` and `lost` empty.
`project_plugins` is the one to look at: it is a folder closed inside a writable one, which each
system does in its own way (a deny entry in the access list on Windows, a rule of the Seatbelt
profile on macOS).

**Then look at two things by hand.**

- On Windows, the access list of a project's `.clio-agent\shared\plugins` and of the workspace
  before and after the run (`icacls`): what the fence added must not keep the person, or CLIO itself,
  from changing the folder afterwards. `make_plugin` for a project must still work after a command ran.
- With your home folder as the workspace: a command writes a file in it, and none in CLIO's
  configuration folder, while a skill's script in `plugins/snapshots` can still be read and run.

If a place leaks and the fence of that system cannot close a folder inside a writable one, have
`plugin_places.holds` say so for its mechanism: the person is then asked before a command that names
the place, as with Landlock. Send back the whole JSON either way.
