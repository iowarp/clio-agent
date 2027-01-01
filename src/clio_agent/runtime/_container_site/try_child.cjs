// What CLIO has Node run to see whether it can start a child with pipes in a Windows container.
const { spawnSync } = require("node:child_process");
const done = spawnSync(process.execPath, ["-e", "console.log(7)"], { timeout: 5000 });
process.exit(String(done.stdout).trim() === "7" ? 0 : 1);
