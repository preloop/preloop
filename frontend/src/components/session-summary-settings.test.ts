import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import type { SessionSummarySetting } from '../session-summary-api';
import './session-summary-settings';
import type { SessionSummarySettings } from './session-summary-settings';

const SMALL = '11111111-1111-4111-8111-111111111111';

function setting(
  extra: Partial<SessionSummarySetting> = {}
): SessionSummarySetting {
  return {
    enabled: true,
    off_since: null,
    auto_disabled: false,
    off_reason: null,
    last_failure_model: null,
    failure_threshold: 5,
    ai_model_id: null,
    model_state: 'default',
    chosen_model_name: null,
    effective_model_name: 'Example main',
    default_model_name: 'Example main',
    model_help:
      'Summaries use the model chosen here, whatever models an agent is allowed to use.',
    can_edit: true,
    models: [
      { id: SMALL, name: 'Example small', provider_name: 'example-provider' },
    ],
    ...extra,
  };
}

const FAILED = {
  enabled: false,
  auto_disabled: true,
  off_since: '2026-01-02T05:10:00Z',
  off_reason:
    'the summary model did not answer 5 times in a row (bad gateway from the model host)',
  last_failure_model: 'Example main',
};

describe('session-summary-settings', () => {
  let stub: sinon.SinonStub;
  let state: SessionSummarySetting;
  let puts: Record<string, unknown>[];
  let refuse: boolean;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    state = setting();
    puts = [];
    refuse = false;
    stub = sinon
      .stub(window, 'fetch')
      .callsFake(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          if (refuse) return new Response('{}', { status: 403 });
          const body = JSON.parse(String(init.body));
          puts.push(body);
          state = { ...state, ...body };
          if (body.enabled)
            state = {
              ...state,
              off_since: null,
              off_reason: null,
              auto_disabled: false,
            };
        }
        return new Response(JSON.stringify(state), {
          headers: { 'Content-Type': 'application/json' },
        });
      });
  });

  afterEach(() => {
    stub.restore();
    localStorage.clear();
  });

  const mount = async (): Promise<SessionSummarySettings> => {
    const element = await fixture<SessionSummarySettings>(
      html`<session-summary-settings></session-summary-settings>`
    );
    await waitUntil(() => element.shadowRoot!.querySelector('section'));
    return element;
  };
  const find = <T extends HTMLElement>(
    element: SessionSummarySettings,
    id: string
  ) => element.shadowRoot!.querySelector<T>(`[data-testid="${id}"]`);
  const text = (element: SessionSummarySettings) =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('shows the switch, the default model and the allowlist rule', async () => {
    const element = await mount();
    expect(
      find<HTMLInputElement>(element, 'session-summary-switch')!.checked
    ).to.equal(true);
    expect(
      find<HTMLInputElement>(element, 'session-summary-model')!.value
    ).to.equal('default');
    expect(text(element)).to.contain('Account default model (Example main)');
    expect(text(element)).to.contain('whatever models an agent is allowed');
    expect(find(element, 'session-summary-off')).to.equal(null);
  });

  it('says since when and why summaries are off, and turns them on', async () => {
    state = setting(FAILED);
    const element = await mount();
    const line = find(element, 'session-summary-off')!;
    expect(line.textContent!.replace(/\s+/g, ' ')).to.match(
      /Off since .*2026.*: the summary model did not answer 5 times in a row \(bad gateway from the model host\)\. Model: Example main\./
    );
    line.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !find(element, 'session-summary-off'));
    expect(puts).to.deep.equal([{ enabled: true }]);
  });

  it('saves the chosen model and the way back to the default', async () => {
    const element = await mount();
    const select = find<HTMLInputElement>(element, 'session-summary-model')!;
    for (const value of [SMALL, 'default']) {
      select.value = value;
      select.dispatchEvent(new Event('sl-change'));
      await waitUntil(
        () => puts.at(-1)?.ai_model_id === (value === SMALL ? SMALL : null)
      );
      await waitUntil(
        () => !(element as unknown as { saving: boolean }).saving
      );
    }
    expect(puts).to.have.length(2);
  });

  it('names a deleted model and the one that writes instead', async () => {
    state = setting({
      model_state: 'deleted',
      chosen_model_name: 'Example old',
    });
    const element = await mount();
    expect(
      find(element, 'session-summary-fallback')!.textContent!.replace(
        /\s+/g,
        ' '
      )
    ).to.contain('Example old was deleted');
  });

  it('is read only for people who may not change models', async () => {
    state = setting({ ...FAILED, can_edit: false, models: [] });
    const element = await mount();
    expect(
      find<HTMLInputElement>(element, 'session-summary-switch')!.disabled
    ).to.equal(true);
    expect(find(element, 'session-summary-model')).to.equal(null);
    expect(element.shadowRoot!.querySelector('sl-button')).to.equal(null);
    expect(text(element)).to.contain('Summary model: Example main');
  });

  it('puts the switch back when the save is refused', async () => {
    const element = await mount();
    refuse = true;
    const control = find<HTMLInputElement>(element, 'session-summary-switch')!;
    control.checked = false;
    control.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => control.checked);
    expect(puts).to.deep.equal([]);
  });
});
