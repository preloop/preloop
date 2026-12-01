import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const lock = JSON.parse(
  readFileSync(new URL("../agents/pi/package-lock.json", import.meta.url), "utf8"),
);

function versionsOf(name) {
  return Object.entries(lock.packages)
    .filter(([path]) => path.endsWith(`node_modules/${name}`))
    .map(([, entry]) => entry.version);
}

function atLeast(version, floor) {
  const a = version.split(".").map(Number);
  const b = floor.split(".").map(Number);
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] > b[i];
  }
  return true;
}

test("pinned Pi lockfile has no minimatch below 11.0.8", () => {
  // 11.0.1 fixed GHSA-g3hv-75wg-m249. 11.0.8 fixes the December 2026
  // advisories: GHSA-cf2h-pxjq-68xw, GHSA-hqmv-qgp3-jx75, GHSA-c859-jr93-m5j4.
  // The package.json override is 11.0.10, which also fixes GHSA-3924-r96c-gp9w.
  const versions = versionsOf("minimatch");
  assert.ok(versions.length > 0);
  for (const version of versions) {
    assert.ok(atLeast(version, "11.0.8"), `minimatch ${version} is vulnerable`);
  }
});
