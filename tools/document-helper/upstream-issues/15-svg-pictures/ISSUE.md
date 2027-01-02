# feat(pptx): draw an SVG picture that has no PNG beside it

A picture stored only as `asvg:svgBlip`, without a fallback in `r:embed`, becomes a grey box with the word "image". The report says only a placeholder was available.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

A grey box instead of a green disc.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint draws the SVG, and some versions save icons this way. The suggestion draws it as vectors and reads the classes of its `<style>`.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (110 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/pptx/pdf-export/metafile-pictures.ts b/src/core/pptx/pdf-export/metafile-pictures.ts
index 93127f4..78f39bc 100644
--- a/src/core/pptx/pdf-export/metafile-pictures.ts
+++ b/src/core/pptx/pdf-export/metafile-pictures.ts
@@ -66,7 +66,16 @@ async function vectorMetafile(
 	embedded?: MetafileSvgImages,
 ): Promise<Element | undefined> {
 	const svg = await parseSvgMarkup(markup);
-	if (!svg) return undefined;
+	return svg && drawablePicture(svg, pathClips, context, embedded);
+}
+
+/** The picture with its fonts and images made ready, or undefined when the PDF cannot hold it. */
+export async function drawablePicture(
+	svg: Element,
+	pathClips: boolean,
+	context: PptxPdfMetafileContext,
+	embedded?: MetafileSvgImages,
+): Promise<Element | undefined> {
 	for (const node of [svg, ...descendantElements(svg)])
 		if (node.hasAttribute('font-family'))
 			node.setAttribute('font-family', firstFamily(node.getAttribute('font-family')!));
diff --git a/src/core/pptx/pdf-export/pictures.ts b/src/core/pptx/pdf-export/pictures.ts
index 67c6aac..91bc86d 100644
--- a/src/core/pptx/pdf-export/pictures.ts
+++ b/src/core/pptx/pdf-export/pictures.ts
@@ -73,13 +73,7 @@ export function presentationPictures(
 	async function metafile(bytes: Uint8Array, size: { width: number; height: number }) {
 		if (!metafiles) return undefined;
 		const { prepareMetafilePicture } = await import('./metafile-pictures');
-		const prepared = await prepareMetafilePicture(bytes, size, {
-			images,
-			...(metafiles.fonts && { fonts: metafiles.fonts }),
-			...(metafiles.fontFiles && { fontFiles: metafiles.fontFiles }),
-			decode: decodePptxPictureBytes,
-			nextId: () => ++resourceId,
-		});
+		const prepared = await prepareMetafilePicture(bytes, size, vectorContext(metafiles));
 		if (!prepared) return undefined;
 		if ('image' in prepared) return register(prepared.image, readPictureDensity(bytes));
 		// The slide SVG names the drawing; `inlineMetafiles` puts it in place of the picture.
@@ -87,6 +81,37 @@ export function presentationPictures(
 		metafiles.drawings.set(href, prepared.svg);
 		return href;
 	}
+	const vectorContext = (files: PptxPdfMetafiles): PptxPdfMetafileContext => ({
+		images,
+		...(files.fonts && { fonts: files.fonts }),
+		...(files.fontFiles && { fontFiles: files.fontFiles }),
+		decode: decodePptxPictureBytes,
+		nextId: () => ++resourceId,
+	});
+	const svgPictures = new Map<string, string | undefined>();
+	/** An SVG picture that has no PNG copy beside it. */
+	async function svgSource(path: string | undefined, data: string | undefined) {
+		const key = path ?? data;
+		if (!metafiles || !key) return undefined;
+		if (!svgPictures.has(key)) {
+			svgPictures.set(key, undefined);
+			try {
+				const encoded = data && decodeBase64(data.slice(data.indexOf(',') + 1));
+				const loaded = !encoded && path ? await load?.(path) : undefined;
+				const bytes = encoded || (loaded && new Uint8Array(loaded));
+				const { prepareSvgPicture } = await import('./svg-pictures');
+				const svg = bytes && (await prepareSvgPicture(bytes, vectorContext(metafiles)));
+				if (svg) {
+					const href = `data:image/x-ooxml-pdf-metafile,${++resourceId}`;
+					metafiles.drawings.set(href, svg);
+					svgPictures.set(key, href);
+				}
+			} catch {
+				// A picture that cannot be read is reported as left out.
+			}
+		}
+		return svgPictures.get(key);
+	}
 	async function source(
 		path: string | undefined,
 		current: string | undefined,
@@ -150,7 +175,9 @@ export function presentationPictures(
 		return converted;
 	}
 	async function preparePicture(element: Extract<PptxElement, { type: 'image' | 'picture' }>) {
-		const imageData = await source(element.imagePath, element.imageData, element);
+		const imageData =
+			(await source(element.imagePath, element.imageData, element)) ??
+			(await svgSource(element.svgPath, element.svgData));
 		const effects = element.imageEffects;
 		const converted = effects && (await bakeColor(imageData, effects));
 		return converted
diff --git a/src/core/pptx/pdf-export/svg-pictures.ts b/src/core/pptx/pdf-export/svg-pictures.ts
new file mode 100644
index 0000000..60e936e
--- /dev/null
+++ b/src/core/pptx/pdf-export/svg-pictures.ts
@@ -0,0 +1,56 @@
+// An SVG picture that has no PNG copy beside it, drawn into the slide as vectors.
+import { descendantElements, parseSvgMarkup } from '../../pdf/write';
+import { drawablePicture, type PptxPdfMetafileContext } from './metafile-pictures';
+
+const SVG = 'http://www.w3.org/2000/svg';
+/** Parts that draw nothing, and the ones a picture must not run. */
+const LEFT_OUT = new Set(['style', 'script', 'metadata', 'title', 'desc', 'foreignObject']);
+
+/** Gives each element what the picture's own `.class { … }` rules say, which win over attributes. */
+function inlineClasses(nodes: readonly Element[]): void {
+	const rules = new Map<string, [name: string, value: string][]>();
+	for (const node of nodes) {
+		if (node.localName !== 'style') continue;
+		for (const [, selectors, body] of (node.textContent ?? '').matchAll(/([^{}]+)\{([^{}]*)\}/gu))
+			for (const selector of selectors!.split(',')) {
+				const name = /^\s*\.([\w-]+)\s*$/u.exec(selector)?.[1];
+				if (!name) continue;
+				const declared = body!
+					.split(';')
+					.map((entry) => entry.split(':').map((part) => part.trim()))
+					.filter((entry): entry is [string, string] => entry.length === 2 && !!entry[0]);
+				rules.set(name, [...(rules.get(name) ?? []), ...declared]);
+			}
+	}
+	for (const node of nodes)
+		for (const name of node.getAttribute('class')?.split(/\s+/u) ?? [])
+			for (const [property, value] of rules.get(name) ?? []) node.setAttribute(property, value);
+}
+
+/** Makes the ids of one picture its own, as several pictures end up in one slide. */
+function prefixIds(nodes: readonly Element[], prefix: string): void {
+	for (const node of nodes)
+		for (const { name, value } of Array.from(node.attributes)) {
+			if (name === 'id') node.setAttribute(name, prefix + value);
+			else if (name === 'href' || name === 'xlink:href') {
+				if (value.startsWith('#')) node.setAttribute(name, `#${prefix}${value.slice(1)}`);
+			} else if (value.includes('url(#'))
+				node.setAttribute(name, value.replaceAll('url(#', `url(#${prefix}`));
+		}
+}
+
+/** The picture's drawing, or undefined when it is not one the PDF can hold. */
+export async function prepareSvgPicture(
+	bytes: Uint8Array,
+	context: PptxPdfMetafileContext,
+): Promise<Element | undefined> {
+	const markup = new TextDecoder().decode(bytes).replace(/^[\s\S]*?(?=<svg[\s>])/u, '');
+	const svg = await parseSvgMarkup(markup);
+	if (!svg) return undefined;
+	inlineClasses([svg, ...descendantElements(svg)]);
+	for (const node of descendantElements(svg))
+		if (node.namespaceURI !== SVG || LEFT_OUT.has(node.localName)) node.parentNode?.removeChild(node);
+	const nodes = [svg, ...descendantElements(svg)];
+	prefixIds(nodes, `pptx-svg-${context.nextId()}-`);
+	return drawablePicture(svg, true, context);
+}
```
