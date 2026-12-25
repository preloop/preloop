import { expect } from '@open-wc/testing';
import { ApiError } from '../api';
import { isStartingUp, startupRetry, untilStarted } from './startup-retry';

const unanswered = (status: number) =>
  new ApiError(
    `HTTP error! status: ${status}`,
    status,
    undefined,
    undefined,
    false
  );

describe('startup-retry', () => {
  const { delayMs, limitMs } = startupRetry;
  beforeEach(() => {
    startupRetry.delayMs = 1;
  });
  afterEach(() => {
    Object.assign(startupRetry, { delayMs, limitMs });
  });

  it('waits only for a web server without an API behind it', () => {
    expect(isStartingUp(unanswered(502))).to.be.true;
    expect(isStartingUp(unanswered(503))).to.be.true;
    expect(isStartingUp(unanswered(500))).to.be.false;
    expect(isStartingUp(new ApiError('Registration is paused', 503))).to.be
      .false;
    expect(isStartingUp(new Error('HTTP error! status: 502'))).to.be.false;
  });

  it('repeats the request until it is answered', async () => {
    let calls = 0;
    let waits = 0;
    const answer = await untilStarted(
      async () => {
        calls += 1;
        if (calls < 3) throw unanswered(502);
        return 'up';
      },
      () => {
        waits += 1;
      },
      () => true
    );
    expect([answer, calls, waits]).to.deep.equal(['up', 3, 2]);
  });

  it('names what to check when the API never comes up', async () => {
    startupRetry.limitMs = 0;
    const error = await untilStarted(
      () => Promise.reject(unanswered(503)),
      () => undefined,
      () => true
    ).catch((caught) => caught);
    expect(error.message).to.contain('docker compose logs api');
  });

  it('stops when the page is gone', async () => {
    let calls = 0;
    let open = true;
    const error = await untilStarted(
      () => {
        calls += 1;
        return Promise.reject(unanswered(502));
      },
      () => {
        open = false;
      },
      () => open
    ).catch((caught) => caught);
    expect(calls).to.equal(1);
    expect(error.status).to.equal(502);
  });
});
