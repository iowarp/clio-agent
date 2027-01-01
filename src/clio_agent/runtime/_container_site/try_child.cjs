// What CLIO has Node run to see whether it can start a child with pipes in a Windows container.
"use strict";
const { execFile, spawn, spawnSync } = require("node:child_process");
const node = process.execPath;
const echo = "process.stdin.on('data', (said) => process.stdout.write(said))";
const wrong = (what) => {
  console.error(what);
  process.exit(1);
};

const done = spawnSync(node, ["-e", echo], { input: "7", encoding: "utf8", timeout: 5000 });
if (done.stdout !== "7") wrong(`spawnSync said ${done.stdout} ${done.stderr} ${done.error}`);
execFile(node, ["-e", "console.log(8)"], (error, said) => {
  if (error || said.trim() !== "8") wrong(`execFile said ${said} ${error}`);
  const child = spawn(node, ["-e", echo], { stdio: ["pipe", "pipe", "ignore"] });
  let heard = "";
  child.stdout.on("data", (some) => (heard += some));
  child.on("close", (code) => (heard === "9" ? process.exit(0) : wrong(`spawn said ${heard} ${code}`)));
  child.stdin.end("9");
});
setTimeout(() => wrong("no child ended"), 15000).unref();
