// It ends the program: CLIO reads why, and runs it beside the agent's commands from then on.
"use strict";
module.exports = function refused(name) {
  require("node:fs").writeSync(
    2,
    `ERR_CLIO_CONTAINER_PIPES: ${name} gives a child process pipes, which this version of Node ` +
      "cannot make in a Windows container. CLIO starts this program outside one from now on.\n",
  );
  process.exit(1);
};
