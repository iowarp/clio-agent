# Bitmaps with an alpha channel are opaque without a canvas

The built-in bitmap reader ignores the alpha mask that a V4 or later bitmap header declares. An EMF+ image stored as 32-bit ARGB pixels therefore loses its transparency wherever no canvas is available, as in Node.js.

## Example

`example.emf`, `example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

`example.emf` holds one EMF+ bitmap in ARGB format: a red disc, transparent outside. Converted in Node.js without a canvas, the outside is opaque black. The code is the same in 5.1.3 and 5.3.0.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Office shows what is behind the picture.

## Where

- This issue is for https://github.com/ChristopherVR/emf-converter, not for ooxml.

## Versions

`emf-converter` 5.1.3 and 5.3.0, Node.js 22 without `@napi-rs/canvas`. Found while rendering with `ooxml-core` 3.11.0.

## Suggestion

This is the change to the published, minified file, where `ut` is the built-in bitmap reader. We have not looked for the place in your TypeScript source.

```js
// dist/node-chunks/chunk-GUNI27LI.mjs of 5.1.3, two places (5.3.0 has the same call)
// before
ut(t,14,n,t.byteLength-n)
// after: the last argument says that the header (56 bytes or longer) names an alpha mask
ut(t,14,n,t.byteLength-n,void 0,t.getUint32(14,true)>=56&&t.getUint32(66,true)!==0)
```
