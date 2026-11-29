import assert from "node:assert/strict";
import { once } from "node:events";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { SidecarMaintenance } from "../dist/maintenance.generated.js";

test("an abandoned drain releases admission and discards its checkpoint", async t => {
  if (process.platform === "win32") return t.skip("Unix user service");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sc-"));
  const socket = path.join(dir, "c");
  const gate = new SidecarMaintenance();
  t.after(() => { gate.stop(); fs.rmSync(dir, { recursive: true, force: true }); });
  let attached = true;
  await gate.listen(socket, {}, () => [["native-id", "/workspace"]], () => {}, () => attached);
  const client = net.createConnection(socket + ".update");
  await once(client, "connect");
  const request = async op => {
    const data = once(client, "data");
    client.write(op + "\n");
    return JSON.parse((await data)[0]);
  };
  assert.equal((await request("drain")).launcher_attached, true);
  assert.equal(gate.draining, false);
  attached = false;
  gate.active = 1;
  assert.equal((await request("drain")).active, 1);
  assert.equal(gate.draining, true);
  assert.equal(fs.existsSync(socket + ".update.sessions"), false);
  gate.active = 0;
  assert.equal((await request("drain")).active, 0);
  assert.deepEqual(JSON.parse(fs.readFileSync(socket + ".update.sessions")).sessions,
    [["native-id", "/workspace"]]);
  client.end();
  await once(client, "close");
  assert.equal(gate.draining, false);
  assert.equal(fs.existsSync(socket + ".update.sessions"), false);
});

test("a server requirement checks policy in the CLI and hands off after the turn", async t => {
  if (process.platform === "win32") return t.skip("Unix user service");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sc-"));
  const cli = path.join(dir, "preloop");
  fs.writeFileSync(cli, '#!/bin/sh\n[ "$1 $2 $3 $5" = "update runtime-package claude 1.0.0" ] || exit 1\necho restart\n', {mode: 0o700});
  const previous = process.env.PRELOOP_SIDECAR_CLI;
  process.env.PRELOOP_SIDECAR_CLI = cli;
  const gate = new SidecarMaintenance();
  t.after(() => {
    gate.stop();
    if (previous === undefined) delete process.env.PRELOOP_SIDECAR_CLI;
    else process.env.PRELOOP_SIDECAR_CLI = previous;
    fs.rmSync(dir, {recursive: true, force: true});
  });
  const socket = path.join(dir, "c");
  const sessions = () => [["native-id", "/workspace"]];
  await gate.listen(socket, {}, sessions, () => {}, () => false);
  gate.active = 1;
  let restart;
  const handedOff = new Promise(resolve => { restart = resolve; });
  gate.checkRequired("claude", "1.0.0", sessions, restart, assert.fail);
  for (let i = 0; !gate.draining && i < 100; ++i) {
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.ok(gate.draining);
  assert.equal(fs.existsSync(socket + ".update.sessions"), false);
  gate.active = 0;
  await handedOff;
  assert.deepEqual(JSON.parse(fs.readFileSync(socket + ".update.sessions")).sessions, sessions());
});
