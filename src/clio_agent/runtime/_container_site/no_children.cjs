// Loaded before a program in a Windows container whose Node cannot make a child's pipes there:
// it would wait for them for ever. A child that shares the streams of its parent works.
"use strict";
const children = require("node:child_process");

function shares(options) {
  const stdio = options && options.stdio;
  const each = Array.isArray(stdio) ? stdio : [stdio];
  return stdio !== undefined && each.every((one) => one === "inherit" || typeof one === "number");
}

function refused(name) {
  const error = new Error(
    `CLIO: ${name} gives a child process pipes, which this version of Node cannot make in a ` +
      "Windows container, where CLIO runs a plugin's programs. Use stdio: 'inherit', or a " +
      "newer Node.",
  );
  error.code = "ERR_CLIO_CONTAINER_PIPES";
  return error;
}

for (const name of ["spawn", "spawnSync"]) {
  const made = children[name];
  children[name] = function (file, args, options) {
    if (shares(Array.isArray(args) ? options : args)) {
      return made.apply(this, arguments);
    }
    throw refused(name);
  };
}
for (const name of ["execSync", "execFileSync"]) {
  const made = children[name];
  children[name] = function () {
    if (shares(arguments[arguments.length - 1])) {
      return made.apply(this, arguments);
    }
    throw refused(name);
  };
}
for (const name of ["exec", "execFile", "fork"]) {
  children[name] = function () {
    throw refused(name);
  };
}
require("node:module").syncBuiltinESMExports();
