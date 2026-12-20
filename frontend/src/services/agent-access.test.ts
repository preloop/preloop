import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import {
  AgentAccessError,
  SIGN_IN_REQUIRED,
  previewAgentAccess,
} from './agent-access';

/** An owner reaches the person-only preview with a token, not a browser (#3356). */
describe('agent access preview refusals', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-only'));
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  const refuse = (detail: string) =>
    sinon.stub(window, 'fetch').resolves(
      new Response(JSON.stringify({ detail }), {
        status: 403,
        headers: { 'Content-Type': 'application/json' },
      })
    );

  it('says a browser sign-in is needed when the server refuses a token', async () => {
    refuse('Sign in to the console to make this change.');
    const error = await previewAgentAccess({} as never).catch((e) => e);
    expect(error).to.be.instanceOf(AgentAccessError);
    expect(error.message).to.equal(SIGN_IN_REQUIRED);
  });

  it('keeps the permission wording for any other refusal', async () => {
    refuse('Account administrator required.');
    const error = await previewAgentAccess({} as never).catch((e) => e);
    expect(error.message).to.contain('You no longer have permission');
  });
});
