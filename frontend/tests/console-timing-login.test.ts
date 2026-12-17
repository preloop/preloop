/** Run with node --test tests/console-timing-login.test.ts, outside Playwright. */
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { test, type TestContext } from 'node:test';
import {
  checkLogin,
  exceptionIssues,
  navigationLogin,
  pacedLogin,
} from './console-timing-login.ts';

type Login = (status?: number) => Promise<number>;
interface Fixture {
  directory: string;
  worker(): Login;
  advance(ms: number): void;
  now(): number;
  wait(ms: number): Promise<void>;
  posts: number[];
}

async function fixture(t: TestContext): Promise<Fixture> {
  const directory = await mkdtemp('.console-login-');
  t.after(() => rm(directory, { recursive: true, force: true }));
  let time = 0;
  const now = (): number => time;
  const advance = (ms: number): void => {
    time += ms;
  };
  // An early timer wakeup must leave the last millisecond to wait.
  const wait = async (ms: number): Promise<void> =>
    advance(Math.max(ms - 1, 1));
  const posts: number[] = [];
  function worker(): Login {
    return (status = 200) =>
      pacedLogin(
        directory,
        async () => {
          posts.push(now());
          checkLogin({ ok: () => status === 200, status: () => status });
          return posts.length;
        },
        { now, wait }
      );
  }
  return { directory, worker, advance, now, wait, posts };
}

test('all controls and both frames share one login window across workers', async (t) => {
  const { worker, advance, now, posts } = await fixture(t);
  let login = worker();
  for (let i = 0; i < 10; i++) {
    await login();
    advance(4500);
  }
  for (const frame of ['old', 'new']) {
    // Playwright replaces its sole worker after a failed test.
    login = worker();
    await login(); // Empty scope
    const state = navigationLogin(login, now);
    const initial = await state();
    assert.equal(await state(), initial, frame);
  }
  await login(); // Briefing
  assert.equal(posts.length, 15);
  for (const [i, at] of posts.entries())
    if (i >= 10) assert.ok(at - posts[i - 10] > 60_000);
});

test('only the next allowed time crosses workers, even after slow setup', async (t) => {
  const { directory, worker, advance, now, wait, posts } = await fixture(t);
  const session = { value: 'private' };
  const result = await pacedLogin(
    directory,
    async () => {
      advance(9000);
      return session;
    },
    { now, wait }
  );
  assert.equal(result, session);
  assert.match(await readFile(directory + '/.console-login', 'utf8'), /^\d+$/);
  const login = worker();
  await login();
  assert.ok(posts[0] > 15_000);
});

test('navigation reuses setup through ten minutes and stops on a failed renewal', async (t) => {
  const { worker, now, advance, posts } = await fixture(t);
  const login = worker();
  const state = navigationLogin(() => login(posts.length ? 429 : 200), now);
  assert.equal(await state(), 1);
  advance(600_000);
  assert.equal(await state(), 1);
  advance(1);
  await assert.rejects(state, (error: unknown) => {
    assert.deepEqual(exceptionIssues('sign-in', error), [
      'sign-in exception',
      'sign-in HTTP 429',
    ]);
    assert.deepEqual(exceptionIssues('measurement', error), [
      'measurement exception',
    ]);
    return true;
  });
  await assert.rejects(state, /earlier sign-in failed/);
  await assert.rejects(worker(), /earlier sign-in failed/);
  assert.deepEqual(posts, [0, 600_001]);
});

test('an initial setup failure stops later groups and controls without retry', async (t) => {
  const { worker, now, posts } = await fixture(t);
  const login = worker();
  const state = navigationLogin(() => login(401), now);
  await assert.rejects(state, /HTTP 401/);
  for (const blocked of [state, worker(), navigationLogin(worker(), now)]) {
    await assert.rejects(blocked, (error: unknown) => {
      assert.deepEqual(exceptionIssues('sign-in', error), [
        'sign-in exception',
        'earlier sign-in failed',
      ]);
      return true;
    });
  }
  assert.equal(posts.length, 1);
});

test('only allowlisted login response codes can reach setup diagnostics', async (t) => {
  for (const status of [200, 429.5, 599, '429', 'private']) {
    assert.throws(
      () => checkLogin({ ok: () => false, status: () => status as number }),
      { message: 'Seeded sign-in failed' }
    );
  }
  const { directory, worker, posts, now, wait } = await fixture(t);
  const failure = Object.assign(new Error('private'), { status: 429 });
  await assert.rejects(
    pacedLogin(
      directory,
      async () => {
        throw failure;
      },
      { now, wait }
    ),
    (error: unknown) => {
      assert.equal(String(error), 'Error: Seeded sign-in failed');
      assert.deepEqual(exceptionIssues('sign-in', error), [
        'sign-in exception',
      ]);
      assert.doesNotMatch(JSON.stringify(error), /private|429/);
      return true;
    }
  );
  await assert.rejects(worker(), /earlier sign-in failed/);
  assert.equal(
    await readFile(directory + '/.console-login', 'utf8'),
    'blocked'
  );
  assert.deepEqual(posts, []);
});
