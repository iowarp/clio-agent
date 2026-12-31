async function e(e) {
	let t = new AudioContext({ sampleRate: e }), n = URL.createObjectURL(new Blob(["\nregisterProcessor('clio-microphone', class extends AudioWorkletProcessor {\n  constructor() {\n    super();\n    this.runs = [];\n    this.at = 0;\n    this.port.onmessage = ({ data }) => {\n      this.runs.push(new Float32Array(data));\n      if (this.runs.reduce((sum, run) => sum + run.length, 0) > sampleRate) {\n        this.runs = this.runs.slice(-2);\n        this.at = 0;\n      }\n    };\n  }\n  process(_inputs, [[out]]) {\n    for (let index = 0; index < out.length && this.runs.length; index += 1) {\n      out[index] = this.runs[0][this.at];\n      this.at += 1;\n      if (this.at === this.runs[0].length) {\n        this.runs.shift();\n        this.at = 0;\n      }\n    }\n    return true;\n  }\n});"], { type: "text/javascript" }));
	try {
		await t.audioWorklet.addModule(n);
	} finally {
		URL.revokeObjectURL(n);
	}
	let r = new AudioWorkletNode(t, "clio-microphone", { numberOfInputs: 0 }), i = t.createMediaStreamDestination();
	return r.connect(i), await t.resume(), {
		stream: i.stream,
		running: {
			data: (e) => r.port.postMessage(e, [e]),
			end: () => void t.close()
		}
	};
}
function t(e, t) {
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
var n = class {
	send;
	cancel;
	running = /* @__PURE__ */ new Map();
	constructor(e, t) {
		this.send = e, this.cancel = t;
	}
	async open(n, r) {
		let { id: i, answer: a } = this.send(n, r), { rate: o = 48e3, width: s = 640, height: c = 480 } = await a, { stream: l, running: u } = n === "microphone" ? await e(o) : t(s, c), [d] = l.getTracks(), f = d.stop.bind(d);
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
}, r = !1, i;
function a(e) {
	i = e, r && e();
}
typeof RTCPeerConnection == "function" && (window.RTCPeerConnection = class extends RTCPeerConnection {
	constructor(...e) {
		super(...e), r = !0, i?.();
	}
});
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/util.js
function o(e, t) {
	if (e.match(/^[a-z]+:\/\//i)) return e;
	if (e.match(/^\/\//)) return window.location.protocol + e;
	if (e.match(/^[a-z]+:/i)) return e;
	let n = document.implementation.createHTMLDocument(), r = n.createElement("base"), i = n.createElement("a");
	return n.head.appendChild(r), n.body.appendChild(i), t && (r.href = t), i.href = e, i.href;
}
var s = (() => {
	let e = 0, t = () => `0000${(Math.random() * 36 ** 4 | 0).toString(36)}`.slice(-4);
	return () => (e += 1, `u${t()}${e}`);
})();
function c(e) {
	let t = [];
	for (let n = 0, r = e.length; n < r; n++) t.push(e[n]);
	return t;
}
var l = null;
function u(e = {}) {
	return l || (e.includeStyleProperties ? (l = e.includeStyleProperties, l) : (l = c(window.getComputedStyle(document.documentElement)), l));
}
function d(e, t) {
	let n = (e.ownerDocument.defaultView || window).getComputedStyle(e).getPropertyValue(t);
	return n ? parseFloat(n.replace("px", "")) : 0;
}
function f(e) {
	let t = d(e, "border-left-width"), n = d(e, "border-right-width");
	return e.clientWidth + t + n;
}
function p(e) {
	let t = d(e, "border-top-width"), n = d(e, "border-bottom-width");
	return e.clientHeight + t + n;
}
function m(e, t = {}) {
	return {
		width: t.width || f(e),
		height: t.height || p(e)
	};
}
function h() {
	let e, t;
	try {
		t = process;
	} catch {}
	let n = t && t.env ? t.env.devicePixelRatio : null;
	return n && (e = parseInt(n, 10), Number.isNaN(e) && (e = 1)), e || window.devicePixelRatio || 1;
}
var g = 16384;
function _(e) {
	(e.width > g || e.height > g) && (e.width > g && e.height > g ? e.width > e.height ? (e.height *= g / e.width, e.width = g) : (e.width *= g / e.height, e.height = g) : e.width > g ? (e.height *= g / e.width, e.width = g) : (e.width *= g / e.height, e.height = g));
}
function v(e) {
	return new Promise((t, n) => {
		let r = new Image();
		r.onload = () => {
			r.decode().then(() => {
				requestAnimationFrame(() => t(r));
			});
		}, r.onerror = n, r.crossOrigin = "anonymous", r.decoding = "async", r.src = e;
	});
}
async function y(e) {
	return Promise.resolve().then(() => new XMLSerializer().serializeToString(e)).then(encodeURIComponent).then((e) => `data:image/svg+xml;charset=utf-8,${e}`);
}
async function b(e, t, n) {
	let r = "http://www.w3.org/2000/svg", i = document.createElementNS(r, "svg"), a = document.createElementNS(r, "foreignObject");
	return i.setAttribute("width", `${t}`), i.setAttribute("height", `${n}`), i.setAttribute("viewBox", `0 0 ${t} ${n}`), a.setAttribute("width", "100%"), a.setAttribute("height", "100%"), a.setAttribute("x", "0"), a.setAttribute("y", "0"), a.setAttribute("externalResourcesRequired", "true"), i.appendChild(a), a.appendChild(e), y(i);
}
var x = (e, t) => {
	if (e instanceof t) return !0;
	let n = Object.getPrototypeOf(e);
	return n === null ? !1 : n.constructor.name === t.name || x(n, t);
};
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-pseudos.js
function S(e) {
	let t = e.getPropertyValue("content");
	return `${e.cssText} content: '${t.replace(/'|"/g, "")}';`;
}
function C(e, t) {
	return u(t).map((t) => `${t}: ${e.getPropertyValue(t)}${e.getPropertyPriority(t) ? " !important" : ""};`).join(" ");
}
function w(e, t, n, r) {
	let i = `.${e}:${t}`, a = n.cssText ? S(n) : C(n, r);
	return document.createTextNode(`${i}{${a}}`);
}
function T(e, t, n, r) {
	let i = window.getComputedStyle(e, n), a = i.getPropertyValue("content");
	if (a === "" || a === "none") return;
	let o = s();
	try {
		t.className = `${t.className} ${o}`;
	} catch {
		return;
	}
	let c = document.createElement("style");
	c.appendChild(w(o, n, i, r)), t.appendChild(c);
}
function ee(e, t, n) {
	T(e, t, ":before", n), T(e, t, ":after", n);
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/mimes.js
var E = "application/font-woff", D = "image/jpeg", te = {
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
function ne(e) {
	let t = /\.([^./]*?)$/g.exec(e);
	return t ? t[1] : "";
}
function O(e) {
	return te[ne(e).toLowerCase()] || "";
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/dataurl.js
function re(e) {
	return e.split(/,/)[1];
}
function k(e) {
	return e.search(/^(data:)/) !== -1;
}
function A(e, t) {
	return `data:${t};base64,${e}`;
}
async function j(e, t, n) {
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
var M = {};
function ie(e, t, n) {
	let r = e.replace(/\?.*/, "");
	return n && (r = e), /ttf|otf|eot|woff2?/i.test(r) && (r = r.replace(/.*\//, "")), t ? `[${t}]${r}` : r;
}
async function N(e, t, n) {
	let r = ie(e, t, n.includeQueryParams);
	if (M[r] != null) return M[r];
	n.cacheBust && (e += (/\?/.test(e) ? "&" : "?") + (/* @__PURE__ */ new Date()).getTime());
	let i;
	try {
		i = A(await j(e, n.fetchRequestInit, ({ res: e, result: n }) => (t ||= e.headers.get("Content-Type") || "", re(n))), t);
	} catch (t) {
		i = n.imagePlaceholder || "";
		let r = `Failed to fetch resource: ${e}`;
		t && (r = typeof t == "string" ? t : t.message), r && console.warn(r);
	}
	return M[r] = i, i;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-node.js
async function ae(e) {
	let t = e.toDataURL();
	return t === "data:," ? e.cloneNode(!1) : v(t);
}
async function oe(e, t) {
	if (e.currentSrc) {
		let t = document.createElement("canvas"), n = t.getContext("2d");
		return t.width = e.clientWidth, t.height = e.clientHeight, n?.drawImage(e, 0, 0, t.width, t.height), v(t.toDataURL());
	}
	let n = e.poster;
	return v(await N(n, O(n), t));
}
async function se(e, t) {
	try {
		if (e?.contentDocument?.body) return await I(e.contentDocument.body, t, !0);
	} catch {}
	return e.cloneNode(!1);
}
async function ce(e, t) {
	return x(e, HTMLCanvasElement) ? ae(e) : x(e, HTMLVideoElement) ? oe(e, t) : x(e, HTMLIFrameElement) ? se(e, t) : e.cloneNode(P(e));
}
var le = (e) => e.tagName != null && e.tagName.toUpperCase() === "SLOT", P = (e) => e.tagName != null && e.tagName.toUpperCase() === "SVG";
async function F(e, t, n) {
	if (P(t)) return t;
	let r = [];
	return r = le(e) && e.assignedNodes ? c(e.assignedNodes()) : x(e, HTMLIFrameElement) && e.contentDocument?.body ? c(e.contentDocument.body.childNodes) : c((e.shadowRoot ?? e).childNodes), r.length === 0 || x(e, HTMLVideoElement) || await r.reduce((e, r) => e.then(() => I(r, n)).then((e) => {
		e && t.appendChild(e);
	}), Promise.resolve()), t;
}
function ue(e, t, n) {
	let r = t.style;
	if (!r) return;
	let i = window.getComputedStyle(e);
	i.cssText ? (r.cssText = i.cssText, r.transformOrigin = i.transformOrigin) : u(n).forEach((n) => {
		let a = i.getPropertyValue(n);
		n === "font-size" && a.endsWith("px") && (a = `${Math.floor(parseFloat(a.substring(0, a.length - 2))) - .1}px`), x(e, HTMLIFrameElement) && n === "display" && a === "inline" && (a = "block"), n === "d" && t.getAttribute("d") && (a = `path(${t.getAttribute("d")})`), r.setProperty(n, a, i.getPropertyPriority(n));
	});
}
function de(e, t) {
	x(e, HTMLTextAreaElement) && (t.innerHTML = e.value), x(e, HTMLInputElement) && t.setAttribute("value", e.value);
}
function fe(e, t) {
	if (x(e, HTMLSelectElement)) {
		let n = t, r = Array.from(n.children).find((t) => e.value === t.getAttribute("value"));
		r && r.setAttribute("selected", "");
	}
}
function pe(e, t, n) {
	return x(t, Element) && (ue(e, t, n), ee(e, t, n), de(e, t), fe(e, t)), t;
}
async function me(e, t) {
	let n = e.querySelectorAll ? e.querySelectorAll("use") : [];
	if (n.length === 0) return e;
	let r = {};
	for (let i = 0; i < n.length; i++) {
		let a = n[i].getAttribute("xlink:href");
		if (a) {
			let n = e.querySelector(a), i = document.querySelector(a);
			!n && i && !r[a] && (r[a] = await I(i, t, !0));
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
async function I(e, t, n) {
	return !n && t.filter && !t.filter(e) ? null : Promise.resolve(e).then((e) => ce(e, t)).then((n) => F(e, n, t)).then((n) => pe(e, n, t)).then((e) => me(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-resources.js
var L = /url\((['"]?)([^'"]+?)\1\)/g, R = /url\([^)]+\)\s*format\((["']?)([^"']+)\1\)/g, z = /src:\s*(?:url\([^)]+\)\s*format\([^)]+\)[,;]\s*)+/g;
function he(e) {
	let t = e.replace(/([.*+?^${}()|\[\]\/\\])/g, "\\$1");
	return RegExp(`(url\\(['"]?)(${t})(['"]?\\))`, "g");
}
function ge(e) {
	let t = [];
	return e.replace(L, (e, n, r) => (t.push(r), e)), t.filter((e) => !k(e));
}
async function _e(e, t, n, r, i) {
	try {
		let a = n ? o(t, n) : t, s = O(t), c;
		return c = i ? A(await i(a), s) : await N(a, s, r), e.replace(he(t), `$1${c}$3`);
	} catch {}
	return e;
}
function ve(e, { preferredFontFormat: t }) {
	return t ? e.replace(z, (e) => {
		for (;;) {
			let [n, , r] = R.exec(e) || [];
			if (!r) return "";
			if (r === t) return `src: ${n};`;
		}
	}) : e;
}
function B(e) {
	return e.search(L) !== -1;
}
async function V(e, t, n) {
	if (!B(e)) return e;
	let r = ve(e, n);
	return ge(r).reduce((e, r) => e.then((e) => _e(e, r, t, n)), Promise.resolve(r));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-images.js
async function H(e, t, n) {
	let r = t.style?.getPropertyValue(e);
	if (r) {
		let i = await V(r, null, n);
		return t.style.setProperty(e, i, t.style.getPropertyPriority(e)), !0;
	}
	return !1;
}
async function ye(e, t) {
	await H("background", e, t) || await H("background-image", e, t), await H("mask", e, t) || await H("-webkit-mask", e, t) || await H("mask-image", e, t) || await H("-webkit-mask-image", e, t);
}
async function be(e, t) {
	let n = x(e, HTMLImageElement);
	if ((!n || k(e.src)) && (!x(e, SVGImageElement) || k(e.href.baseVal))) return;
	let r = n ? e.src : e.href.baseVal, i = await N(r, O(r), t);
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
async function xe(e, t) {
	let n = c(e.childNodes).map((e) => U(e, t));
	await Promise.all(n).then(() => e);
}
async function U(e, t) {
	x(e, Element) && (await ye(e, t), await be(e, t), await xe(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/apply-style.js
function Se(e, t) {
	let { style: n } = e;
	t.backgroundColor && (n.backgroundColor = t.backgroundColor), t.width && (n.width = `${t.width}px`), t.height && (n.height = `${t.height}px`);
	let r = t.style;
	return r != null && Object.keys(r).forEach((e) => {
		n[e] = r[e];
	}), e;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-webfonts.js
var W = {};
async function G(e) {
	let t = W[e];
	return t ?? (t = {
		url: e,
		cssText: await (await fetch(e)).text()
	}, W[e] = t), t;
}
async function K(e, t) {
	let n = e.cssText, r = /url\(["']?([^"')]+)["']?\)/g, i = (n.match(/url\([^)]+\)/g) || []).map(async (i) => {
		let a = i.replace(r, "$1");
		return a.startsWith("https://") || (a = new URL(a, e.url).href), j(a, t.fetchRequestInit, ({ result: e }) => (n = n.replace(i, `url(${e})`), [i, e]));
	});
	return Promise.all(i).then(() => n);
}
function q(e) {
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
async function Ce(e, t) {
	let n = [], r = [];
	return e.forEach((n) => {
		if ("cssRules" in n) try {
			c(n.cssRules || []).forEach((e, i) => {
				if (e.type === CSSRule.IMPORT_RULE) {
					let a = i + 1, o = e.href, s = G(o).then((e) => K(e, t)).then((e) => q(e).forEach((e) => {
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
			n.href != null && r.push(G(n.href).then((e) => K(e, t)).then((e) => q(e).forEach((e) => {
				a.insertRule(e, a.cssRules.length);
			})).catch((e) => {
				console.error("Error loading remote stylesheet", e);
			})), console.error("Error inlining remote css file", i);
		}
	}), Promise.all(r).then(() => (e.forEach((e) => {
		if ("cssRules" in e) try {
			c(e.cssRules || []).forEach((e) => {
				n.push(e);
			});
		} catch (t) {
			console.error(`Error while reading CSS rules from ${e.href}`, t);
		}
	}), n));
}
function we(e) {
	return e.filter((e) => e.type === CSSRule.FONT_FACE_RULE).filter((e) => B(e.style.getPropertyValue("src")));
}
async function Te(e, t) {
	if (e.ownerDocument == null) throw Error("Provided element is not within a Document");
	return we(await Ce(c(e.ownerDocument.styleSheets), t));
}
function J(e) {
	return e.trim().replace(/["']/g, "");
}
function Ee(e) {
	let t = /* @__PURE__ */ new Set();
	function n(e) {
		(e.style.fontFamily || getComputedStyle(e).fontFamily).split(",").forEach((e) => {
			t.add(J(e));
		}), Array.from(e.children).forEach((e) => {
			e instanceof HTMLElement && n(e);
		});
	}
	return n(e), t;
}
async function De(e, t) {
	let n = await Te(e, t), r = Ee(e);
	return (await Promise.all(n.filter((e) => r.has(J(e.style.fontFamily))).map((e) => {
		let n = e.parentStyleSheet ? e.parentStyleSheet.href : null;
		return V(e.cssText, n, t);
	}))).join("\n");
}
async function Oe(e, t) {
	let n = t.fontEmbedCSS == null ? t.skipFonts ? null : await De(e, t) : t.fontEmbedCSS;
	if (n) {
		let t = document.createElement("style"), r = document.createTextNode(n);
		t.appendChild(r), e.firstChild ? e.insertBefore(t, e.firstChild) : e.appendChild(t);
	}
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/index.js
async function ke(e, t = {}) {
	let { width: n, height: r } = m(e, t), i = await I(e, t, !0);
	return await Oe(i, t), await U(i, t), Se(i, t), await b(i, n, r);
}
async function Ae(e, t = {}) {
	let { width: n, height: r } = m(e, t), i = await v(await ke(e, t)), a = document.createElement("canvas"), o = a.getContext("2d"), s = t.pixelRatio || h(), c = t.canvasWidth || n, l = t.canvasHeight || r;
	return a.width = c * s, a.height = l * s, t.skipAutoScale || _(a), a.style.width = `${c}`, a.style.height = `${l}`, t.backgroundColor && (o.fillStyle = t.backgroundColor, o.fillRect(0, 0, a.width, a.height)), o.drawImage(i, 0, 0, a.width, a.height), a;
}
// src/picture.ts
function je(e) {
	for (let t = e; t; t = t.parentElement) {
		let e = getComputedStyle(t).backgroundColor;
		if (e && e !== "transparent" && !/,\s*0\)$|\/\s*0\)$/u.test(e)) return e;
	}
	return getComputedStyle(document.documentElement).colorScheme === "dark" ? "#000" : "#fff";
}
async function Y(e, { maxSide: t, scale: n }) {
	let r = e.getBoundingClientRect(), i = Math.min(r.width, innerWidth), a = Math.min(r.height, innerHeight);
	if (!i || !a) throw Error("The view has no size on screen.");
	let o = Math.min(n, t / Math.max(i, a)), s = document.createElement("canvas");
	s.width = Math.max(1, Math.round(i * o)), s.height = Math.max(1, Math.round(a * o));
	let c = s.getContext("2d");
	if (!c) throw Error("The browser could not make an image.");
	let l = [];
	c.fillStyle = je(e), c.fillRect(0, 0, s.width, s.height), c.scale(o, o);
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
		let t = await Ae(e, {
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
var Me = 0;
function X({ theme: e, locale: t }) {
	let n = document.documentElement;
	for (let [t, r] of Object.entries(e.variables)) n.style.setProperty(t, r);
	n.dataset.theme = e.mode, n.dataset.look = String(Me += 1), n.style.colorScheme = e.mode, n.lang = t;
}
function Ne(e) {
	return getComputedStyle(document.documentElement).getPropertyValue(e).trim();
}
function Pe() {
	return matchMedia("(prefers-reduced-motion: reduce)").matches;
}
// src/client.ts
var Fe = "1", Z = class extends Error {
	reason;
	constructor(e, t) {
		super(t), this.reason = e, this.name = "ViewRequestError";
	}
}, Q = 8388608, $ = (e) => e instanceof ArrayBuffer ? [e] : Array.isArray(e) ? e.flatMap($) : e && typeof e == "object" ? Object.values(e).flatMap($) : [], Ie = (e) => e === "unknown_method" ? -32601 : e === "invalid_request" ? -32602 : -32e3;
async function Le(e = {}) {
	let t = window.parent;
	if (t === window) throw new Z("unavailable", "Open this page as a view of its plugin in CLIO.");
	let r = /* @__PURE__ */ new Map(), i = /* @__PURE__ */ new Map(), o = /* @__PURE__ */ new Map(), s = 1, c, l, u = [], d = /* @__PURE__ */ new Set(), f = [], p = (e) => t.postMessage({
		jsonrpc: "2.0",
		...e
	}, "*", $(e)), m = (e, t = {}) => p({
		method: e,
		params: t
	}), h = (e, t, { signal: n } = {}) => {
		let i = s++;
		return {
			id: i,
			answer: new Promise((a, o) => {
				let s = () => {
					r.delete(i) && (m("notifications/cancelled", { requestId: i }), o(new Z("cancelled", `${e} was cancelled.`)));
				};
				if (n?.aborted) {
					o(new Z("cancelled", `${e} was cancelled.`));
					return;
				}
				let c = () => n?.removeEventListener("abort", s);
				n?.addEventListener("abort", s, { once: !0 }), r.set(i, {
					resolve: (e) => (c(), a(e)),
					reject: (e) => (c(), o(e))
				}), p({
					id: i,
					method: e,
					params: t
				});
			})
		};
	}, g = new n((e, t) => h("clio/media", { kind: e }, t), (e) => m("notifications/cancelled", { requestId: e })), _ = (e, t) => h(e, t).answer.then(() => void 0), v = {
		"clio/focus": async ({ locator: t }) => ({ found: await e.focus?.(t) ?? !1 }),
		"clio/look": async (t) => {
			let { image: n, width: r, height: i, scale: a, skipped: o = [] } = await (e.look ? e.look(t) : Y(document.body, t));
			return {
				image: n,
				width: r,
				height: i,
				scale: a,
				skipped: o,
				lines: f
			};
		},
		"clio/export": async ({ id: t }) => {
			if (!e.export) throw new Z("not_found", `This view exports no ${t}.`);
			let { name: n, mimeType: r, bytes: i } = await e.export(t);
			return {
				name: n,
				mimeType: r,
				bytes: i
			};
		},
		"clio/contents": async () => {
			if (!e.contents) throw new Z("not_found", "This view has no contents to copy.");
			return { text: await e.contents() };
		}
	}, y = {
		"clio/control": (t) => void e.control?.(t),
		"clio/data/changed": ({ request: e, ...t }) => {
			let n = i.get(e);
			n && ("error" in t ? (i.delete(e), n.failed?.(new Z(t.error.reason, t.error.message))) : n.changed(t));
		},
		"clio/media/data": ({ request: e, bytes: t }) => g.data(e, t),
		"clio/media/ended": ({ request: e }) => g.ended(e),
		"clio/file/changed": (t) => {
			({file: l, companions: u} = t), e.fileChanged?.(t.file, t.companions);
		},
		"clio/file/proposal": (t) => e.proposal?.(t),
		"notifications/progress": (e) => o.get(e.progressToken)?.(e),
		"ui/notifications/host-context-changed": (t) => {
			c = {
				...c,
				...t
			}, X(c), e.context?.(c);
		}
	}, b = async (e, t, n) => {
		try {
			let r = v[t];
			if (!r) throw new Z("unknown_method", `This kit has no ${t}.`);
			p({
				id: e,
				result: await r(n)
			});
		} catch (t) {
			let n = t instanceof Z ? t.reason : "plugin_failed", r = t instanceof Error ? t.message : String(t);
			p({
				id: e,
				error: {
					code: Ie(n),
					message: r,
					data: { reason: n }
				}
			});
		}
	};
	window.addEventListener("message", ({ source: e, data: n }) => {
		if (e !== t || n?.jsonrpc !== "2.0") return;
		let { id: i, method: a, params: o, result: s, error: c } = n;
		if (a !== void 0) {
			i === void 0 ? y[a]?.(o ?? {}) : b(i, a, o ?? {});
			return;
		}
		let l = i === void 0 ? void 0 : r.get(i);
		l && (r.delete(i), c ? l.reject(new Z(c.data?.reason ?? "plugin_failed", c.message)) : l.resolve(s));
	}), window.addEventListener("keydown", (e) => {
		e.key === "Escape" && !e.defaultPrevented && !e.isComposing && m("clio/leave");
	});
	let x = await h("ui/initialize", { protocolVersion: "1" }).answer;
	c = x.hostContext, l = c.file, u = c.companions ?? [], d = new Set(x.off.map((e) => e.request)), X(c);
	let S = async (e, t) => c.allowed.includes(e) || (await h("clio/allow", { capability: e }, t).answer).allowed;
	g.offer(), a(() => {
		c.allowed.includes("live_connections") || S("live_connections").catch((e) => console.warn(e));
	});
	let C = (e, t, { signal: n, ...r } = {}) => {
		let { target: i = { kind: "open" }, version: a } = r, o = {
			target: i,
			start: e,
			length: t,
			...a === void 0 ? {} : { version: a }
		};
		return h("clio/file/read", o, { signal: n }).answer;
	};
	return {
		get context() {
			return c;
		},
		get file() {
			return l;
		},
		get companions() {
			return u;
		},
		offers: (e) => !d.has(e),
		ready: () => m("ui/notifications/initialized"),
		data: (e, t = {}, n) => h("clio/data", {
			name: e,
			args: t,
			follow: !1
		}, n).answer,
		follow: (e, t, n, r) => {
			let { id: a, answer: o } = h("clio/data", {
				name: e,
				args: t,
				follow: !0
			});
			return i.set(a, {
				changed: n,
				failed: r
			}), o.then((e) => {
				i.has(a) && n(e);
			}, (e) => {
				i.delete(a) && r?.(e);
			}), () => {
				i.delete(a) && m("notifications/cancelled", { requestId: a });
			};
		},
		read: C,
		readAll: async (e = {}) => {
			let t = await C(0, Q, e), { size: n, version: r } = t;
			if (t.bytes.byteLength >= n) return t.bytes;
			let i = new Uint8Array(n);
			i.set(new Uint8Array(t.bytes));
			for (let a = t.bytes.byteLength; a < n;) {
				let { bytes: t } = await C(a, Q, {
					...e,
					version: r
				});
				if (!t.byteLength) break;
				i.set(new Uint8Array(t), a), a += t.byteLength;
			}
			return i.buffer;
		},
		propose: async (e, t, n) => (await h("clio/file/propose", {
			files: e,
			summary: t
		}, n).answer).proposal,
		callTool: (e, t = {}, { progress: n, ...r } = {}) => {
			let i = n ? s++ : void 0;
			return n && o.set(i, n), h("tools/call", {
				name: e,
				arguments: t,
				...n ? { _meta: { progressToken: i } } : {}
			}, r).answer.finally(() => o.delete(i));
		},
		controls: (e) => _("clio/controls", e),
		state: (e) => (f = e, d.has("clio/state") ? Promise.resolve() : _("clio/state", { lines: e })),
		selection: (e) => d.has("clio/selection") ? Promise.resolve() : _("clio/selection", { selection: e }),
		remember: (e, { everywhere: t = !1 } = {}) => _("clio/memory", {
			value: e,
			everywhere: t
		}),
		open: (e) => _("clio/open", { target: e }),
		allow: S,
		media: (e, t) => g.open(e, t),
		draft: (e) => _("clio/draft", { text: e }),
		link: async (e) => (await h("clio/link", { url: e }).answer).opened,
		unsupported: (e) => _("clio/unsupported", { message: e }),
		request: (e, t, n) => h(e, t, n).answer
	};
}
export { Fe as PROTOCOL_VERSION, Z as ViewRequestError, X as applyTheme, Le as connect, Y as drawView, Pe as prefersReducedMotion, Ne as themeValue };
