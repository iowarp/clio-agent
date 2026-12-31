// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/util.js
function e(e, t) {
	if (e.match(/^[a-z]+:\/\//i)) return e;
	if (e.match(/^\/\//)) return window.location.protocol + e;
	if (e.match(/^[a-z]+:/i)) return e;
	let n = document.implementation.createHTMLDocument(), r = n.createElement("base"), i = n.createElement("a");
	return n.head.appendChild(r), n.body.appendChild(i), t && (r.href = t), i.href = e, i.href;
}
var t = (() => {
	let e = 0, t = () => `0000${(Math.random() * 36 ** 4 | 0).toString(36)}`.slice(-4);
	return () => (e += 1, `u${t()}${e}`);
})();
function n(e) {
	let t = [];
	for (let n = 0, r = e.length; n < r; n++) t.push(e[n]);
	return t;
}
var r = null;
function i(e = {}) {
	return r || (e.includeStyleProperties ? (r = e.includeStyleProperties, r) : (r = n(window.getComputedStyle(document.documentElement)), r));
}
function a(e, t) {
	let n = (e.ownerDocument.defaultView || window).getComputedStyle(e).getPropertyValue(t);
	return n ? parseFloat(n.replace("px", "")) : 0;
}
function o(e) {
	let t = a(e, "border-left-width"), n = a(e, "border-right-width");
	return e.clientWidth + t + n;
}
function s(e) {
	let t = a(e, "border-top-width"), n = a(e, "border-bottom-width");
	return e.clientHeight + t + n;
}
function c(e, t = {}) {
	return {
		width: t.width || o(e),
		height: t.height || s(e)
	};
}
function l() {
	let e, t;
	try {
		t = process;
	} catch {}
	let n = t && t.env ? t.env.devicePixelRatio : null;
	return n && (e = parseInt(n, 10), Number.isNaN(e) && (e = 1)), e || window.devicePixelRatio || 1;
}
var u = 16384;
function d(e) {
	(e.width > u || e.height > u) && (e.width > u && e.height > u ? e.width > e.height ? (e.height *= u / e.width, e.width = u) : (e.width *= u / e.height, e.height = u) : e.width > u ? (e.height *= u / e.width, e.width = u) : (e.width *= u / e.height, e.height = u));
}
function f(e) {
	return new Promise((t, n) => {
		let r = new Image();
		r.onload = () => {
			r.decode().then(() => {
				requestAnimationFrame(() => t(r));
			});
		}, r.onerror = n, r.crossOrigin = "anonymous", r.decoding = "async", r.src = e;
	});
}
async function p(e) {
	return Promise.resolve().then(() => new XMLSerializer().serializeToString(e)).then(encodeURIComponent).then((e) => `data:image/svg+xml;charset=utf-8,${e}`);
}
async function m(e, t, n) {
	let r = "http://www.w3.org/2000/svg", i = document.createElementNS(r, "svg"), a = document.createElementNS(r, "foreignObject");
	return i.setAttribute("width", `${t}`), i.setAttribute("height", `${n}`), i.setAttribute("viewBox", `0 0 ${t} ${n}`), a.setAttribute("width", "100%"), a.setAttribute("height", "100%"), a.setAttribute("x", "0"), a.setAttribute("y", "0"), a.setAttribute("externalResourcesRequired", "true"), i.appendChild(a), a.appendChild(e), p(i);
}
var h = (e, t) => {
	if (e instanceof t) return !0;
	let n = Object.getPrototypeOf(e);
	return n === null ? !1 : n.constructor.name === t.name || h(n, t);
};
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-pseudos.js
function g(e) {
	let t = e.getPropertyValue("content");
	return `${e.cssText} content: '${t.replace(/'|"/g, "")}';`;
}
function _(e, t) {
	return i(t).map((t) => `${t}: ${e.getPropertyValue(t)}${e.getPropertyPriority(t) ? " !important" : ""};`).join(" ");
}
function v(e, t, n, r) {
	let i = `.${e}:${t}`, a = n.cssText ? g(n) : _(n, r);
	return document.createTextNode(`${i}{${a}}`);
}
function y(e, n, r, i) {
	let a = window.getComputedStyle(e, r), o = a.getPropertyValue("content");
	if (o === "" || o === "none") return;
	let s = t();
	try {
		n.className = `${n.className} ${s}`;
	} catch {
		return;
	}
	let c = document.createElement("style");
	c.appendChild(v(s, r, a, i)), n.appendChild(c);
}
function b(e, t, n) {
	y(e, t, ":before", n), y(e, t, ":after", n);
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/mimes.js
var x = "application/font-woff", S = "image/jpeg", C = {
	woff: x,
	woff2: x,
	ttf: "application/font-truetype",
	eot: "application/vnd.ms-fontobject",
	png: "image/png",
	jpg: S,
	jpeg: S,
	gif: "image/gif",
	tiff: "image/tiff",
	svg: "image/svg+xml",
	webp: "image/webp"
};
function ee(e) {
	let t = /\.([^./]*?)$/g.exec(e);
	return t ? t[1] : "";
}
function w(e) {
	return C[ee(e).toLowerCase()] || "";
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/dataurl.js
function te(e) {
	return e.split(/,/)[1];
}
function T(e) {
	return e.search(/^(data:)/) !== -1;
}
function E(e, t) {
	return `data:${t};base64,${e}`;
}
async function D(e, t, n) {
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
var O = {};
function ne(e, t, n) {
	let r = e.replace(/\?.*/, "");
	return n && (r = e), /ttf|otf|eot|woff2?/i.test(r) && (r = r.replace(/.*\//, "")), t ? `[${t}]${r}` : r;
}
async function k(e, t, n) {
	let r = ne(e, t, n.includeQueryParams);
	if (O[r] != null) return O[r];
	n.cacheBust && (e += (/\?/.test(e) ? "&" : "?") + (/* @__PURE__ */ new Date()).getTime());
	let i;
	try {
		i = E(await D(e, n.fetchRequestInit, ({ res: e, result: n }) => (t ||= e.headers.get("Content-Type") || "", te(n))), t);
	} catch (t) {
		i = n.imagePlaceholder || "";
		let r = `Failed to fetch resource: ${e}`;
		t && (r = typeof t == "string" ? t : t.message), r && console.warn(r);
	}
	return O[r] = i, i;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/clone-node.js
async function A(e) {
	let t = e.toDataURL();
	return t === "data:," ? e.cloneNode(!1) : f(t);
}
async function re(e, t) {
	if (e.currentSrc) {
		let t = document.createElement("canvas"), n = t.getContext("2d");
		return t.width = e.clientWidth, t.height = e.clientHeight, n?.drawImage(e, 0, 0, t.width, t.height), f(t.toDataURL());
	}
	let n = e.poster;
	return f(await k(n, w(n), t));
}
async function ie(e, t) {
	try {
		if (e?.contentDocument?.body) return await M(e.contentDocument.body, t, !0);
	} catch {}
	return e.cloneNode(!1);
}
async function ae(e, t) {
	return h(e, HTMLCanvasElement) ? A(e) : h(e, HTMLVideoElement) ? re(e, t) : h(e, HTMLIFrameElement) ? ie(e, t) : e.cloneNode(j(e));
}
var oe = (e) => e.tagName != null && e.tagName.toUpperCase() === "SLOT", j = (e) => e.tagName != null && e.tagName.toUpperCase() === "SVG";
async function se(e, t, r) {
	if (j(t)) return t;
	let i = [];
	return i = oe(e) && e.assignedNodes ? n(e.assignedNodes()) : h(e, HTMLIFrameElement) && e.contentDocument?.body ? n(e.contentDocument.body.childNodes) : n((e.shadowRoot ?? e).childNodes), i.length === 0 || h(e, HTMLVideoElement) || await i.reduce((e, n) => e.then(() => M(n, r)).then((e) => {
		e && t.appendChild(e);
	}), Promise.resolve()), t;
}
function ce(e, t, n) {
	let r = t.style;
	if (!r) return;
	let a = window.getComputedStyle(e);
	a.cssText ? (r.cssText = a.cssText, r.transformOrigin = a.transformOrigin) : i(n).forEach((n) => {
		let i = a.getPropertyValue(n);
		n === "font-size" && i.endsWith("px") && (i = `${Math.floor(parseFloat(i.substring(0, i.length - 2))) - .1}px`), h(e, HTMLIFrameElement) && n === "display" && i === "inline" && (i = "block"), n === "d" && t.getAttribute("d") && (i = `path(${t.getAttribute("d")})`), r.setProperty(n, i, a.getPropertyPriority(n));
	});
}
function le(e, t) {
	h(e, HTMLTextAreaElement) && (t.innerHTML = e.value), h(e, HTMLInputElement) && t.setAttribute("value", e.value);
}
function ue(e, t) {
	if (h(e, HTMLSelectElement)) {
		let n = t, r = Array.from(n.children).find((t) => e.value === t.getAttribute("value"));
		r && r.setAttribute("selected", "");
	}
}
function de(e, t, n) {
	return h(t, Element) && (ce(e, t, n), b(e, t, n), le(e, t), ue(e, t)), t;
}
async function fe(e, t) {
	let n = e.querySelectorAll ? e.querySelectorAll("use") : [];
	if (n.length === 0) return e;
	let r = {};
	for (let i = 0; i < n.length; i++) {
		let a = n[i].getAttribute("xlink:href");
		if (a) {
			let n = e.querySelector(a), i = document.querySelector(a);
			!n && i && !r[a] && (r[a] = await M(i, t, !0));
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
async function M(e, t, n) {
	return !n && t.filter && !t.filter(e) ? null : Promise.resolve(e).then((e) => ae(e, t)).then((n) => se(e, n, t)).then((n) => de(e, n, t)).then((e) => fe(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-resources.js
var N = /url\((['"]?)([^'"]+?)\1\)/g, pe = /url\([^)]+\)\s*format\((["']?)([^"']+)\1\)/g, me = /src:\s*(?:url\([^)]+\)\s*format\([^)]+\)[,;]\s*)+/g;
function P(e) {
	let t = e.replace(/([.*+?^${}()|\[\]\/\\])/g, "\\$1");
	return RegExp(`(url\\(['"]?)(${t})(['"]?\\))`, "g");
}
function F(e) {
	let t = [];
	return e.replace(N, (e, n, r) => (t.push(r), e)), t.filter((e) => !T(e));
}
async function I(t, n, r, i, a) {
	try {
		let o = r ? e(n, r) : n, s = w(n), c;
		return c = a ? E(await a(o), s) : await k(o, s, i), t.replace(P(n), `$1${c}$3`);
	} catch {}
	return t;
}
function L(e, { preferredFontFormat: t }) {
	return t ? e.replace(me, (e) => {
		for (;;) {
			let [n, , r] = pe.exec(e) || [];
			if (!r) return "";
			if (r === t) return `src: ${n};`;
		}
	}) : e;
}
function R(e) {
	return e.search(N) !== -1;
}
async function z(e, t, n) {
	if (!R(e)) return e;
	let r = L(e, n);
	return F(r).reduce((e, r) => e.then((e) => I(e, r, t, n)), Promise.resolve(r));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-images.js
async function B(e, t, n) {
	let r = t.style?.getPropertyValue(e);
	if (r) {
		let i = await z(r, null, n);
		return t.style.setProperty(e, i, t.style.getPropertyPriority(e)), !0;
	}
	return !1;
}
async function he(e, t) {
	await B("background", e, t) || await B("background-image", e, t), await B("mask", e, t) || await B("-webkit-mask", e, t) || await B("mask-image", e, t) || await B("-webkit-mask-image", e, t);
}
async function ge(e, t) {
	let n = h(e, HTMLImageElement);
	if ((!n || T(e.src)) && (!h(e, SVGImageElement) || T(e.href.baseVal))) return;
	let r = n ? e.src : e.href.baseVal, i = await k(r, w(r), t);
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
async function _e(e, t) {
	let r = n(e.childNodes).map((e) => V(e, t));
	await Promise.all(r).then(() => e);
}
async function V(e, t) {
	h(e, Element) && (await he(e, t), await ge(e, t), await _e(e, t));
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/apply-style.js
function ve(e, t) {
	let { style: n } = e;
	t.backgroundColor && (n.backgroundColor = t.backgroundColor), t.width && (n.width = `${t.width}px`), t.height && (n.height = `${t.height}px`);
	let r = t.style;
	return r != null && Object.keys(r).forEach((e) => {
		n[e] = r[e];
	}), e;
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/embed-webfonts.js
var H = {};
async function U(e) {
	let t = H[e];
	return t ?? (t = {
		url: e,
		cssText: await (await fetch(e)).text()
	}, H[e] = t), t;
}
async function W(e, t) {
	let n = e.cssText, r = /url\(["']?([^"')]+)["']?\)/g, i = (n.match(/url\([^)]+\)/g) || []).map(async (i) => {
		let a = i.replace(r, "$1");
		return a.startsWith("https://") || (a = new URL(a, e.url).href), D(a, t.fetchRequestInit, ({ result: e }) => (n = n.replace(i, `url(${e})`), [i, e]));
	});
	return Promise.all(i).then(() => n);
}
function G(e) {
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
async function ye(e, t) {
	let r = [], i = [];
	return e.forEach((r) => {
		if ("cssRules" in r) try {
			n(r.cssRules || []).forEach((e, n) => {
				if (e.type === CSSRule.IMPORT_RULE) {
					let a = n + 1, o = e.href, s = U(o).then((e) => W(e, t)).then((e) => G(e).forEach((e) => {
						try {
							r.insertRule(e, e.startsWith("@import") ? a += 1 : r.cssRules.length);
						} catch (t) {
							console.error("Error inserting rule from remote css", {
								rule: e,
								error: t
							});
						}
					})).catch((e) => {
						console.error("Error loading remote css", e.toString());
					});
					i.push(s);
				}
			});
		} catch (n) {
			let a = e.find((e) => e.href == null) || document.styleSheets[0];
			r.href != null && i.push(U(r.href).then((e) => W(e, t)).then((e) => G(e).forEach((e) => {
				a.insertRule(e, a.cssRules.length);
			})).catch((e) => {
				console.error("Error loading remote stylesheet", e);
			})), console.error("Error inlining remote css file", n);
		}
	}), Promise.all(i).then(() => (e.forEach((e) => {
		if ("cssRules" in e) try {
			n(e.cssRules || []).forEach((e) => {
				r.push(e);
			});
		} catch (t) {
			console.error(`Error while reading CSS rules from ${e.href}`, t);
		}
	}), r));
}
function be(e) {
	return e.filter((e) => e.type === CSSRule.FONT_FACE_RULE).filter((e) => R(e.style.getPropertyValue("src")));
}
async function xe(e, t) {
	if (e.ownerDocument == null) throw Error("Provided element is not within a Document");
	return be(await ye(n(e.ownerDocument.styleSheets), t));
}
function K(e) {
	return e.trim().replace(/["']/g, "");
}
function Se(e) {
	let t = /* @__PURE__ */ new Set();
	function n(e) {
		(e.style.fontFamily || getComputedStyle(e).fontFamily).split(",").forEach((e) => {
			t.add(K(e));
		}), Array.from(e.children).forEach((e) => {
			e instanceof HTMLElement && n(e);
		});
	}
	return n(e), t;
}
async function Ce(e, t) {
	let n = await xe(e, t), r = Se(e);
	return (await Promise.all(n.filter((e) => r.has(K(e.style.fontFamily))).map((e) => {
		let n = e.parentStyleSheet ? e.parentStyleSheet.href : null;
		return z(e.cssText, n, t);
	}))).join("\n");
}
async function we(e, t) {
	let n = t.fontEmbedCSS == null ? t.skipFonts ? null : await Ce(e, t) : t.fontEmbedCSS;
	if (n) {
		let t = document.createElement("style"), r = document.createTextNode(n);
		t.appendChild(r), e.firstChild ? e.insertBefore(t, e.firstChild) : e.appendChild(t);
	}
}
// ../../node_modules/.pnpm/html-to-image@1.11.13/node_modules/html-to-image/es/index.js
async function Te(e, t = {}) {
	let { width: n, height: r } = c(e, t), i = await M(e, t, !0);
	return await we(i, t), await V(i, t), ve(i, t), await m(i, n, r);
}
async function Ee(e, t = {}) {
	let { width: n, height: r } = c(e, t), i = await f(await Te(e, t)), a = document.createElement("canvas"), o = a.getContext("2d"), s = t.pixelRatio || l(), u = t.canvasWidth || n, p = t.canvasHeight || r;
	return a.width = u * s, a.height = p * s, t.skipAutoScale || d(a), a.style.width = `${u}`, a.style.height = `${p}`, t.backgroundColor && (o.fillStyle = t.backgroundColor, o.fillRect(0, 0, a.width, a.height)), o.drawImage(i, 0, 0, a.width, a.height), a;
}
// src/picture.ts
function q(e) {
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
	c.fillStyle = q(e), c.fillRect(0, 0, s.width, s.height), c.scale(o, o);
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
		let t = await Ee(e, {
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
var De = 0;
function Y({ theme: e, locale: t }) {
	let n = document.documentElement;
	for (let [t, r] of Object.entries(e.variables)) n.style.setProperty(t, r);
	n.dataset.theme = e.mode, n.dataset.look = String(De += 1), n.style.colorScheme = e.mode, n.lang = t;
}
function Oe(e) {
	return getComputedStyle(document.documentElement).getPropertyValue(e).trim();
}
function ke() {
	return matchMedia("(prefers-reduced-motion: reduce)").matches;
}
// src/client.ts
var Ae = "1", X = {
	conflict: "conflict",
	saved: "saved",
	discarded: "discarded",
	failed: "failed"
}, Z = class extends Error {
	reason;
	constructor(e, t) {
		super(t), this.reason = e, this.name = "ViewRequestError";
	}
}, Q = 8388608, $ = (e) => e instanceof ArrayBuffer ? [e] : Array.isArray(e) ? e.flatMap($) : e && typeof e == "object" ? Object.values(e).flatMap($) : [], je = (e) => e === "unknown_method" ? -32601 : e === "invalid_request" ? -32602 : -32e3;
async function Me(e = {}) {
	let t = window.parent;
	if (t === window) throw new Z("unavailable", "Open this page as a view of its plugin in CLIO.");
	let n = /* @__PURE__ */ new Map(), r = /* @__PURE__ */ new Map(), i = /* @__PURE__ */ new Map(), a = /* @__PURE__ */ new Map(), o = 1, s, c, l = [], u = /* @__PURE__ */ new Set(), d = [], f = (e) => t.postMessage({
		jsonrpc: "2.0",
		...e
	}, "*", $(e)), p = (e, t = {}) => f({
		method: e,
		params: t
	}), m = (e, t, { signal: r } = {}) => {
		let i = o++;
		return {
			id: i,
			answer: new Promise((a, o) => {
				let s = () => {
					n.delete(i) && (p("notifications/cancelled", { requestId: i }), o(new Z("cancelled", `${e} was cancelled.`)));
				};
				if (r?.aborted) {
					o(new Z("cancelled", `${e} was cancelled.`));
					return;
				}
				let c = () => r?.removeEventListener("abort", s);
				r?.addEventListener("abort", s, { once: !0 }), n.set(i, {
					resolve: (e) => (c(), a(e)),
					reject: (e) => (c(), o(e))
				}), f({
					id: i,
					method: e,
					params: t
				});
			})
		};
	}, h = (e, t) => m(e, t).answer.then(() => void 0), g = {
		"clio/focus": async ({ locator: t }) => ({ found: await e.focus?.(t) ?? !1 }),
		"clio/look": async (t) => {
			let { image: n, width: r, height: i, scale: a, skipped: o = [] } = await (e.look ? e.look(t) : J(document.body, t));
			return {
				image: n,
				width: r,
				height: i,
				scale: a,
				skipped: o,
				lines: d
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
	}, _ = {
		"clio/control": (t) => void e.control?.(t),
		"clio/data/changed": ({ request: e, ...t }) => {
			let n = r.get(e);
			n && ("error" in t ? (r.delete(e), n.failed?.(new Z(t.error.reason, t.error.message))) : n.changed(t));
		},
		"clio/file/changed": (t) => {
			({file: c, companions: l} = t), e.fileChanged?.(t.file, t.companions);
		},
		"clio/file/proposal": (t) => {
			e.proposal?.(t), t.state !== X.conflict && (i.get(t.proposal)?.(t), i.delete(t.proposal));
		},
		"notifications/progress": (e) => a.get(e.progressToken)?.(e),
		"ui/notifications/host-context-changed": (t) => {
			s = {
				...s,
				...t
			}, Y(s), e.context?.(s);
		}
	}, v = async (e, t, n) => {
		try {
			let r = g[t];
			if (!r) throw new Z("unknown_method", `This kit has no ${t}.`);
			f({
				id: e,
				result: await r(n)
			});
		} catch (t) {
			let n = t instanceof Z ? t.reason : "plugin_failed", r = t instanceof Error ? t.message : String(t);
			f({
				id: e,
				error: {
					code: je(n),
					message: r,
					data: { reason: n }
				}
			});
		}
	};
	window.addEventListener("message", ({ source: e, data: r }) => {
		if (e !== t || r?.jsonrpc !== "2.0") return;
		let { id: i, method: a, params: o, result: s, error: c } = r;
		if (a !== void 0) {
			i === void 0 ? _[a]?.(o ?? {}) : v(i, a, o ?? {});
			return;
		}
		let l = i === void 0 ? void 0 : n.get(i);
		l && (n.delete(i), c ? l.reject(new Z(c.data?.reason ?? "plugin_failed", c.message)) : l.resolve(s));
	}), window.addEventListener("keydown", (e) => {
		e.key === "Escape" && !e.defaultPrevented && !e.isComposing && p("clio/leave");
	});
	let y = await m("ui/initialize", { protocolVersion: "1" }).answer;
	s = y.hostContext, c = s.file, l = s.companions ?? [], u = new Set(y.off.map((e) => e.request)), Y(s);
	let b = (e, t, { signal: n, ...r } = {}) => {
		let { target: i = { kind: "open" }, version: a } = r, o = {
			target: i,
			start: e,
			length: t,
			...a === void 0 ? {} : { version: a }
		};
		return m("clio/file/read", o, { signal: n }).answer;
	};
	return {
		get context() {
			return s;
		},
		get file() {
			return c;
		},
		get companions() {
			return l;
		},
		offers: (e) => !u.has(e),
		ready: () => p("ui/notifications/initialized"),
		data: (e, t = {}, n) => m("clio/data", {
			name: e,
			args: t,
			follow: !1
		}, n).answer,
		follow: (e, t, n, i) => {
			let { id: a, answer: o } = m("clio/data", {
				name: e,
				args: t,
				follow: !0
			});
			return r.set(a, {
				changed: n,
				failed: i
			}), o.then((e) => {
				r.has(a) && n(e);
			}, (e) => {
				r.delete(a) && i?.(e);
			}), () => {
				r.delete(a) && p("notifications/cancelled", { requestId: a });
			};
		},
		read: b,
		readAll: async (e = {}) => {
			let t = await b(0, Q, e), { size: n, version: r } = t;
			if (t.bytes.byteLength >= n) return t.bytes;
			let i = new Uint8Array(n);
			i.set(new Uint8Array(t.bytes));
			for (let a = t.bytes.byteLength; a < n;) {
				let { bytes: t } = await b(a, Q, {
					...e,
					version: r
				});
				if (!t.byteLength) break;
				i.set(new Uint8Array(t), a), a += t.byteLength;
			}
			return i.buffer;
		},
		propose: async (e, t, n = {}) => {
			let { signal: r } = n, { id: a, answer: o } = m("clio/file/propose", {
				files: e.map((e) => ({
					target: { kind: "open" },
					...e
				})),
				summary: t
			}, n), { proposal: s } = await o;
			return new Promise((e, t) => {
				let n = () => {
					i.delete(s) && (p("notifications/cancelled", { requestId: a }), t(new Z("cancelled", "The proposal was withdrawn.")));
				};
				r?.addEventListener("abort", n, { once: !0 }), i.set(s, (t) => {
					r?.removeEventListener("abort", n), e(t);
				});
			});
		},
		callTool: (e, t = {}, { progress: n, ...r } = {}) => {
			let i = n ? o++ : void 0;
			return n && a.set(i, n), m("tools/call", {
				name: e,
				arguments: t,
				...n ? { _meta: { progressToken: i } } : {}
			}, r).answer.finally(() => a.delete(i));
		},
		controls: (e) => h("clio/controls", e),
		state: (e) => (d = e, u.has("clio/state") ? Promise.resolve() : h("clio/state", { lines: e })),
		selection: (e) => u.has("clio/selection") ? Promise.resolve() : h("clio/selection", { selection: e }),
		remember: (e, { everywhere: t = !1 } = {}) => h("clio/memory", {
			value: e,
			everywhere: t
		}),
		open: (e) => h("clio/open", { target: e }),
		draft: (e) => h("clio/draft", { text: e }),
		link: async (e) => (await m("clio/link", { url: e }).answer).opened,
		unsupported: (e) => h("clio/unsupported", { message: e }),
		request: (e, t, n) => m(e, t, n).answer
	};
}
export { Ae as PROTOCOL_VERSION, X as ProposalState, Z as ViewRequestError, Y as applyTheme, Me as connect, J as drawView, ke as prefersReducedMotion, Oe as themeValue };
