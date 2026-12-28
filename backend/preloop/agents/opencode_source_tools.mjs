// Keeps the file tools of the Preloop agent inside the public source and their
// results short. OpenCode's own permission rules already refuse every path
// outside it. This hook runs before them, resolves links, and bounds what a
// result adds to every later model request of the conversation.
import { existsSync, realpathSync } from "node:fs";
import { resolve, sep } from "node:path";

const PATHS = { read: "filePath", grep: "path", glob: "path" };
// The harness describes them at length, for a coding agent with a shell. These
// words go with every model request, so they are few.
const ABOUT = {
  read:
    "Read up to 200 lines of one file of Preloop's source, documentation or " +
    "Helm chart, from line offset. " +
    "Search first, then read around a match.",
  grep:
    "Search the text of Preloop's source with a regular expression. Returns " +
    "file, line number and line. Narrow it with path or include.",
  glob: "Find files of Preloop's source by name, like **/*budget*.py.",
};
const READ_LINES = 200;
const READ_BYTES = 12_000;
// All results of one message together. Every later request carries them again.
const TURN_BYTES = 60_000;
const LISTED = 40;
const LINE = 200;
// Longer than the driver tries to download the tree.
const WAIT_MS = 50_000;
const ABSENT =
  "The source of Preloop is not available in this workspace. Do not conclude " +
  "from this that something is missing in Preloop. Do not try again. Say in one " +
  "sentence that you cannot read the source here, and go on with what you have.";
const ENOUGH =
  "You have read as much of the source as one message allows. Answer from it, " +
  "and say what you did not look at.";
const LIMITS =
  "(Source of this version: what the software can do. Not whether it is " +
  "switched on here or set up in this account.)";

/** Bring a result to its first lines, each cut to a readable length. */
function shortened(tool, text, root) {
  const lines = text.replaceAll(root + sep, "").split("\n");
  if (tool === "read") {
    let bytes = 0;
    const end = lines.findIndex(
      (line) => (bytes += Buffer.byteLength(line) + 1) > READ_BYTES,
    );
    if (end < 0) return lines.join("\n");
    return `${lines.slice(0, end).join("\n")}\n(Cut here. Read on with offset.)`;
  }
  const kept = [];
  let listed = 0;
  for (const line of lines) {
    if (!line) continue;
    const found = tool === "glob" ? line : line.startsWith("  Line ");
    if (found && ++listed > LISTED) {
      kept.push(`(Only the first ${LISTED} are shown. Search more precisely.)`);
      break;
    }
    kept.push(line.length > LINE ? `${line.slice(0, LINE)}...` : line);
  }
  return kept.join("\n");
}

/** Build the hooks for one source directory. */
export function sourceTools(root, waitMs = WAIT_MS) {
  let end = 0;
  const ready = async () => {
    // The first call makes the driver download the tree. None runs on half of it.
    // All calls share one wait, so a lost download costs the time only once.
    end ||= Date.now() + waitMs;
    for (;;) {
      if (existsSync(`${root}/VERSION`)) return;
      if (existsSync(`${root}.failed`) || Date.now() > end) throw new Error(ABSENT);
      await new Promise((done) => setTimeout(done, 100));
    }
  };
  let used = 0;
  return {
    "chat.message": async () => {
      used = 0;
    },
    "tool.definition": async ({ toolID }, tool) => {
      if (ABOUT[toolID]) tool.description = ABOUT[toolID];
    },
    "tool.execute.before": async ({ tool }, { args }) => {
      const key = PATHS[tool];
      if (!key) return;
      if (used >= TURN_BYTES) throw new Error(ENOUGH);
      await ready();
      const base = realpathSync(root);
      const asked = resolve(base, String(args[key] || "."));
      const real = existsSync(asked) ? realpathSync(asked) : asked;
      // With the separator, so a directory beside it with a longer name is out.
      if (!`${real}${sep}`.startsWith(base + sep))
        throw new Error("Only the source of Preloop can be read here.");
      args[key] = asked;
      if (tool === "read") {
        const limit = Number(args.limit) || READ_LINES;
        args.limit = Math.min(limit, READ_LINES);
      }
    },
    "tool.execute.after": async ({ tool }, result) => {
      if (!PATHS[tool] || typeof result?.output !== "string") return;
      result.output = `${shortened(tool, result.output, root)}\n${LIMITS}`;
      used += Buffer.byteLength(result.output);
    },
  };
}

export default {
  id: "preloop-source",
  server: async () => sourceTools("/tmp/preloop-source"),
};
