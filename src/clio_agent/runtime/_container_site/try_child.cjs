// What CLIO has Node run to see what it can do with children in a Windows container. Each child is
// Node itself. It says for each case "ok" or what was wrong, and ends with 0 when all are.
"use strict";
const { execFile, fork, spawn, spawnSync } = require("node:child_process");
const node = process.execPath;
const LIMIT = 5000;
const ECHO = "process.stdin.on('data', (said) => process.stdout.write(said))";

const told = (done) => `${done.error ?? `status ${done.status} ${done.signal ?? ""}`} ${done.stderr ?? ""}`;

// All that `child` wrote to its stream `at`, once it has closed.
const heard = (child, at) =>
  new Promise((resolve, reject) => {
    let said = "";
    child.stdio[at].on("data", (some) => (said += some));
    child.on("error", reject);
    child.on("close", () => resolve(said));
    setTimeout(() => reject(new Error(`it did not end, and said ${said}`)), LIMIT);
  });

const CASES = {
  // It has no pipes: where this fails, the others say nothing of pipes.
  starts() {
    const done = spawnSync(node, ["-e", "process.exit(7)"], { stdio: "inherit", timeout: LIMIT });
    return done.status === 7 || told(done);
  },
  waited_for() {
    const done = spawnSync(node, ["-e", ECHO], { input: "7", encoding: "utf8", timeout: LIMIT });
    return done.stdout === "7" || told(done);
  },
  async exec_file() {
    const said = await new Promise((resolve, reject) =>
      execFile(node, ["-e", "console.log(8)"], { timeout: LIMIT }, (error, out) =>
        error ? reject(error) : resolve(out),
      ),
    );
    return said.trim() === "8" || said;
  },
  async spawned() {
    const child = spawn(node, ["-e", ECHO], { stdio: ["pipe", "pipe", "ignore"] });
    child.stdin.end("9");
    const said = await heard(child, 1);
    return said === "9" || said;
  },
  async extra_pipe() {
    const write = "require('node:fs').writeSync(3, '10')";
    const said = await heard(
      spawn(node, ["-e", write], { stdio: ["ignore", "ignore", "ignore", "pipe"] }),
      3,
    );
    return said === "10" || said;
  },
  // A channel works, or the program says that it cannot have one; it must not wait for ever.
  fork() {
    const done = spawnSync(node, [__filename, "fork"], { encoding: "utf8", timeout: LIMIT });
    return done.status === 0 || done.stderr?.includes("ERR_CLIO_CONTAINER_PIPES") || told(done);
  },
};

async function main() {
  process.exitCode = 1; // also where it ends with a case still open
  const found = {};
  for (const [name, attempt] of Object.entries(CASES)) {
    try {
      const said = await attempt();
      found[name] = said === true ? "ok" : String(said).slice(0, 300);
    } catch (error) {
      found[name] = String(error).slice(0, 300);
    }
  }
  const good = Object.values(found).every((said) => said === "ok");
  console.error(`${JSON.stringify(found)} in ${process.cwd()}`);
  process.exit(good ? 0 : 1);
}

if (process.argv[2] === "answer") {
  process.send("here", () => process.disconnect());
} else if (process.argv[2] === "fork") {
  fork(__filename, ["answer"]).on("message", (said) => process.exit(said === "here" ? 0 : 2));
} else {
  main();
}
