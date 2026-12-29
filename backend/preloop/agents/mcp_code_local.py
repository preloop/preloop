"""One Linux Code Mode invocation. Run with isolated Python and private pipes.

No guest data is read until limits and the syscall filter are installed.
QuickJS has no Python callbacks. Only the parent can dispatch broker requests.
"""

import ctypes as c
import json
import os
import resource
import sys
from typing import Any

import quickjs  # type: ignore[import-not-found,import-untyped]

_MIB = 1024 * 1024
_MAX_REPLY = 256 * 1024
_KILL_PROCESS = 0x80000000
_ALLOW = 0x7FFF0000
_EQ = 4
_MASKED_EQ = 7
_PROT_EXEC = 4
_MAP_ANONYMOUS = 0x20


class _Comparison(c.Structure):
    """Linux libseccomp's scmp_arg_cmp, passed by pointer to rule_add_array."""

    _fields_ = [
        ("arg", c.c_uint),
        ("op", c.c_int),
        ("datum_a", c.c_uint64),
        ("datum_b", c.c_uint64),
    ]


def _restrict_syscalls() -> None:
    """Apply a default-kill filter. Any missing symbol or failed rule is fatal."""
    lib = c.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [c.c_uint32]
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [
        c.c_void_p,
        c.c_uint32,
        c.c_int,
        c.c_uint,
        c.POINTER(_Comparison),
    ]
    lib.seccomp_load.argtypes = [c.c_void_p]
    ctx = lib.seccomp_init(_KILL_PROCESS)
    if not ctx:
        raise RuntimeError("Cannot initialize seccomp")

    def allow(name: bytes, *checks: _Comparison) -> None:
        nr = lib.seccomp_syscall_resolve_name(name)
        args = (_Comparison * len(checks))(*checks)
        if nr < 0 or lib.seccomp_rule_add_array(ctx, _ALLOW, nr, len(args), args):
            raise RuntimeError("Cannot configure seccomp")

    allow(b"read", _Comparison(0, _EQ, 0, 0))
    allow(b"write", _Comparison(0, _EQ, 1, 0))
    non_exec = _Comparison(2, _MASKED_EQ, _PROT_EXEC, 0)
    allow(
        b"mmap",
        non_exec,
        _Comparison(3, _MASKED_EQ, _MAP_ANONYMOUS, _MAP_ANONYMOUS),
    )
    allow(b"mprotect", non_exec)
    for name in (
        b"munmap",
        b"mremap",
        b"brk",
        b"clock_gettime",
        b"gettimeofday",
        b"exit",
        b"exit_group",
    ):
        allow(name)
    if lib.seccomp_load(ctx):
        raise RuntimeError("Cannot load seccomp")


def _confine() -> None:
    """Drop root, cap the process and disable privilege gain before guest input."""
    if sys.platform != "linux" or os.uname().machine not in {"aarch64", "x86_64"}:
        raise RuntimeError("Unsupported worker platform")
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    if 0 in os.getresuid():
        raise RuntimeError("Cannot drop privileges")
    libc = c.CDLL(None)
    # PR_SET_NO_NEW_PRIVS and PR_SET_DUMPABLE.
    if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(4, 0, 0, 0, 0):
        raise RuntimeError("Cannot restrict process")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (3, 4))
    resource.setrlimit(resource.RLIMIT_AS, (128 * _MIB, 128 * _MIB))
    _restrict_syscalls()


_BOOTSTRAP = """
'use strict';
for (const fn of [function(){}, async function(){}, function*(){}, async function*(){}]) {
  Object.defineProperty(Object.getPrototypeOf(fn), "constructor", {value: undefined});
}
delete globalThis.eval;
delete globalThis.Function;
delete globalThis.SharedArrayBuffer;
delete globalThis.Atomics;
let pending = [], result, failed = false;
const tools = Object.freeze({
  propose: (id, args) => new Promise(resolve =>
    pending.push({id: 'propose:' + id, args, resolve: () => resolve(undefined)})),
  call: (id, args) => new Promise(resolve => pending.push({id, args, resolve})),
});
async function start(fn, inputs) {
  try {
    if (typeof fn !== 'function' ||
        Object.prototype.toString.call(fn) !== '[object AsyncFunction]') {
      failed = true;
      return;
    }
    const value = await fn(tools, inputs);
    result = {type: 'done', value};
  } catch (error) {
    failed = true;
  }
}
function next(width = 1) {
  if (!failed && pending.length) {
    if (width > 1 && pending.length > 1) {
      const calls = pending.slice(0, width).map(({id, args}) => ({id, args}));
      return JSON.stringify({type: 'batch', calls});
    }
    const {id, args} = pending[0];
    return JSON.stringify({type: 'call', id, args});
  }
  if (!failed && result && result.value !== undefined) return JSON.stringify(result);
  return JSON.stringify({type: 'error'});
}
"""


def _step(context: Any, request: dict[str, Any], first: bool) -> dict[str, Any]:
    """Drain promise jobs and return one protocol message for the broker."""
    value = request.get("inputs", {}) if first else request["value"]
    # Preserve own properties named __proto__ and avoid interpolating raw data.
    encoded = json.dumps(json.dumps(value, allow_nan=False))
    if first:
        context.eval(
            f'"use strict"; start((\n{request["source"]}\n), JSON.parse({encoded})); void 0;'
        )
    elif request.get("batch") is True:
        context.eval(
            f"for (const item of JSON.parse({encoded})) pending.shift().resolve(item); void 0;"
        )
    else:
        context.eval(f"pending.shift().resolve(JSON.parse({encoded})); void 0;")
    while context.execute_pending_job():
        pass
    width = int(request.get("width", 1))
    frame = json.loads(context.eval(f"next({width})"))
    if not isinstance(frame, dict):
        raise ValueError("Invalid frame")
    return frame


def _main() -> int:
    context = quickjs.Context()
    context.set_memory_limit(32 * _MIB)
    context.set_max_stack_size(512 * 1024)
    context.eval(_BOOTSTRAP)
    _confine()
    first = True
    while True:
        line = sys.stdin.buffer.readline(_MAX_REPLY + 1)
        if not line.endswith(b"\n"):
            return 1
        request = json.loads(line)
        if request["v"] != 1:
            return 1
        try:
            frame = _step(context, request, first)
        except (quickjs.JSException, ValueError, TypeError, RecursionError):
            frame = {"type": "error"}
        frame.update(v=1, handle=request["handle"])
        reply = json.dumps(
            frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        sys.stdout.buffer.write(reply.encode() + b"\n")
        sys.stdout.buffer.flush()
        if frame.get("type") not in {"call", "batch"}:
            return 0
        first = False


if __name__ == "__main__":
    try:
        os._exit(_main())
    except Exception:
        # Never log submitted code, arguments, or interpreter diagnostics.
        os._exit(1)
