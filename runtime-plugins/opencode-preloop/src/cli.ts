#!/usr/bin/env node
import { main } from "./sidecar.js";

// `preloop-opencode-plugin sidecar [--config <opencode.json>]` is an alias
// for `node dist/index.js run --config <opencode.json>`; `verify` checks
// the config.
const [command = "verify", ...rest] = process.argv.slice(2);
void main([command === "sidecar" ? "run" : command, ...rest]);
