import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { hrtime } from 'node:process';
import { setTimeout as wait } from 'node:timers/promises';

// AUTH_LOGIN_IP counts all JSON logins together. Space requests from the
// previous completion, rounding up past the millisecond clock boundary.
const spacingMs = 60_000 / 10 + 1;
const clock = {
  now: (): number => Number(hrtime.bigint() / 1_000_000n),
  wait: (ms: number): Promise<void> => wait(ms),
};

type LoginIssue = 'earlier sign-in failed' | `sign-in HTTP ${number}`;

class SignInFailure extends Error {
  readonly issue?: LoginIssue;

  constructor(issue?: LoginIssue) {
    super(issue ?? 'Seeded sign-in failed');
    this.issue = issue;
  }
}

/** Project only known status numbers from the login POST itself. */
export function checkLogin(response: {
  ok(): boolean;
  status(): number;
}): void {
  if (response.ok()) return;
  const status = response.status();
  const allowed = [400, 401, 403, 404, 409, 422, 429, 500, 502, 503, 504];
  throw new SignInFailure(
    allowed.includes(status) ? `sign-in HTTP ${status}` : undefined
  );
}

export function exceptionIssues(stage: string, error: unknown): string[] {
  const issues = [stage + ' exception'];
  if (stage === 'sign-in' && error instanceof SignInFailure && error.issue)
    issues.push(error.issue);
  return issues;
}

/**
 * Playwright clears the project output directory once per run. Its single
 * worker can restart after any test failure, so keep only the next allowed
 * time or a stop marker there. The authenticated state stays in memory.
 */
export async function pacedLogin<T>(
  outputDir: string,
  setup: () => Promise<T>,
  time = clock
): Promise<T> {
  const marker = join(outputDir, '.console-login');
  try {
    const saved = await readFile(marker, 'utf8').catch(
      (error: NodeJS.ErrnoException) => {
        if (error.code === 'ENOENT') return '0';
        throw error;
      }
    );
    if (!/^\d+$/.test(saved)) throw new SignInFailure('earlier sign-in failed');
    const next = Number(saved);
    let remaining = next - time.now();
    while (remaining > 0) {
      await time.wait(remaining);
      remaining = next - time.now();
    }
    await writeFile(marker, 'blocked');
    const state = await setup();
    await writeFile(marker, String(time.now() + spacingMs));
    return state;
  } catch (error) {
    // Transport, parsing and switch errors can contain private material.
    throw error instanceof SignInFailure ? error : new SignInFailure();
  }
}

/** Reuse only within one frame's navigation test, including across groups. */
export function navigationLogin<T>(
  login: () => Promise<T>,
  now = Date.now
): () => Promise<T> {
  let state: T | undefined;
  let signedIn = 0;
  let failed = false;
  return async (): Promise<T> => {
    if (failed) throw new SignInFailure('earlier sign-in failed');
    if (state === undefined || now() - signedIn > 10 * 60_000) {
      failed = true;
      state = await login();
      signedIn = now();
      failed = false;
    }
    return state;
  };
}
