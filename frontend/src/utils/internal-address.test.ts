import { expect, fixture, html } from '@open-wc/testing';
import {
  INTERNAL_ADDRESS_MESSAGE,
  RUNNER_GUIDE_URL,
  withGuideLink,
} from './internal-address';
import { serverProblem } from './mcp-sign-in';

describe('withGuideLink', () => {
  it('links the runner guide and keeps the sentence', async () => {
    const el = await fixture(
      html`<p>${withGuideLink(`Through a runner: ${RUNNER_GUIDE_URL}`)}</p>`
    );
    const link = el.querySelector('a')!;
    expect(link.href).to.equal(RUNNER_GUIDE_URL);
    expect(link.rel).to.contain('noopener');
    expect(el.textContent).to.equal('Through a runner: runner guide');
  });

  it('names the cause for a signed-in server too', () => {
    const server = { auth_type: 'oauth', status: 'error' } as any;
    for (const connection_state of ['connected', 'disconnected'])
      expect(
        serverProblem({
          ...server,
          connection_state,
          last_error: INTERNAL_ADDRESS_MESSAGE,
        })
      ).to.equal(INTERNAL_ADDRESS_MESSAGE);
  });

  it('leaves every other address as text', async () => {
    const message = 'Failed: <b>see</b> https://elsewhere.example/guide';
    const el = await fixture(html`<p>${withGuideLink(message)}</p>`);
    expect(el.querySelector('a, b')).to.equal(null);
    expect(el.textContent).to.equal(message);
  });
});
