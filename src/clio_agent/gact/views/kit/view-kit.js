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
function _() {
	let e, t;
	try {
		t = process;
	} catch {}
	let n = t && t.env ? t.env.devicePixelRatio : null;
	return n && (e = parseInt(n, 10), Number.isNaN(e) && (e = 1)), e || window.devicePixelRatio || 1;
}
var v = 16384;
function y(e) {
	(e.width > v || e.height > v) && (e.width > v && e.height > v ? e.width > e.height ? (e.height *= v / e.width, e.width = v) : (e.width *= v / e.height, e.height = v) : e.width > v ? (e.height *= v / e.width, e.width = v) : (e.width *= v / e.height, e.height = v));
}
function b(e) {
	return new Promise((t, n) => {
		let r = new Image();
		r.onload = () => {
			r.decode().then(() => {
				requestAnimationFrame(() => t(r));
			});
		}, r.onerror = n, r.crossOrigin = "anonymous", r.decoding = "async", r.src = e;
	});
}
async function x(e) {
	return Promise.resolve().then(() => new XMLSerializer().serializeToString(e)).then(encodeURIComponent).then((e) => `data:image/svg+xml;charset=utf-8,${e}`);
}
async function S(e, t, n) {
	let r = "http://www.w3.org/2000/svg", i = document.createElementNS(r, "svg"), a = document.createElementNS(r, "foreignObject");
	return i.setAttribute("width", `${t}`), i.setAttribute("height", `${n}`), i.setAttribute("viewBox", `0 0 ${t} ${n}`), a.setAttribute("width", "100%"), a.setAttribute("height", "100%"), a.setAttribute("x", "0"), a.setAttribute("y", "0"), a.setAttribute("externalResourcesRequired", "true"), i.appendChild(a), a.appendChild(e), x(i);
}
var C = (e, t) => {
	if (e instanceof t) return !0;
	let n = Object.getPrototypeOf(e);
	return n === null ? !1 : n.constructor.name === t.name || C(n, t);
};
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-pseudos.js
function w(e) {
	let t = e.getPropertyValue("content");
	return `${e.cssText} content: '${t.replace(/'|"/g, "")}';`;
}
function T(e, t) {
	return f(t).map((t) => `${t}: ${e.getPropertyValue(t)}${e.getPropertyPriority(t) ? " !important" : ""};`).join(" ");
}
function E(e, t, n, r) {
	let i = `.${e}:${t}`, a = n.cssText ? w(n) : T(n, r);
	return document.createTextNode(`${i}{${a}}`);
}
function D(e, t, n, r) {
	let i = window.getComputedStyle(e, n), a = i.getPropertyValue("content");
	if (a === "" || a === "none") return;
	let o = l();
	try {
		t.className = `${t.className} ${o}`;
	} catch {
		return;
	}
	let s = document.createElement("style");
	s.appendChild(E(o, n, i, r)), t.appendChild(s);
}
function ee(e, t, n) {
	D(e, t, ":before", n), D(e, t, ":after", n);
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/mimes.js
var O = "application/font-woff", k = "image/jpeg", te = {
	woff: O,
	woff2: O,
	ttf: "application/font-truetype",
	eot: "application/vnd.ms-fontobject",
	png: "image/png",
	jpg: k,
	jpeg: k,
	gif: "image/gif",
	tiff: "image/tiff",
	svg: "image/svg+xml",
	webp: "image/webp"
};
function ne(e) {
	let t = /\.([^./]*?)$/g.exec(e);
	return t ? t[1] : "";
}
function A(e) {
	return te[ne(e).toLowerCase()] || "";
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/dataurl.js
function re(e) {
	return e.split(/,/)[1];
}
function j(e) {
	return e.search(/^(data:)/) !== -1;
}
function M(e, t) {
	return `data:${t};base64,${e}`;
}
async function N(e, t, n) {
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
var P = {};
function ie(e, t, n) {
	let r = e.replace(/\?.*/, "");
	return n && (r = e), /ttf|otf|eot|woff2?/i.test(r) && (r = r.replace(/.*\//, "")), t ? `[${t}]${r}` : r;
}
async function F(e, t, n) {
	let r = ie(e, t, n.includeQueryParams);
	if (P[r] != null) return P[r];
	n.cacheBust && (e += (/\?/.test(e) ? "&" : "?") + (/* @__PURE__ */ new Date()).getTime());
	let i;
	try {
		i = M(await N(e, n.fetchRequestInit, ({ res: e, result: n }) => (t ||= e.headers.get("Content-Type") || "", re(n))), t);
	} catch (t) {
		i = n.imagePlaceholder || "";
		let r = `Failed to fetch resource: ${e}`;
		t && (r = typeof t == "string" ? t : t.message), r && console.warn(r);
	}
	return P[r] = i, i;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-node.js
async function ae(e) {
	let t = e.toDataURL();
	return t === "data:," ? e.cloneNode(!1) : b(t);
}
async function oe(e, t) {
	if (e.currentSrc) {
		let t = document.createElement("canvas"), n = t.getContext("2d");
		return t.width = e.clientWidth, t.height = e.clientHeight, n?.drawImage(e, 0, 0, t.width, t.height), b(t.toDataURL());
	}
	let n = e.poster;
	return b(await F(n, A(n), t));
}
async function se(e, t) {
	try {
		if (e?.contentDocument?.body) return await L(e.contentDocument.body, t, !0);
	} catch {}
	return e.cloneNode(!1);
}
async function ce(e, t) {
	return C(e, HTMLCanvasElement) ? ae(e) : C(e, HTMLVideoElement) ? oe(e, t) : C(e, HTMLIFrameElement) ? se(e, t) : e.cloneNode(I(e));
}
var le = (e) => e.tagName != null && e.tagName.toUpperCase() === "SLOT", I = (e) => e.tagName != null && e.tagName.toUpperCase() === "SVG";
async function ue(e, t, n) {
	if (I(t)) return t;
	let r = [];
	return r = le(e) && e.assignedNodes ? u(e.assignedNodes()) : C(e, HTMLIFrameElement) && e.contentDocument?.body ? u(e.contentDocument.body.childNodes) : u((e.shadowRoot ?? e).childNodes), r.length === 0 || C(e, HTMLVideoElement) || await r.reduce((e, r) => e.then(() => L(r, n)).then((e) => {
		e && t.appendChild(e);
	}), Promise.resolve()), t;
}
function de(e, t, n) {
	let r = t.style;
	if (!r) return;
	let i = window.getComputedStyle(e);
	i.cssText ? (r.cssText = i.cssText, r.transformOrigin = i.transformOrigin) : f(n).forEach((n) => {
		let a = i.getPropertyValue(n);
		n === "font-size" && a.endsWith("px") && (a = `${Math.floor(parseFloat(a.substring(0, a.length - 2))) - .1}px`), C(e, HTMLIFrameElement) && n === "display" && a === "inline" && (a = "block"), n === "d" && t.getAttribute("d") && (a = `path(${t.getAttribute("d")})`), r.setProperty(n, a, i.getPropertyPriority(n));
	});
}
function fe(e, t) {
	C(e, HTMLTextAreaElement) && (t.innerHTML = e.value), C(e, HTMLInputElement) && t.setAttribute("value", e.value);
}
function pe(e, t) {
	if (C(e, HTMLSelectElement)) {
		let n = t, r = Array.from(n.children).find((t) => e.value === t.getAttribute("value"));
		r && r.setAttribute("selected", "");
	}
}
function me(e, t, n) {
	return C(t, Element) && (de(e, t, n), ee(e, t, n), fe(e, t), pe(e, t)), t;
}
async function he(e, t) {
	let n = e.querySelectorAll ? e.querySelectorAll("use") : [];
	if (n.length === 0) return e;
	let r = {};
	for (let i = 0; i < n.length; i++) {
		let a = n[i].getAttribute("xlink:href");
		if (a) {
			let n = e.querySelector(a), i = document.querySelector(a);
			!n && i && !r[a] && (r[a] = await L(i, t, !0));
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
async function L(e, t, n) {
	return !n && t.filter && !t.filter(e) ? null : Promise.resolve(e).then((e) => ce(e, t)).then((n) => ue(e, n, t)).then((n) => me(e, n, t)).then((e) => he(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-resources.js
var R = /url\((['"]?)([^'"]+?)\1\)/g, ge = /url\([^)]+\)\s*format\((["']?)([^"']+)\1\)/g, _e = /src:\s*(?:url\([^)]+\)\s*format\([^)]+\)[,;]\s*)+/g;
function ve(e) {
	let t = e.replace(/([.*+?^${}()|\[\]\/\\])/g, "\\$1");
	return RegExp(`(url\\(['"]?)(${t})(['"]?\\))`, "g");
}
function ye(e) {
	let t = [];
	return e.replace(R, (e, n, r) => (t.push(r), e)), t.filter((e) => !j(e));
}
async function be(e, t, n, r, i) {
	try {
		let a = n ? c(t, n) : t, o = A(t), s;
		return s = i ? M(await i(a), o) : await F(a, o, r), e.replace(ve(t), `$1${s}$3`);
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
function z(e) {
	return e.search(R) !== -1;
}
async function B(e, t, n) {
	if (!z(e)) return e;
	let r = xe(e, n);
	return ye(r).reduce((e, r) => e.then((e) => be(e, r, t, n)), Promise.resolve(r));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-images.js
async function V(e, t, n) {
	let r = t.style?.getPropertyValue(e);
	if (r) {
		let i = await B(r, null, n);
		return t.style.setProperty(e, i, t.style.getPropertyPriority(e)), !0;
	}
	return !1;
}
async function Se(e, t) {
	await V("background", e, t) || await V("background-image", e, t), await V("mask", e, t) || await V("-webkit-mask", e, t) || await V("mask-image", e, t) || await V("-webkit-mask-image", e, t);
}
async function Ce(e, t) {
	let n = C(e, HTMLImageElement);
	if ((!n || j(e.src)) && (!C(e, SVGImageElement) || j(e.href.baseVal))) return;
	let r = n ? e.src : e.href.baseVal, i = await F(r, A(r), t);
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
	let n = u(e.childNodes).map((e) => H(e, t));
	await Promise.all(n).then(() => e);
}
async function H(e, t) {
	C(e, Element) && (await Se(e, t), await Ce(e, t), await we(e, t));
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
var U = {};
async function W(e) {
	let t = U[e];
	return t ?? (t = {
		url: e,
		cssText: await (await fetch(e)).text()
	}, U[e] = t), t;
}
async function G(e, t) {
	let n = e.cssText, r = /url\(["']?([^"')]+)["']?\)/g, i = (n.match(/url\([^)]+\)/g) || []).map(async (i) => {
		let a = i.replace(r, "$1");
		return a.startsWith("https://") || (a = new URL(a, e.url).href), N(a, t.fetchRequestInit, ({ result: e }) => (n = n.replace(i, `url(${e})`), [i, e]));
	});
	return Promise.all(i).then(() => n);
}
function K(e) {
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
					let a = i + 1, o = e.href, s = W(o).then((e) => G(e, t)).then((e) => K(e).forEach((e) => {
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
			n.href != null && r.push(W(n.href).then((e) => G(e, t)).then((e) => K(e).forEach((e) => {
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
	return e.filter((e) => e.type === CSSRule.FONT_FACE_RULE).filter((e) => z(e.style.getPropertyValue("src")));
}
async function Oe(e, t) {
	if (e.ownerDocument == null) throw Error("Provided element is not within a Document");
	return De(await Ee(u(e.ownerDocument.styleSheets), t));
}
function q(e) {
	return e.trim().replace(/["']/g, "");
}
function ke(e) {
	let t = /* @__PURE__ */ new Set();
	function n(e) {
		(e.style.fontFamily || getComputedStyle(e).fontFamily).split(",").forEach((e) => {
			t.add(q(e));
		}), Array.from(e.children).forEach((e) => {
			e instanceof HTMLElement && n(e);
		});
	}
	return n(e), t;
}
async function Ae(e, t) {
	let n = await Oe(e, t), r = ke(e);
	return (await Promise.all(n.filter((e) => r.has(q(e.style.fontFamily))).map((e) => {
		let n = e.parentStyleSheet ? e.parentStyleSheet.href : null;
		return B(e.cssText, n, t);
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
	let { width: n, height: r } = g(e, t), i = await L(e, t, !0);
	return await je(i, t), await H(i, t), Te(i, t), await S(i, n, r);
}
async function Ne(e, t = {}) {
	let { width: n, height: r } = g(e, t), i = await b(await Me(e, t)), a = document.createElement("canvas"), o = a.getContext("2d"), s = t.pixelRatio || _(), c = t.canvasWidth || n, l = t.canvasHeight || r;
	return a.width = c * s, a.height = l * s, t.skipAutoScale || y(a), a.style.width = `${c}`, a.style.height = `${l}`, t.backgroundColor && (o.fillStyle = t.backgroundColor, o.fillRect(0, 0, a.width, a.height)), o.drawImage(i, 0, 0, a.width, a.height), a;
}
// src/picture.ts
function Pe(e) {
	for (let t = e; t; t = t.parentElement) {
		let e = getComputedStyle(t).backgroundColor;
		if (e && e !== "transparent" && !/,\s*0\)$|\/\s*0\)$/u.test(e)) return e;
	}
	return getComputedStyle(document.documentElement).colorScheme === "dark" ? "#000" : "#fff";
}
async function J(e, { maxSide: t, scale: n }) {
	let r = e.getBoundingClientRect(), i = Math.min(r.width, innerWidth), a = Math.min(r.height, innerHeight);
	if (!i || !a) throw Error("The view has no size on screen.");
	let o = Math.min(n, t / Math.max(i, a)), s = document.createElement("canvas");
	s.width = Math.max(1, Math.round(i * o)), s.height = Math.max(1, Math.round(a * o));
	let c = s.getContext("2d");
	if (!c) throw Error("The browser could not make an image.");
	let l = [];
	c.fillStyle = Pe(e), c.fillRect(0, 0, s.width, s.height), c.scale(o, o);
	for (let t of e.querySelectorAll("canvas")) {
		let e = t.getBoundingClientRect();
		if (e.width && e.height && t.width && t.height) try {
			c.drawImage(t, e.left, e.top, e.width, e.height);
		} catch {
			l.push({
				what: "canvas",
				reason: "canvas_not_readable",
				count: 1
			});
		}
	}
	try {
		let t = await Ne(e, {
			pixelRatio: o,
			skipFonts: !0,
			style: { background: "transparent" }
		});
		c.drawImage(t, r.left, r.top, r.width, r.height);
	} catch {
		l.push({
			what: "html",
			reason: "html_not_drawn",
			count: 1
		});
	}
	let u = await new Promise((e) => s.toBlob(e, "image/png"));
	if (!u) throw Error("The browser could not make an image.");
	return {
		image: await u.arrayBuffer(),
		width: i,
		height: a,
		scale: o,
		skipped: l
	};
}
// src/theme.ts
var Fe = 0;
function Y({ theme: e, locale: t }) {
	let n = document.documentElement;
	for (let [t, r] of Object.entries(e.variables)) n.style.setProperty(t, r);
	n.dataset.theme = e.mode, n.dataset.look = String(Fe += 1), n.style.colorScheme = e.mode, n.lang = t;
}
function Ie(e) {
	return getComputedStyle(document.documentElement).getPropertyValue(e).trim();
}
function Le() {
	return matchMedia("(prefers-reduced-motion: reduce)").matches;
}
// src/client.ts
var Re = "1", X = {
	conflict: "conflict",
	saved: "saved",
	discarded: "discarded",
	failed: "failed"
}, Z = class extends Error {
	reason;
	detail;
	constructor(e, t, n) {
		super(t), this.reason = e, this.detail = n, this.name = "ViewRequestError";
	}
}, Q = 8388608, $ = (e) => e instanceof ArrayBuffer ? [e] : Array.isArray(e) ? e.flatMap($) : e && typeof e == "object" ? Object.values(e).flatMap($) : [], ze = (e) => e === "unknown_method" ? -32601 : e === "invalid_request" ? -32602 : -32e3;
async function Be(t = {}) {
	let n = window.parent;
	if (n === window) throw new Z("unavailable", "Open this page as a view of its plugin in CLIO.");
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
					r.delete(i) && (g("notifications/cancelled", { requestId: i }), o(new Z("cancelled", `${e} was cancelled.`)));
				};
				if (n?.aborted) {
					o(new Z("cancelled", `${e} was cancelled.`));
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
			let { image: n, width: r, height: i, scale: a, skipped: o = [] } = await (t.look ? t.look(e) : J(document.body, e));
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
			if (!t.export) throw new Z("not_found", `This view exports no ${e}.`);
			let { name: n, mimeType: r, bytes: i } = await t.export(e);
			return {
				name: n,
				mimeType: r,
				bytes: i
			};
		},
		"clio/contents": async () => {
			if (!t.contents) throw new Z("not_found", "This view has no contents to copy.");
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
			n.failed?.(new Z(r, i, o));
		},
		"clio/answer/changed": ({ request: e, ...t }) => b.get(e)?.take(t),
		"clio/media/data": ({ request: e, bytes: t }) => y.data(e, t),
		"clio/media/ended": ({ request: e }) => y.ended(e),
		"clio/file/changed": (e) => {
			({file: d, companions: f} = e), t.fileChanged?.(e.file, e.companions);
		},
		"clio/file/proposal": (e) => {
			t.proposal?.(e), e.state !== X.conflict && (o.get(e.proposal)?.(e), o.delete(e.proposal));
		},
		"notifications/progress": (e) => c.get(e.progressToken)?.(e),
		"ui/notifications/host-context-changed": (e) => {
			u = {
				...u,
				...e
			}, Y(u), t.context?.(u);
		}
	}, w = async (e, t, n) => {
		try {
			let r = S[t];
			if (!r) throw new Z("unknown_method", `This kit has no ${t}.`);
			h({
				id: e,
				result: await r(n)
			});
		} catch (t) {
			let n = t instanceof Z ? t.reason : "plugin_failed", r = t instanceof Error ? t.message : String(t);
			h({
				id: e,
				error: {
					code: ze(n),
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
		l && (r.delete(i), c ? l.reject(new Z(c.data?.reason ?? "plugin_failed", c.message, c.data?.detail)) : l.resolve(s));
	}), window.addEventListener("keydown", (e) => {
		e.key === "Escape" && !e.defaultPrevented && !e.isComposing && g("clio/leave");
	});
	let T = await _("ui/initialize", { protocolVersion: "1" }).answer;
	u = T.hostContext, d = u.file, f = u.companions ?? [], p = new Set(T.off.map((e) => e.request)), Y(u);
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
			let t = await D(0, Q, e), { size: n, version: r } = t;
			if (t.bytes.byteLength >= n) return t.bytes;
			let i = new Uint8Array(n);
			i.set(new Uint8Array(t.bytes));
			for (let a = t.bytes.byteLength; a < n;) {
				let { bytes: t } = await D(a, Q, {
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
					o.delete(s) && (g("notifications/cancelled", { requestId: i }), t(new Z("cancelled", "The proposal was withdrawn.")));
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
function Ve(e, { words: t = {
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
export { Re as PROTOCOL_VERSION, X as ProposalState, Z as ViewRequestError, Y as applyTheme, Be as connect, J as drawView, Le as prefersReducedMotion, Ve as talkButton, Ie as themeValue };
