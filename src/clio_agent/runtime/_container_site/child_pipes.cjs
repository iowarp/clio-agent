// Loaded before a program in a Windows container whose Node makes a child's pipes by names that no
// container may use: it would wait for them for ever. This makes them by names that one may.
"use strict";
const children = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { Duplex, PassThrough } = require("node:stream");
const refused = require("./refused.cjs");

const { ChildProcess, spawnSync } = children;
const start = ChildProcess.prototype.spawn;
let made = 0;

const unique = () => `clio-node-${process.pid}-${(made += 1)}`;
const isPipe = (one, at) =>
  one === "pipe" || one === "overlapped" || ((one === undefined || one === null) && at < 3);

// What a child is given for each stream, written out: `stdio` may be one word for the three.
const streams = (stdio) => {
  const each = Array.isArray(stdio) ? [...stdio] : [stdio, stdio, stdio];
  while (each.length < 3) each.push(undefined);
  return each;
};

// A file with no name of its own. Node opens the null device for "ignore", which no container may.
function scratch(content) {
  const name = path.join(os.tmpdir(), unique());
  const fd = fs.openSync(name, "wx+");
  if (content !== undefined && content !== null && content.length) {
    fs.writeSync(fd, typeof content === "string" ? Buffer.from(content) : content, 0, undefined, 0);
  }
  return { fd, name };
}

function discard(files) {
  for (const { fd, name } of files) {
    fs.closeSync(fd);
    try {
      fs.unlinkSync(name);
    } catch {
      // A child still has it open. It goes with the program's temporary folder.
    }
  }
}

// The child's end of a new pipe, and a stream for the parent that is there at once.
function pipe(at) {
  const name = `\\\\.\\pipe\\LOCAL\\${unique()}`;
  const extra = at > 2 && { writable: new PassThrough(), readable: new PassThrough() };
  const stream = extra ? Duplex.from(extra) : new PassThrough();
  const server = net.createServer({ allowHalfOpen: Boolean(extra) }, (socket) => {
    server.close();
    socket.on("error", (error) => (error.code === "EPIPE" ? stream.destroy() : stream.destroy(error)));
    if (extra) {
      // Both ways: the child's end is over when the child closes it.
      socket.on("end", () => socket.end());
      socket.on("close", () => stream.end());
      stream.on("close", () => socket.destroy());
      extra.writable.pipe(socket);
      socket.pipe(extra.readable);
    } else if (at === 0) {
      // The child reads to the end only when this end is closed.
      socket.on("finish", () => socket.destroy());
      socket.on("close", () => stream.destroy());
      stream.on("close", () => stream.readableEnded || socket.destroy());
      stream.pipe(socket);
    } else {
      stream.on("close", () => socket.destroy());
      socket.pipe(stream);
    }
  });
  server.on("error", (error) => stream.destroy(error));
  server.listen(name); // it makes the pipe before it returns
  stream.ref = stream.unref = () => stream;
  return { fd: fs.openSync(name, "r+"), stream };
}

// Every way to start a child that does not wait for it comes here, `exec` and `execFile` too.
ChildProcess.prototype.spawn = function (options) {
  const each = streams(options.stdio);
  if (each.includes("ipc")) refused("fork");
  const pipes = [];
  const files = [];
  const given = each.map((one, at) => {
    if (isPipe(one, at)) return (pipes[at] = pipe(at)).fd;
    if (one !== "ignore") return one;
    files.push(scratch());
    return files.at(-1).fd;
  });
  let result;
  try {
    result = start.call(this, { ...options, stdio: given });
  } finally {
    for (const one of pipes) if (one) fs.closeSync(one.fd);
    discard(files);
  }
  // As Node does it: "close" comes after the child ended and all it wrote was read.
  this.stdio ??= [];
  pipes.forEach((one, at) => {
    this.stdio[at] = one.stream;
    if (at === 0) return;
    this._closesNeeded += 1;
    one.stream.on("close", () => {
      this._closesGot += 1;
      if (this._closesGot === this._closesNeeded) this.emit("close", this.exitCode, this.signalCode);
    });
  });
  [this.stdin, this.stdout, this.stderr] = [0, 1, 2].map((at) => this.stdio[at] ?? null);
  return result;
};

// A child that is waited for writes to files, which are read when it has ended.
children.spawnSync = function (file, args, options) {
  const [list, asked] = Array.isArray(args) ? [args, options ?? {}] : [[], args ?? options ?? {}];
  const each = streams(asked.stdio);
  const files = [];
  const given = each.map((one, at) => {
    if (!isPipe(one, at) && one !== "ignore") return one;
    files.push({ ...scratch(at === 0 && one !== "ignore" ? asked.input : undefined), at, one });
    return files.at(-1).fd;
  });
  try {
    const result = spawnSync(file, list, { ...asked, input: undefined, stdio: given });
    const told = (at) => {
      const from = files.find((one) => one.at === at && one.one !== "ignore");
      if (!from) return null;
      const said = fs.readFileSync(from.name);
      const { encoding } = asked;
      return encoding && encoding !== "buffer" ? said.toString(encoding) : said;
    };
    result.output = each.map((_, at) => (at === 0 ? null : told(at)));
    [, result.stdout, result.stderr] = result.output;
    return result;
  } finally {
    discard(files);
  }
};

function checked(result, command, options) {
  if (result.stderr?.length && options?.stdio === undefined) process.stderr.write(result.stderr);
  if (!result.error && result.status === 0) return result.stdout;
  const said = result.stderr?.length ? `\n${result.stderr}` : "";
  throw Object.assign(result.error ?? new Error(`Command failed: ${command}${said}`), result);
}

children.execFileSync = function (file, args, options) {
  const [list, asked] = Array.isArray(args) ? [args, options] : [[], args ?? options];
  return checked(children.spawnSync(file, list, asked), [file, ...list].join(" "), asked);
};
children.execSync = function (command, options) {
  const asked = { ...options, shell: options?.shell || true };
  return checked(children.spawnSync(command, [], asked), command, options);
};
require("node:module").syncBuiltinESMExports();
