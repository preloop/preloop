import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { RepositoryContextPreview } from './repository-context-preview';
import './repository-context-preview';

describe('Read-only repository preview', () => {
  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  it('previews only the selected primary and clears the proposal on a sibling switch', async () => {
    localStorage.setItem('accessToken', 'synthetic');
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(JSON.stringify({ detail: 'Preview disabled' }), {
        status: 403,
      })
    );
    const element = await fixture<RepositoryContextPreview>(html`
      <repository-context-preview
        flowId="flow"
        primaryId="primary"
        .projects=${[
          { id: 'primary', name: 'Controller' },
          { id: 'other', name: 'Core' },
        ]}
      >
      </repository-context-preview>
    `);
    const root = element.shadowRoot!;
    root.querySelector<HTMLElement>('[data-add-source]')!.click();
    await element.updateComplete;
    expect(
      root.querySelectorAll('section sl-option[value="primary"]')
    ).to.have.length(0);
    expect(
      root.querySelectorAll('section sl-option[value="other"]')
    ).to.have.length(1);
    for (const [label, value] of Object.entries({
      'Connected project': 'other',
      Alias: 'core',
      'Approved commit': 'a'.repeat(40),
      'Allowed roots': 'include',
      'Required reads': 'include/api.h:1-4',
    })) {
      const input = root.querySelector(
        `section [label="${label}"]`
      ) as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(
        new Event(input.tagName === 'SL-SELECT' ? 'sl-change' : 'sl-input')
      );
      await element.updateComplete;
    }
    root.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await waitUntil(
      () => root.querySelector('[role=alert]'),
      'The refused preview should show its reason',
      { timeout: 10_000 }
    );
    const request = fetch
      .getCalls()
      .find((call) =>
        String(call.args[0]).endsWith('/flows/flow/repository-context/preview')
      );
    expect(JSON.parse(String(request?.args[1]?.body))).to.deep.equal({
      primary_id: 'primary',
      mode: 'event',
      primary_commit: null,
      sources: [
        {
          project_id: 'other',
          alias: 'core',
          kind: 'fixed',
          commit: 'a'.repeat(40),
          path: null,
          roots: ['include'],
          required: [{ path: 'include/api.h', start: 1, end: 4 }],
        },
      ],
    });
    expect(root.querySelector('[role=alert]')?.textContent).to.contain(
      'Preview disabled'
    );
    element.primaryId = 'other';
    await element.updateComplete;
    expect(root.querySelector('section')).to.equal(null);
    expect(root.querySelector('[role=alert]')).to.equal(null);
  });
});
