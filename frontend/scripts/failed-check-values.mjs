// The test runner copies the actual and expected values of a failed check into
// its result. A page element cannot be copied. The copy then throws, the
// result is never sent, and the file is reported as "did not finish" without
// the name of the failed test. This guard replaces values that cannot be
// copied with a short text. The failure itself, its message and its stack stay
// as they are.

/** Runs in the test page, so it must not use anything from this module. */
export function describeFailedValues(Mocha) {
  const { prototype } = Mocha.Runner;
  const fail = prototype.fail;

  function describe(value) {
    try {
      if (value instanceof Element) {
        return value.cloneNode(false).outerHTML.slice(0, 200);
      }
      return `[${typeof value}] ${String(value)}`.slice(0, 200);
    } catch {
      return '[value that cannot be shown]';
    }
  }

  prototype.fail = function (runnable, error, force) {
    for (const key of ['actual', 'expected']) {
      try {
        structuredClone(error[key]);
      } catch {
        try {
          error[key] = describe(error[key]);
        } catch {
          // A read-only error is still reported to mocha below.
        }
      }
    }
    return fail.call(this, runnable, error, force);
  };
}
