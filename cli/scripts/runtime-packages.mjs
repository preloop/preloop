// Generate the CLI's requirements directly from the packages shipped with it.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const cli = fileURLToPath(new URL("../", import.meta.url));
const dest = path.join(cli, "internal/cmd/runtime-packages");
const versions = {};
for (const runtime of ["claude", "codex", "opencode", "harness", "openclaw"]) {
  const cwd = path.join(cli, "../runtime-plugins", runtime + "-preloop");
  const { name, version } = JSON.parse(fs.readFileSync(path.join(cwd, "package.json")));
  versions[name] = version;
  if (runtime !== "openclaw" && process.argv.includes("--bundle")) {
    const archive = path.join(dest, name.slice(1).replace("/", "-") + "-" + version + ".tgz");
    if (process.argv.includes("--incremental") && fs.existsSync(archive)) {
      const inputs = fs.readdirSync(cwd).filter(file => /\.(json|mjs|md)$/.test(file)).map(file => path.join(cwd, file));
      if (fs.existsSync(path.join(cwd, "src"))) {
        inputs.push(...fs.readdirSync(path.join(cwd, "src")).map(file => path.join(cwd, "src", file)));
      }
      inputs.push(fileURLToPath(import.meta.url), path.join(cwd, "../sidecar-maintenance.ts"), path.join(cwd, "../prepare-sidecar.mjs"));
      if (inputs.every(file => fs.statSync(file).mtimeMs <= fs.statSync(archive).mtimeMs)) continue;
    }
    const run = (...args) => execFileSync("npm", args, { cwd, stdio: "inherit" });
    if (runtime !== "harness") {
      run("ci", "--ignore-scripts", "--no-audit", "--no-fund");
      run("run", "build");
    }
    run("pack", "--ignore-scripts", "--pack-destination", dest);
  }
}
fs.writeFileSync(path.join(dest, "versions.json"), JSON.stringify(versions, null, 2) + "\n");
