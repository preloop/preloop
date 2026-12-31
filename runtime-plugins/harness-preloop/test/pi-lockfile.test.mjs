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

test("pinned Pi lockfile does not install malleable @stablelib/ed25519", () => {
  // GHSA-x3ff-w252-2g7j: verify() accepted S >= L through 2.0.2.
  // standardwebhooks 1.4.2 no longer depends on the package.
  const versions = versionsOf("@stablelib/ed25519");
  for (const version of versions) {
    assert.ok(
      atLeast(version, "2.1.0"),
      `@stablelib/ed25519 ${version} is malleable`,
    );
  }
});

test("pinned Pi lockfile has no ws below 8.23.2", () => {
  // 8.23.2 fixes GHSA-rx28-c24h-x234 and GHSA-w7p6-25gg-jppr.
  // The override pins 8.23.4, the current 8.23 release.
  const versions = versionsOf("ws");
  assert.ok(versions.length > 0);
  for (const version of versions) {
    assert.ok(atLeast(version, "8.23.2"), `ws ${version} is vulnerable`);
  }
});

test("pinned Pi lockfile has no minimatch below 11.0.25", () => {
  // 11.0.1 fixed GHSA-g3hv-75wg-m249. 11.0.8 fixes the December 2026
  // advisories: GHSA-cf2h-pxjq-68xw, GHSA-hqmv-qgp3-jx75, GHSA-c859-jr93-m5j4.
  // 11.0.25 fixes GHSA-p9q2-3w37-w9wr. The override pins 11.0.31, the current 11.0 release.
  const versions = versionsOf("minimatch");
  assert.ok(versions.length > 0);
  for (const version of versions) {
    assert.ok(atLeast(version, "11.0.25"), `minimatch ${version} is vulnerable`);
  }
});
