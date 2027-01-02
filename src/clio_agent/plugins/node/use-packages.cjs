// Lets a plugin's Node.js program find the npm packages CLIO installs for the plugin.
//
// Node.js looks for a package in the `node_modules` folders above the file that asks for it. A
// plugin's files are kept as they were accepted, apart from the packages, so this file is loaded
// first (`NODE_OPTIONS`) and has Node.js look in the plugin's packages where it found nothing else.
// What the program has in a `node_modules` of its own comes first.
//
// The packages may still be on their way. CLIO writes where they are, or why they are not, into the
// file CLIO_NPM_PACKAGES names. Only a program that asks for one waits for that.
'use strict';

const fs = require('node:fs');
const module_ = require('node:module');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const MOST_MS = 15 * 60 * 1000;
const MISSING = new Set(['ERR_MODULE_NOT_FOUND', 'MODULE_NOT_FOUND']);
// Not a path, not an address such as `node:fs`, and not an import of the package's own (`#x`).
const named = (text) => !/^(?:\.{0,2}[\\/]|\.{1,2}$|[a-z][a-z0-9+.-]*:|#)/i.test(text);

let found;
/** A file beside the packages, once they are there. */
function here() {
  const cell = new Int32Array(new SharedArrayBuffer(4));
  for (const until = Date.now() + MOST_MS; found === undefined; Atomics.wait(cell, 0, 0, 100)) {
    let said;
    try {
      said = JSON.parse(fs.readFileSync(process.env.CLIO_NPM_PACKAGES, 'utf8'));
    } catch (problem) {
      if (problem.code !== 'ENOENT') throw problem;
    }
    if (said?.failed) throw new Error(said.failed);
    if (said?.home) found = path.join(said.home, 'program.mjs');
    else if (Date.now() > until) throw new Error("The plugin's npm packages did not arrive.");
  }
  return found;
}

/** `again` from beside the packages, where `problem` is that a name was not found. */
function instead(problem, specifier, parent, again) {
  if (!MISSING.has(problem?.code) || !named(specifier)) throw problem;
  const url = pathToFileURL(here()).href;
  if (parent === url) throw problem;
  try {
    return again(url);
  } catch (other) {
    throw MISSING.has(other?.code) ? problem : other;
  }
}

/** What `require` finds. */
function requireToo() {
  const own = module_._resolveFilename;
  module_._resolveFilename = function (specifier, parent, ...rest) {
    try {
      return own.call(this, specifier, parent, ...rest);
    } catch (problem) {
      return instead(problem, specifier, '', () => {
        const beside = Object.assign(new module_(here()), {
          filename: here(),
          paths: module_._nodeModulePaths(path.dirname(here())),
        });
        return own.call(this, specifier, beside, ...rest);
      });
    }
  };
}

/** What `import` finds, before Node.js 22.15: there it is asked on a thread of its own. */
const ON_ITS_THREAD = `
  import fs from 'node:fs';
  import path from 'node:path';
  import process from 'node:process';
  import { pathToFileURL } from 'node:url';
  const MOST_MS = ${MOST_MS}, MISSING = new Set(${JSON.stringify([...MISSING])}), named = ${named};
  let found;
  ${here}
  ${instead}
  export async function resolve(specifier, context, next) {
    try {
      return await next(specifier, context);
    } catch (problem) {
      return await instead(problem, specifier, context.parentURL, (parentURL) =>
        next(specifier, { ...context, parentURL }),
      );
    }
  }`;

if (process.env.CLIO_NPM_PACKAGES) {
  requireToo();
  if (typeof module_.registerHooks === 'function') {
    module_.registerHooks({
      resolve(specifier, context, next) {
        try {
          return next(specifier, context);
        } catch (problem) {
          return instead(problem, specifier, context.parentURL, (parentURL) =>
            next(specifier, { ...context, parentURL }),
          );
        }
      },
    });
  } else {
    const hooks = `data:text/javascript,${encodeURIComponent(ON_ITS_THREAD)}`;
    module_.register(hooks, pathToFileURL(__filename));
  }
}
