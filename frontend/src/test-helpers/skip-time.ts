import sinon from 'sinon';

const real = Date.now.bind(Date);

/**
 * Move the clock on, so the gap between two passive reads has passed. Timers
 * keep running in real time. `sinon.restore()` puts the clock back.
 */
export function skipTime(ms = 60_000): void {
  const at = Date.now() + ms - real();
  (Date.now as Partial<sinon.SinonStub>).restore?.();
  sinon.stub(Date, 'now').callsFake(() => real() + at);
}
