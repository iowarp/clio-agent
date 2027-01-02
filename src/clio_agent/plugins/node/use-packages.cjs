// Lets a plugin's Node.js program find the npm packages CLIO installed for the plugin.
//
// Node.js looks for a package in the `node_modules` folders above the file that asks for it. A
// plugin's files are kept as they were accepted, apart from the packages, so this file is loaded
// first (`NODE_OPTIONS`) and has Node.js look beside it where it found nothing else. What the
// program has in a `node_modules` of its own comes first.
'use strict';

const module_ = require('node:module');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const HERE = pathToFileURL(path.join(__dirname, 'program.mjs')).href;
const MISSING = new Set(['ERR_MODULE_NOT_FOUND', 'MODULE_NOT_FOUND']);
// Not a path, not an address such as `node:fs`, and not an import of the package's own (`#x`).
const named = (text) => !/^(?:\.{0,2}[\\/]|\.{1,2}$|[a-z][a-z0-9+.-]*:|#)/i.test(text);

if (typeof module_.registerHooks === 'function') {
  module_.registerHooks({
    resolve(specifier, context, next) {
      try {
        return next(specifier, context);
      } catch (problem) {
        if (!MISSING.has(problem?.code) || !named(specifier) || context.parentURL === HERE) {
          throw problem;
        }
        try {
          return next(specifier, { ...context, parentURL: HERE });
        } catch {
          throw problem;
        }
      }
    },
  });
} else if (typeof module_.register === 'function') {
  // Before Node.js 22.15: `require` finds them by NODE_PATH, `import` by this.
  const hooks = `
    const MISSING = ${JSON.stringify([...MISSING])}, HERE = ${JSON.stringify(HERE)};
    const named = ${named};
    export async function resolve(specifier, context, next) {
      try {
        return await next(specifier, context);
      } catch (problem) {
        if (!MISSING.includes(problem?.code) || !named(specifier)) throw problem;
        try {
          return await next(specifier, { ...context, parentURL: HERE });
        } catch {
          throw problem;
        }
      }
    }`;
  module_.register(`data:text/javascript,${encodeURIComponent(hooks)}`, HERE);
}
