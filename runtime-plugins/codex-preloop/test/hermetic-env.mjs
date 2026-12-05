// Preloaded by `npm test`: keep the suite off the developer's real Codex
// home. A real ~/.codex/hooks.json would otherwise make every sidecar turn
// probe the installed Codex for the Preloop approval hook.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

if (!process.env.PRELOOP_TEST_KEEP_CODEX_HOME) {
  process.env.CODEX_HOME = fs.mkdtempSync(path.join(os.tmpdir(), "codex-test-home-"));
}
process.env.PRELOOP_DISABLE_TELEMETRY = "true";
