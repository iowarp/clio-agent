// src/answer.ts
var e = class {
	changed;
	id = "";
	parts = /* @__PURE__ */ new Map();
	constructor(e) {
		this.changed = e;
	}
	take({ id: e, parts: t, ended: n }) {
		e !== this.id && (this.id = e, this.parts = /* @__PURE__ */ new Map());
		let r = !1, i = {
			text: "",
			thinking: ""
		};
		for (let { id: e, kind: n, start: a, text: o } of t) {
			let t = this.parts.get(e)?.text;
			r ||= a < (t?.length ?? 0), t === void 0 && this.all(n) && (i[n] += "\n\n"), i[n] += o, this.parts.set(e, {
				kind: n,
				text: (t ?? "").slice(0, a) + o
			});
		}
		this.changed({
			id: e,
			text: this.all("text"),
			added: i.text,
			thinking: this.all("thinking"),
			addedThinking: i.thinking,
			revised: r,
			ended: n
		});
	}
	all(e) {
		return [...this.parts.values()].filter((t) => t.kind === e).map(({ text: e }) => e).join("\n\n");
	}
}, t = "\nregisterProcessor('clio-microphone', class extends AudioWorkletProcessor {\n  constructor() {\n    super();\n    this.runs = [];\n    this.at = 0;\n    this.port.onmessage = ({ data }) => {\n      this.runs.push(new Float32Array(data));\n      if (this.runs.reduce((sum, run) => sum + run.length, 0) > sampleRate) {\n        this.runs = this.runs.slice(-2);\n        this.at = 0;\n      }\n    };\n  }\n  process(_inputs, [[out]]) {\n    for (let index = 0; index < out.length && this.runs.length; index += 1) {\n      out[index] = this.runs[0][this.at];\n      this.at += 1;\n      if (this.at === this.runs[0].length) {\n        this.runs.shift();\n        this.at = 0;\n      }\n    }\n    return true;\n  }\n});";
async function n(e) {
	let n = new AudioContext({ sampleRate: e }), r = URL.createObjectURL(new Blob([t], { type: "text/javascript" }));
	try {
		await n.audioWorklet.addModule(r);
	} finally {
		URL.revokeObjectURL(r);
	}
	let i = new AudioWorkletNode(n, "clio-microphone", { numberOfInputs: 0 }), a = n.createMediaStreamDestination();
	return i.connect(a), await n.resume(), {
		stream: a.stream,
		running: {
			data: (e) => i.port.postMessage(e, [e]),
			end: () => void n.close()
		}
	};
}
function r(e, t) {
	let n = document.createElement("canvas");
	n.width = e, n.height = t;
	let r = n.getContext("2d");
	return {
		stream: n.captureStream(),
		running: {
			data: (e) => void createImageBitmap(new Blob([e], { type: "image/jpeg" })).then((e) => {
				r.drawImage(e, 0, 0), e.close();
			}),
			end: () => void 0
		}
	};
}
var i = class {
	send;
	cancel;
	running = /* @__PURE__ */ new Map();
	constructor(e, t) {
		this.send = e, this.cancel = t;
	}
	async open(e, t) {
		let { id: i, answer: a } = this.send(e, t), { rate: o = 48e3, width: s = 640, height: c = 480 } = await a, { stream: l, running: u } = e === "microphone" ? await n(o) : r(s, c), [d] = l.getTracks(), f = d.stop.bind(d);
		return this.running.set(i, {
			data: u.data,
			end: () => {
				f(), u.end(), d.dispatchEvent(new Event("ended"));
			}
		}), d.stop = () => {
			f(), this.running.delete(i) && (u.end(), this.cancel(i));
		}, l;
	}
	data(e, t) {
		this.running.get(e)?.data(t);
	}
	ended(e) {
		let t = this.running.get(e);
		this.running.delete(e), t?.end();
	}
	offer() {
		navigator.mediaDevices && (navigator.mediaDevices.getUserMedia = async ({ audio: e, video: t } = {}) => {
			let n = [...e ? ["microphone"] : [], ...t ? ["camera"] : []];
			if (!n.length) throw TypeError("getUserMedia needs audio or video.");
			let r = [];
			try {
				for (let e of n) r.push(await this.open(e));
			} catch (e) {
				for (let e of r) for (let t of e.getTracks()) t.stop();
				let { message: t, reason: n } = e, i = {
					refused: "NotAllowedError",
					not_found: "NotFoundError"
				}[n ?? ""] ?? "NotReadableError";
				throw new DOMException(t, i);
			}
			return new MediaStream(r.flatMap((e) => e.getTracks()));
		});
	}
}, a = !1, o;
function s(e) {
	o = e, a && e();
}
typeof RTCPeerConnection == "function" && (window.RTCPeerConnection = class extends RTCPeerConnection {
	constructor(...e) {
		super(...e), a = !0, o?.();
	}
});
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/util.js
function c(e, t) {
	if (e.match(/^[a-z]+:\/\//i)) return e;
	if (e.match(/^\/\//)) return window.location.protocol + e;
	if (e.match(/^[a-z]+:/i)) return e;
	let n = document.implementation.createHTMLDocument(), r = n.createElement("base"), i = n.createElement("a");
	return n.head.appendChild(r), n.body.appendChild(i), t && (r.href = t), i.href = e, i.href;
}
var l = (() => {
	let e = 0, t = () => `0000${(Math.random() * 36 ** 4 | 0).toString(36)}`.slice(-4);
	return () => (e += 1, `u${t()}${e}`);
})();
function u(e) {
	let t = [];
	for (let n = 0, r = e.length; n < r; n++) t.push(e[n]);
	return t;
}
var d = null;
function f(e = {}) {
	return d || (e.includeStyleProperties ? (d = e.includeStyleProperties, d) : (d = u(window.getComputedStyle(document.documentElement)), d));
}
function p(e, t) {
	let n = (e.ownerDocument.defaultView || window).getComputedStyle(e).getPropertyValue(t);
	return n ? parseFloat(n.replace("px", "")) : 0;
}
function m(e) {
	let t = p(e, "border-left-width"), n = p(e, "border-right-width");
	return e.clientWidth + t + n;
}
function h(e) {
	let t = p(e, "border-top-width"), n = p(e, "border-bottom-width");
	return e.clientHeight + t + n;
}
function g(e, t = {}) {
	return {
		width: t.width || m(e),
		height: t.height || h(e)
	};
}
function _(e) {
	return new Promise((t, n) => {
		let r = new Image();
		r.onload = () => {
			r.decode().then(() => {
				requestAnimationFrame(() => t(r));
			});
		}, r.onerror = n, r.crossOrigin = "anonymous", r.decoding = "async", r.src = e;
	});
}
async function v(e) {
	return Promise.resolve().then(() => new XMLSerializer().serializeToString(e)).then(encodeURIComponent).then((e) => `data:image/svg+xml;charset=utf-8,${e}`);
}
async function y(e, t, n) {
	let r = "http://www.w3.org/2000/svg", i = document.createElementNS(r, "svg"), a = document.createElementNS(r, "foreignObject");
	return i.setAttribute("width", `${t}`), i.setAttribute("height", `${n}`), i.setAttribute("viewBox", `0 0 ${t} ${n}`), a.setAttribute("width", "100%"), a.setAttribute("height", "100%"), a.setAttribute("x", "0"), a.setAttribute("y", "0"), a.setAttribute("externalResourcesRequired", "true"), i.appendChild(a), a.appendChild(e), v(i);
}
var b = (e, t) => {
	if (e instanceof t) return !0;
	let n = Object.getPrototypeOf(e);
	return n === null ? !1 : n.constructor.name === t.name || b(n, t);
};
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-pseudos.js
function x(e) {
	let t = e.getPropertyValue("content");
	return `${e.cssText} content: '${t.replace(/'|"/g, "")}';`;
}
function S(e, t) {
	return f(t).map((t) => `${t}: ${e.getPropertyValue(t)}${e.getPropertyPriority(t) ? " !important" : ""};`).join(" ");
}
function C(e, t, n, r) {
	let i = `.${e}:${t}`, a = n.cssText ? x(n) : S(n, r);
	return document.createTextNode(`${i}{${a}}`);
}
function w(e, t, n, r) {
	let i = window.getComputedStyle(e, n), a = i.getPropertyValue("content");
	if (a === "" || a === "none") return;
	let o = l();
	try {
		t.className = `${t.className} ${o}`;
	} catch {
		return;
	}
	let s = document.createElement("style");
	s.appendChild(C(o, n, i, r)), t.appendChild(s);
}
function T(e, t, n) {
	w(e, t, ":before", n), w(e, t, ":after", n);
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/mimes.js
var E = "application/font-woff", D = "image/jpeg", ee = {
	woff: E,
	woff2: E,
	ttf: "application/font-truetype",
	eot: "application/vnd.ms-fontobject",
	png: "image/png",
	jpg: D,
	jpeg: D,
	gif: "image/gif",
	tiff: "image/tiff",
	svg: "image/svg+xml",
	webp: "image/webp"
};
function te(e) {
	let t = /\.([^./]*?)$/g.exec(e);
	return t ? t[1] : "";
}
function O(e) {
	return ee[te(e).toLowerCase()] || "";
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/dataurl.js
function ne(e) {
	return e.split(/,/)[1];
}
function k(e) {
	return e.search(/^(data:)/) !== -1;
}
function re(e, t) {
	return `data:${t};base64,${e}`;
}
async function A(e, t, n) {
	let r = await fetch(e, t);
	if (r.status === 404) throw Error(`Resource "${r.url}" not found`);
	let i = await r.blob();
	return new Promise((e, t) => {
		let a = new FileReader();
		a.onerror = t, a.onloadend = () => {
			try {
				e(n({
					res: r,
					result: a.result
				}));
			} catch (e) {
				t(e);
			}
		}, a.readAsDataURL(i);
	});
}
var j = {};
function ie(e, t, n) {
	let r = e.replace(/\?.*/, "");
	return n && (r = e), /ttf|otf|eot|woff2?/i.test(r) && (r = r.replace(/.*\//, "")), t ? `[${t}]${r}` : r;
}
async function M(e, t, n) {
	let r = ie(e, t, n.includeQueryParams);
	if (j[r] != null) return j[r];
	n.cacheBust && (e += (/\?/.test(e) ? "&" : "?") + (/* @__PURE__ */ new Date()).getTime());
	let i;
	try {
		i = re(await A(e, n.fetchRequestInit, ({ res: e, result: n }) => (t ||= e.headers.get("Content-Type") || "", ne(n))), t);
	} catch (t) {
		i = n.imagePlaceholder || "";
		let r = `Failed to fetch resource: ${e}`;
		t && (r = typeof t == "string" ? t : t.message), r && console.warn(r);
	}
	return j[r] = i, i;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-node.js
async function ae(e) {
	let t = e.toDataURL();
	return t === "data:," ? e.cloneNode(!1) : _(t);
}
async function oe(e, t) {
	if (e.currentSrc) {
		let t = document.createElement("canvas"), n = t.getContext("2d");
		return t.width = e.clientWidth, t.height = e.clientHeight, n?.drawImage(e, 0, 0, t.width, t.height), _(t.toDataURL());
	}
	let n = e.poster;
	return _(await M(n, O(n), t));
}
async function se(e, t) {
	try {
		if (e?.contentDocument?.body) return await P(e.contentDocument.body, t, !0);
	} catch {}
	return e.cloneNode(!1);
}
async function ce(e, t) {
	return b(e, HTMLCanvasElement) ? ae(e) : b(e, HTMLVideoElement) ? oe(e, t) : b(e, HTMLIFrameElement) ? se(e, t) : e.cloneNode(N(e));
}
var le = (e) => e.tagName != null && e.tagName.toUpperCase() === "SLOT", N = (e) => e.tagName != null && e.tagName.toUpperCase() === "SVG";
async function ue(e, t, n) {
	if (N(t)) return t;
	let r = [];
	return r = le(e) && e.assignedNodes ? u(e.assignedNodes()) : b(e, HTMLIFrameElement) && e.contentDocument?.body ? u(e.contentDocument.body.childNodes) : u((e.shadowRoot ?? e).childNodes), r.length === 0 || b(e, HTMLVideoElement) || await r.reduce((e, r) => e.then(() => P(r, n)).then((e) => {
		e && t.appendChild(e);
	}), Promise.resolve()), t;
}
function de(e, t, n) {
	let r = t.style;
	if (!r) return;
	let i = window.getComputedStyle(e);
	i.cssText ? (r.cssText = i.cssText, r.transformOrigin = i.transformOrigin) : f(n).forEach((n) => {
		let a = i.getPropertyValue(n);
		n === "font-size" && a.endsWith("px") && (a = `${Math.floor(parseFloat(a.substring(0, a.length - 2))) - .1}px`), b(e, HTMLIFrameElement) && n === "display" && a === "inline" && (a = "block"), n === "d" && t.getAttribute("d") && (a = `path(${t.getAttribute("d")})`), r.setProperty(n, a, i.getPropertyPriority(n));
	});
}
function fe(e, t) {
	b(e, HTMLTextAreaElement) && (t.innerHTML = e.value), b(e, HTMLInputElement) && t.setAttribute("value", e.value);
}
function pe(e, t) {
	if (b(e, HTMLSelectElement)) {
		let n = t, r = Array.from(n.children).find((t) => e.value === t.getAttribute("value"));
		r && r.setAttribute("selected", "");
	}
}
function me(e, t, n) {
	return b(t, Element) && (de(e, t, n), T(e, t, n), fe(e, t), pe(e, t)), t;
}
async function he(e, t) {
	let n = e.querySelectorAll ? e.querySelectorAll("use") : [];
	if (n.length === 0) return e;
	let r = {};
	for (let i = 0; i < n.length; i++) {
		let a = n[i].getAttribute("xlink:href");
		if (a) {
			let n = e.querySelector(a), i = document.querySelector(a);
			!n && i && !r[a] && (r[a] = await P(i, t, !0));
		}
	}
	let i = Object.values(r);
	if (i.length) {
		let t = "http://www.w3.org/1999/xhtml", n = document.createElementNS(t, "svg");
		n.setAttribute("xmlns", t), n.style.position = "absolute", n.style.width = "0", n.style.height = "0", n.style.overflow = "hidden", n.style.display = "none";
		let r = document.createElementNS(t, "defs");
		n.appendChild(r);
		for (let e = 0; e < i.length; e++) r.appendChild(i[e]);
		e.appendChild(n);
	}
	return e;
}
async function P(e, t, n) {
	return !n && t.filter && !t.filter(e) ? null : Promise.resolve(e).then((e) => ce(e, t)).then((n) => ue(e, n, t)).then((n) => me(e, n, t)).then((e) => he(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-resources.js
var F = /url\((['"]?)([^'"]+?)\1\)/g, ge = /url\([^)]+\)\s*format\((["']?)([^"']+)\1\)/g, _e = /src:\s*(?:url\([^)]+\)\s*format\([^)]+\)[,;]\s*)+/g;
function ve(e) {
	let t = e.replace(/([.*+?^${}()|\[\]\/\\])/g, "\\$1");
	return RegExp(`(url\\(['"]?)(${t})(['"]?\\))`, "g");
}
function ye(e) {
	let t = [];
	return e.replace(F, (e, n, r) => (t.push(r), e)), t.filter((e) => !k(e));
}
async function be(e, t, n, r, i) {
	try {
		let a = n ? c(t, n) : t, o = O(t), s;
		return s = i ? re(await i(a), o) : await M(a, o, r), e.replace(ve(t), `$1${s}$3`);
	} catch {}
	return e;
}
function xe(e, { preferredFontFormat: t }) {
	return t ? e.replace(_e, (e) => {
		for (;;) {
			let [n, , r] = ge.exec(e) || [];
			if (!r) return "";
			if (r === t) return `src: ${n};`;
		}
	}) : e;
}
function I(e) {
	return e.search(F) !== -1;
}
async function L(e, t, n) {
	if (!I(e)) return e;
	let r = xe(e, n);
	return ye(r).reduce((e, r) => e.then((e) => be(e, r, t, n)), Promise.resolve(r));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-images.js
async function R(e, t, n) {
	let r = t.style?.getPropertyValue(e);
	if (r) {
		let i = await L(r, null, n);
		return t.style.setProperty(e, i, t.style.getPropertyPriority(e)), !0;
	}
	return !1;
}
async function Se(e, t) {
	await R("background", e, t) || await R("background-image", e, t), await R("mask", e, t) || await R("-webkit-mask", e, t) || await R("mask-image", e, t) || await R("-webkit-mask-image", e, t);
}
async function Ce(e, t) {
	let n = b(e, HTMLImageElement);
	if ((!n || k(e.src)) && (!b(e, SVGImageElement) || k(e.href.baseVal))) return;
	let r = n ? e.src : e.href.baseVal, i = await M(r, O(r), t);
	await new Promise((r, a) => {
		e.onload = r, e.onerror = t.onImageErrorHandler ? (...e) => {
			try {
				r(t.onImageErrorHandler(...e));
			} catch (e) {
				a(e);
			}
		} : a;
		let o = e;
		o.decode &&= r, o.loading === "lazy" && (o.loading = "eager"), n ? (e.srcset = "", e.src = i) : e.href.baseVal = i;
	});
}
async function we(e, t) {
	let n = u(e.childNodes).map((e) => z(e, t));
	await Promise.all(n).then(() => e);
}
async function z(e, t) {
	b(e, Element) && (await Se(e, t), await Ce(e, t), await we(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/apply-style.js
function Te(e, t) {
	let { style: n } = e;
	t.backgroundColor && (n.backgroundColor = t.backgroundColor), t.width && (n.width = `${t.width}px`), t.height && (n.height = `${t.height}px`);
	let r = t.style;
	return r != null && Object.keys(r).forEach((e) => {
		n[e] = r[e];
	}), e;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-webfonts.js
var B = {};
async function V(e) {
	let t = B[e];
	return t ?? (t = {
		url: e,
		cssText: await (await fetch(e)).text()
	}, B[e] = t), t;
}
async function H(e, t) {
	let n = e.cssText, r = /url\(["']?([^"')]+)["']?\)/g, i = (n.match(/url\([^)]+\)/g) || []).map(async (i) => {
		let a = i.replace(r, "$1");
		return a.startsWith("https://") || (a = new URL(a, e.url).href), A(a, t.fetchRequestInit, ({ result: e }) => (n = n.replace(i, `url(${e})`), [i, e]));
	});
	return Promise.all(i).then(() => n);
}
function U(e) {
	if (e == null) return [];
	let t = [], n = e.replace(/(\/\*[\s\S]*?\*\/)/gi, ""), r = /* @__PURE__ */ RegExp("((@.*?keyframes [\\s\\S]*?){([\\s\\S]*?}\\s*?)})", "gi");
	for (;;) {
		let e = r.exec(n);
		if (e === null) break;
		t.push(e[0]);
	}
	n = n.replace(r, "");
	let i = /@import[\s\S]*?url\([^)]*\)[\s\S]*?;/gi, a = /* @__PURE__ */ RegExp("((\\s*?(?:\\/\\*[\\s\\S]*?\\*\\/)?\\s*?@media[\\s\\S]*?){([\\s\\S]*?)}\\s*?})|(([\\s\\S]*?){([\\s\\S]*?)})", "gi");
	for (;;) {
		let e = i.exec(n);
		if (e === null) {
			if (e = a.exec(n), e === null) break;
			i.lastIndex = a.lastIndex;
		} else a.lastIndex = i.lastIndex;
		t.push(e[0]);
	}
	return t;
}
async function Ee(e, t) {
	let n = [], r = [];
	return e.forEach((n) => {
		if ("cssRules" in n) try {
			u(n.cssRules || []).forEach((e, i) => {
				if (e.type === CSSRule.IMPORT_RULE) {
					let a = i + 1, o = e.href, s = V(o).then((e) => H(e, t)).then((e) => U(e).forEach((e) => {
						try {
							n.insertRule(e, e.startsWith("@import") ? a += 1 : n.cssRules.length);
						} catch (t) {
							console.error("Error inserting rule from remote css", {
								rule: e,
								error: t
							});
						}
					})).catch((e) => {
						console.error("Error loading remote css", e.toString());
					});
					r.push(s);
				}
			});
		} catch (i) {
			let a = e.find((e) => e.href == null) || document.styleSheets[0];
			n.href != null && r.push(V(n.href).then((e) => H(e, t)).then((e) => U(e).forEach((e) => {
				a.insertRule(e, a.cssRules.length);
			})).catch((e) => {
				console.error("Error loading remote stylesheet", e);
			})), console.error("Error inlining remote css file", i);
		}
	}), Promise.all(r).then(() => (e.forEach((e) => {
		if ("cssRules" in e) try {
			u(e.cssRules || []).forEach((e) => {
				n.push(e);
			});
		} catch (t) {
			console.error(`Error while reading CSS rules from ${e.href}`, t);
		}
	}), n));
}
function De(e) {
	return e.filter((e) => e.type === CSSRule.FONT_FACE_RULE).filter((e) => I(e.style.getPropertyValue("src")));
}
async function Oe(e, t) {
	if (e.ownerDocument == null) throw Error("Provided element is not within a Document");
	return De(await Ee(u(e.ownerDocument.styleSheets), t));
}
function W(e) {
	return e.trim().replace(/["']/g, "");
}
function ke(e) {
	let t = /* @__PURE__ */ new Set();
	function n(e) {
		(e.style.fontFamily || getComputedStyle(e).fontFamily).split(",").forEach((e) => {
			t.add(W(e));
		}), Array.from(e.children).forEach((e) => {
			e instanceof HTMLElement && n(e);
		});
	}
	return n(e), t;
}
async function Ae(e, t) {
	let n = await Oe(e, t), r = ke(e);
	return (await Promise.all(n.filter((e) => r.has(W(e.style.fontFamily))).map((e) => {
		let n = e.parentStyleSheet ? e.parentStyleSheet.href : null;
		return L(e.cssText, n, t);
	}))).join("\n");
}
async function je(e, t) {
	let n = t.fontEmbedCSS == null ? t.skipFonts ? null : await Ae(e, t) : t.fontEmbedCSS;
	if (n) {
		let t = document.createElement("style"), r = document.createTextNode(n);
		t.appendChild(r), e.firstChild ? e.insertBefore(t, e.firstChild) : e.appendChild(t);
	}
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/index.js
async function Me(e, t = {}) {
	let { width: n, height: r } = g(e, t), i = await P(e, t, !0);
	return await je(i, t), await z(i, t), Te(i, t), await y(i, n, r);
}
// src/picture-fonts.ts
var Ne = (e) => e.replaceAll(/["']/gu, "").trim(), G = (e, t, n) => [
	Ne(e).toLowerCase(),
	{
		normal: "400",
		"": "400",
		bold: "700"
	}[t] ?? t,
	n || "normal"
].join("|"), K = /* @__PURE__ */ new Map();
function Pe(e) {
	let t = K.get(e);
	return t || (t = fetch(e).then((e) => {
		if (!e.ok) throw Error(`${e.status}`);
		return e.blob();
	}).then((e) => new Promise((t, n) => {
		let r = new FileReader();
		r.addEventListener("load", () => t(r.result)), r.addEventListener("error", () => n(r.error)), r.readAsDataURL(e);
	})), t.catch(() => K.delete(e)), K.set(e, t)), t;
}
function q(e) {
	return [...e].flatMap((e) => e instanceof CSSFontFaceRule ? [e] : e instanceof CSSImportRule ? e.styleSheet ? q(e.styleSheet.cssRules) : [] : e instanceof CSSGroupingRule ? q(e.cssRules) : []);
}
async function Fe(e) {
	try {
		return q(e.cssRules);
	} catch {
		if (!e.href) return [];
	}
	try {
		let t = new CSSStyleSheet();
		return t.replaceSync(await (await fetch(e.href)).text()), q(t.cssRules);
	} catch {
		return [];
	}
}
async function Ie(e, t) {
	let n = e.style.getPropertyValue("src"), [, r] = /url\(\s*["']?([^"')]+)["']?\s*\)/u.exec(n) ?? [];
	if (r) try {
		let n = r.startsWith("data:") ? r : await Pe(new URL(r, t).href);
		return `@font-face{${[
			"font-family",
			"font-weight",
			"font-style",
			"font-stretch",
			"unicode-range"
		].map((t) => [t, e.style.getPropertyValue(t)]).filter(([, e]) => e).map(([e, t]) => `${e}:${t};`).join("")}src:url(${n});}`;
	} catch {
		return;
	}
}
async function Le() {
	let e = /* @__PURE__ */ new Set();
	for (let t of document.fonts) t.status === "loaded" && e.add(G(t.family, t.weight, t.style));
	if (!e.size) return {
		css: "",
		missing: 0
	};
	let t = /* @__PURE__ */ new Set(), n = [];
	for (let r of [...document.styleSheets, ...document.adoptedStyleSheets]) for (let i of await Fe(r)) {
		let a = (e) => i.style.getPropertyValue(e), o = G(a("font-family"), a("font-weight"), a("font-style"));
		if (!e.has(o)) continue;
		let s = await Ie(i, r.href ?? document.baseURI);
		s && (t.add(o), n.push(s));
	}
	return {
		css: n.join("\n"),
		missing: e.size - t.size
	};
}
// src/picture-scroll.ts
var Re = (e) => e instanceof HTMLCanvasElement || e instanceof HTMLVideoElement ? "img" : e.localName;
function ze(e, t) {
	let n = /* @__PURE__ */ new Map(), r = 0, i = (e) => {
		let a = t[r];
		if (a && Re(a) === e.localName) n.set(a, e), r += 1;
		else if (e.localName !== "style") return !1;
		return e.localName === "svg" || [...e.children].every(i);
	};
	return i(e) && r === t.length ? n : void 0;
}
var J = (e, t, n) => {
	let r = e.style;
	r.transform = `translate(${t}px, ${n}px) ${r.transform === "none" ? "" : r.transform}`.trim();
};
function Be(e) {
	let t = e.parentElement;
	if (!t) return 0;
	let n = e.previousElementSibling, r = n && getComputedStyle(e).display !== "table-cell" ? n.getBoundingClientRect().bottom : t.getBoundingClientRect().top;
	return Math.max(0, e.getBoundingClientRect().top - r);
}
function Ve(e, t) {
	let n = t.slice(1).filter((e) => e.scrollTop || e.scrollLeft);
	if (!n.length) return !0;
	let r = ze(e, t);
	if (!r) return !1;
	for (let e of n) {
		let t = r.get(e), { scrollLeft: n, scrollTop: i } = e;
		if (/flex|grid|table/u.test(getComputedStyle(e).display)) for (let e of t.children) J(e, -n, -i);
		else {
			let e = t.ownerDocument.createElementNS(t.namespaceURI, "div");
			e.append(...t.childNodes), e.style.cssText = `transform:translate(${-n}px, ${-i}px)`, t.append(e);
		}
	}
	for (let e of t) if (getComputedStyle(e).position === "sticky") {
		let t = Be(e);
		t && J(r.get(e), 0, t);
	}
	return !0;
}
// src/picture.ts
var Y = "img, picture, video, canvas, svg, iframe, object, embed", He = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\ufffe\uffff]/gu;
function Ue(e) {
	for (let t = e; t; t = t.parentElement) {
		let e = getComputedStyle(t).backgroundColor;
		if (e && e !== "transparent" && !/,\s*0\)$|\/\s*0\)$/u.test(e)) return e;
	}
	return getComputedStyle(document.documentElement).colorScheme === "dark" ? "#000" : "#fff";
}
function* X(e) {
	for (let t of e.querySelectorAll("*")) yield t, t.shadowRoot && (yield* X(t.shadowRoot));
}
function We(e) {
	let t = document.createElement("canvas");
	t.width = t.height = 1;
	let n = t.getContext("2d");
	try {
		return n?.drawImage(e, 0, 0, 1, 1), n?.getImageData(0, 0, 1, 1), !0;
	} catch {
		return !1;
	}
}
var Ge = (e) => !e.innerText.trim() && ![...X(e)].some((e) => (e.shadowRoot || e.matches(`${Y}, input, textarea, select, button`)) && e.getBoundingClientRect().width > 0), Ke = (e) => e.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && e.clientWidth > 0 && e.clientHeight > 0, qe = /<[a-z][^<>]*>/giu, Je = /\s([^\s="<>/]+)="[^"]*"/gu, Ye = /^(?:xmlns:|xlink:|xml:)?[a-z_][\w.-]*$/iu, Xe = (e) => e.replaceAll(He, "").replaceAll(qe, (e) => e.replaceAll(Je, (e, t) => Ye.test(t) ? e : ""));
async function Ze(e, t, n, r) {
	let i = [e], a = await Me(e, {
		filter: (e) => e instanceof Element ? !t(e) && (i.push(e), !0) : !0,
		fontEmbedCSS: n,
		onImageErrorHandler: r.picture,
		style: { background: "transparent" }
	}), o = Xe(decodeURIComponent(a.slice(a.indexOf(",") + 1))), s = new DOMParser().parseFromString(o, "image/svg+xml"), c = s.querySelector("foreignObject");
	if (!c?.firstElementChild || s.querySelector("parsererror")) throw Error("The copy of the page is not well-formed.");
	Ve(c.firstElementChild, i) || r.scroll();
	let l = s.createElementNS("http://www.w3.org/1999/xhtml", "style");
	l.textContent = "*{scrollbar-width:none!important}", c.prepend(l);
	let u = new Image();
	return u.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(new XMLSerializer().serializeToString(s))}`, await u.decode(), u;
}
async function Qe(e, { maxSide: t, scale: n }) {
	let r = e.getBoundingClientRect(), i = Math.min(r.width, innerWidth), a = Math.min(r.height, innerHeight);
	if (!i || !a) throw Error("The view has no size on screen.");
	let o = Math.min(n, t / Math.max(i, a)), s = document.createElement("canvas");
	s.width = Math.max(1, Math.round(i * o)), s.height = Math.max(1, Math.round(a * o));
	let c = s.getContext("2d");
	if (!c) throw Error("The browser could not make an image.");
	let l = [], u = (e, t, n) => {
		n > 0 && l.push({
			what: e,
			reason: t,
			count: n
		});
	};
	c.fillStyle = Ue(e), c.fillRect(0, 0, s.width, s.height), c.scale(o, o), u("page", "page_empty", Number(Ge(e)));
	let d = /* @__PURE__ */ new Set(), f = 0, p = 0, m = 0, h = 0;
	for (let t of X(e)) if (t instanceof HTMLImageElement) t.naturalWidth ? f += 1 : p += 1;
	else if (t instanceof HTMLVideoElement) {
		if (Ke(t) && We(t)) continue;
		d.add(t), t.clientWidth && t.clientHeight && (h += 1);
	} else if (t instanceof HTMLCanvasElement) {
		let e = t.getBoundingClientRect();
		if (!t.width || !t.height) continue;
		We(t) ? e.width && e.height && c.drawImage(t, e.left, e.top, e.width, e.height) : (d.add(t), m += 1);
	}
	u("canvas", "canvas_not_readable", m), u("video", "video_not_readable", h);
	let g = await Le();
	u("font", "font_not_readable", g.missing);
	let _ = async (t) => {
		let n = 0, i = 0, a = await Ze(e, t, g.css, {
			picture: () => n += 1,
			scroll: () => i = 1
		});
		return c.drawImage(a, r.left, r.top, r.width, r.height), u("scroll", "scroll_not_kept", i), n;
	}, v = (e) => d.has(e) || e instanceof HTMLSourceElement;
	try {
		let e = await _(v);
		u("picture", "picture_not_readable", Math.min(f, Math.max(0, e - p)));
	} catch {
		try {
			await _((e) => v(e) || e.matches(Y)), u("picture", "media_not_drawn", [...X(e)].filter((e) => e.matches(Y)).length);
		} catch {
			u("html", "html_not_drawn", 1), c.fillStyle = "#b3261e", c.fillRect(0, 0, i, 28), c.fillStyle = "#fff", c.font = "13px system-ui, sans-serif", c.fillText("The HTML of this page could not be drawn. It is not blank on screen.", 8, 18);
		}
	}
	let y = await new Promise((e) => s.toBlob(e, "image/png"));
	if (!y) throw Error("The browser could not make an image.");
	return {
		image: await y.arrayBuffer(),
		width: i,
		height: a,
		scale: o,
		skipped: l
	};
}
// src/theme.ts
var $e = 0;
function Z({ theme: e, locale: t }) {
	let n = document.documentElement;
	for (let [t, r] of Object.entries(e.variables)) n.style.setProperty(t, r);
	n.dataset.theme = e.mode, n.dataset.look = String($e += 1), n.style.colorScheme = e.mode, n.lang = t;
}
function et(e) {
	return getComputedStyle(document.documentElement).getPropertyValue(e).trim();
}
function tt() {
	return matchMedia("(prefers-reduced-motion: reduce)").matches;
}
// src/client.ts
var nt = "1", rt = {
	conflict: "conflict",
	saved: "saved",
	discarded: "discarded",
	failed: "failed"
}, Q = class extends Error {
	reason;
	detail;
	constructor(e, t, n) {
		super(t), this.reason = e, this.detail = n, this.name = "ViewRequestError";
	}
}, it = 8388608, $ = (e) => e instanceof ArrayBuffer ? [e] : Array.isArray(e) ? e.flatMap($) : e && typeof e == "object" ? Object.values(e).flatMap($) : [], at = (e) => e === "unknown_method" ? -32601 : e === "invalid_request" ? -32602 : -32e3;
async function ot(t = {}) {
	let n = window.parent;
	if (n === window) throw new Q("unavailable", "Open this page as a view of its plugin in CLIO.");
	let r = /* @__PURE__ */ new Map(), a = /* @__PURE__ */ new Map(), o = /* @__PURE__ */ new Map(), c = /* @__PURE__ */ new Map(), l = 1, u, d, f = [], p = /* @__PURE__ */ new Set(), m = [], h = (e) => n.postMessage({
		jsonrpc: "2.0",
		...e
	}, "*", $(e)), g = (e, t = {}) => h({
		method: e,
		params: t
	}), _ = (e, t, { signal: n } = {}) => {
		let i = l++;
		return {
			id: i,
			answer: new Promise((a, o) => {
				let s = () => {
					r.delete(i) && (g("notifications/cancelled", { requestId: i }), o(new Q("cancelled", `${e} was cancelled.`)));
				};
				if (n?.aborted) {
					o(new Q("cancelled", `${e} was cancelled.`));
					return;
				}
				let c = () => n?.removeEventListener("abort", s);
				n?.addEventListener("abort", s, { once: !0 }), r.set(i, {
					resolve: (e) => (c(), a(e)),
					reject: (e) => (c(), o(e))
				}), h({
					id: i,
					method: e,
					params: t
				});
			})
		};
	}, v = ({ progress: e, ...t }, n) => {
		if (!e) return n({}, t).answer;
		let r = l++;
		return c.set(r, e), n({ _meta: { progressToken: r } }, t).answer.finally(() => c.delete(r));
	}, y = new i((e, t) => _("clio/media", { kind: e }, t), (e) => g("notifications/cancelled", { requestId: e })), b = /* @__PURE__ */ new Map(), x = (e, t) => _(e, t).answer.then(() => void 0), S = {
		"clio/focus": async ({ locator: e }) => ({ found: await t.focus?.(e) ?? !1 }),
		"clio/look": async (e) => {
			let { image: n, width: r, height: i, scale: a, skipped: o = [] } = await (t.look ? t.look(e) : Qe(document.body, e));
			return {
				image: n,
				width: r,
				height: i,
				scale: a,
				skipped: o,
				lines: m
			};
		},
		"clio/export": async ({ id: e }) => {
			if (!t.export) throw new Q("not_found", `This view exports no ${e}.`);
			let { name: n, mimeType: r, bytes: i } = await t.export(e);
			return {
				name: n,
				mimeType: r,
				bytes: i
			};
		},
		"clio/contents": async () => {
			if (!t.contents) throw new Q("not_found", "This view has no contents to copy.");
			return { text: await t.contents() };
		}
	}, C = {
		"clio/control": (e) => void t.control?.(e),
		"clio/data/changed": ({ request: e, ...t }) => {
			let n = a.get(e);
			if (!n) return;
			if (!("error" in t)) {
				n.changed(t);
				return;
			}
			a.delete(e);
			let { reason: r, message: i, detail: o } = t.error;
			n.failed?.(new Q(r, i, o));
		},
		"clio/answer/changed": ({ request: e, ...t }) => b.get(e)?.take(t),
		"clio/media/data": ({ request: e, bytes: t }) => y.data(e, t),
		"clio/media/ended": ({ request: e }) => y.ended(e),
		"clio/file/changed": (e) => {
			({file: d, companions: f} = e), t.fileChanged?.(e.file, e.companions);
		},
		"clio/file/proposal": (e) => {
			t.proposal?.(e), e.state !== rt.conflict && (o.get(e.proposal)?.(e), o.delete(e.proposal));
		},
		"notifications/progress": (e) => c.get(e.progressToken)?.(e),
		"ui/notifications/host-context-changed": (e) => {
			u = {
				...u,
				...e
			}, Z(u), t.context?.(u);
		}
	}, w = async (e, t, n) => {
		try {
			let r = S[t];
			if (!r) throw new Q("unknown_method", `This kit has no ${t}.`);
			h({
				id: e,
				result: await r(n)
			});
		} catch (t) {
			let n = t instanceof Q ? t.reason : "plugin_failed", r = t instanceof Error ? t.message : String(t);
			h({
				id: e,
				error: {
					code: at(n),
					message: r,
					data: { reason: n }
				}
			});
		}
	};
	window.addEventListener("message", ({ source: e, data: t }) => {
		if (e !== n || t?.jsonrpc !== "2.0") return;
		let { id: i, method: a, params: o, result: s, error: c } = t;
		if (a !== void 0) {
			i === void 0 ? C[a]?.(o ?? {}) : w(i, a, o ?? {});
			return;
		}
		let l = i === void 0 ? void 0 : r.get(i);
		l && (r.delete(i), c ? l.reject(new Q(c.data?.reason ?? "plugin_failed", c.message, c.data?.detail)) : l.resolve(s));
	}), window.addEventListener("keydown", (e) => {
		e.key === "Escape" && !e.defaultPrevented && !e.isComposing && g("clio/leave");
	});
	let T = await _("ui/initialize", { protocolVersion: "1" }).answer;
	u = T.hostContext, d = u.file, f = u.companions ?? [], p = new Set(T.off.map((e) => e.request)), Z(u);
	let E = async (e, t) => u.allowed.includes(e) || (await _("clio/allow", { capability: e }, t).answer).allowed;
	y.offer(), s(() => {
		u.allowed.includes("live_connections") || E("live_connections").catch((e) => console.warn(e));
	});
	let D = (e, t, { signal: n, ...r } = {}) => {
		let { target: i = { kind: "open" }, version: a } = r, o = {
			target: i,
			start: e,
			length: t,
			...a === void 0 ? {} : { version: a }
		};
		return _("clio/file/read", o, { signal: n }).answer;
	};
	return {
		get context() {
			return u;
		},
		get file() {
			return d;
		},
		get companions() {
			return f;
		},
		offers: (e) => !p.has(e),
		ready: () => g("ui/notifications/initialized"),
		data: (e, t = {}, n = {}) => v(n, (n, r) => _("clio/data", {
			name: e,
			args: t,
			follow: !1,
			...n
		}, r)),
		follow: (e, t, n, r) => {
			let { id: i, answer: o } = _("clio/data", {
				name: e,
				args: t,
				follow: !0
			});
			return a.set(i, {
				changed: n,
				failed: r
			}), o.then((e) => {
				a.has(i) && n(e);
			}, (e) => {
				a.delete(i) && r?.(e);
			}), () => {
				a.delete(i) && g("notifications/cancelled", { requestId: i });
			};
		},
		read: D,
		readAll: async (e = {}) => {
			let t = await D(0, it, e), { size: n, version: r } = t;
			if (t.bytes.byteLength >= n) return t.bytes;
			let i = new Uint8Array(n);
			i.set(new Uint8Array(t.bytes));
			for (let a = t.bytes.byteLength; a < n;) {
				let { bytes: t } = await D(a, it, {
					...e,
					version: r
				});
				if (!t.byteLength) break;
				i.set(new Uint8Array(t), a), a += t.byteLength;
			}
			return i.buffer;
		},
		propose: async (e, t, n = {}) => {
			let { signal: r } = n, { id: i, answer: a } = _("clio/file/propose", {
				files: e.map((e) => ({
					target: { kind: "open" },
					...e
				})),
				summary: t
			}, n), { proposal: s } = await a;
			return new Promise((e, t) => {
				let n = () => {
					o.delete(s) && (g("notifications/cancelled", { requestId: i }), t(new Q("cancelled", "The proposal was withdrawn.")));
				};
				r?.addEventListener("abort", n, { once: !0 }), o.set(s, (t) => {
					r?.removeEventListener("abort", n), e(t);
				});
			});
		},
		save: async ({ target: e = { kind: "open" }, bytes: t, version: n }, r, i) => {
			let { file: a } = await _("clio/file/save", {
				target: e,
				bytes: t,
				version: n,
				summary: r
			}, i).answer;
			return e.kind === "open" && (d = a), a;
		},
		callTool: (e, t = {}, n = {}) => v(n, (n, r) => _("tools/call", {
			name: e,
			arguments: t,
			...n
		}, r)),
		controls: (e) => x("clio/controls", e),
		state: (e) => (m = e, p.has("clio/state") ? Promise.resolve() : x("clio/state", { lines: e })),
		selection: (e) => p.has("clio/selection") ? Promise.resolve() : x("clio/selection", { selection: e }),
		remember: (e, { everywhere: t = !1 } = {}) => x("clio/memory", {
			value: e,
			everywhere: t
		}),
		open: (e) => x("clio/open", { target: e }),
		allow: E,
		enlarge: async (e) => (await _("clio/enlarge", { enlarged: e }).answer).enlarged,
		followAnswer: (t, { thinking: n = !1, failed: r } = {}) => {
			let { id: i, answer: a } = _("clio/answer", { thinking: n }), o = new e(t);
			return b.set(i, o), a.then(({ answer: e }) => e && b.has(i) && o.take(e), (e) => {
				b.delete(i) && r?.(e);
			}), () => {
				b.delete(i) && g("notifications/cancelled", { requestId: i });
			};
		},
		listen: async ({ untilPause: e = !0, ...t } = {}) => (await _("clio/listen", {
			action: "start",
			untilPause: e
		}, t).answer).outcome,
		stopListening: ({ discard: e = !1 } = {}) => x("clio/listen", { action: e ? "discard" : "finish" }),
		media: (e, t) => y.open(e, t),
		draft: (e) => x("clio/draft", { text: e }),
		link: async (e) => (await _("clio/link", { url: e }).answer).opened,
		unsupported: (e) => x("clio/unsupported", { message: e }),
		request: (e, t, n) => _(e, t, n).answer
	};
}
// src/talk.ts
function st(e, { words: t = {
	talk: "Talk",
	done: "Done"
}, ...n } = {}) {
	let r = document.createElement("button");
	r.type = "button", r.className = "clio-talk", r.hidden = !e.offers("clio/listen");
	let i = (e) => {
		r.setAttribute("aria-pressed", String(e)), r.textContent = e ? t.done : t.talk;
	};
	i(!1);
	let a = !1;
	return r.addEventListener("click", () => {
		a ? e.stopListening() : (a = !0, i(!0), n.start?.(), e.listen().then((e) => n.heard?.(e), (e) => n.failed?.(e.message)).finally(() => {
			a = !1, i(!1);
		}));
	}), r;
}
export { nt as PROTOCOL_VERSION, rt as ProposalState, Q as ViewRequestError, Z as applyTheme, ot as connect, Qe as drawView, tt as prefersReducedMotion, st as talkButton, et as themeValue };
