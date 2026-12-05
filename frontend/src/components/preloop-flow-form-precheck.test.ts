import { expect, fixture, fixtureCleanup, html } from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';

import './preloop-flow-form.ts';
import type { PreloopFlowForm } from './preloop-flow-form';
import type { FlowPrecheck } from '../utils/flow-precheck';

const precheck: FlowPrecheck = {
  version: 1,
  applies_to: ['schedule'],
  run_if: 'any',
  on_error: 'fail',
  skip_unchanged: false,
  checks: [{ id: 'main_red', type: 'default_branch_ci', state: 'failing' }],
};

describe('PreloopFlowForm pre-check section', () => {
  let sandbox: SinonSandbox;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify([])));
  });

  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  const mount = async (
    extra: Record<string, unknown> = {}
  ): Promise<PreloopFlowForm> => {
    const flow = {
      id: 'flow-1',
      name: 'Nightly sweep',
      prompt_template: 'Sweep',
      agent_type: 'codex',
      trigger_event_source: 'schedule',
      schedule_config: {
        type: 'daily',
        at: '09:00',
        timezone: 'UTC',
      },
      ...extra,
    };
    const element = await fixture<PreloopFlowForm>(
      html`<preloop-flow-form .flow=${flow}></preloop-flow-form>`
    );
    while ((element as any)._loadingReferenceData) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    await element.updateComplete;
    return element;
  };

  const submit = async (
    element: PreloopFlowForm
  ): Promise<Record<string, unknown>> => {
    const listener = sandbox.spy();
    element.addEventListener('flow-submit', listener);
    await (element as any).handleFormSubmit(new Event('submit'));
    expect(listener.callCount, 'flow-submit').to.equal(1);
    return listener.firstCall.args[0].detail.flow;
  };

  const section = (element: PreloopFlowForm) =>
    element.shadowRoot!.querySelector(
      'sl-details[data-precheck]'
    ) as HTMLElement & {
      open: boolean;
      summary: string;
    };

  const editor = (element: PreloopFlowForm) =>
    element.shadowRoot!.querySelector('flow-precheck-editor')!;

  it('shows a flow without a pre-check collapsed and saves it as before', async () => {
    const element = await mount({ precheck: null });
    expect(section(element).open).to.equal(false);
    expect(section(element).summary).to.equal('Pre-check: off');

    const payload = await submit(element);
    expect('precheck' in payload).to.equal(false);
  });

  it('opens a stored pre-check and leaves it alone when untouched', async () => {
    const element = await mount({ precheck });
    expect(section(element).open).to.equal(true);
    expect(section(element).summary).to.equal(
      'Pre-check: 1 check, run when any check matches'
    );
    const payload = await submit(element);
    expect('precheck' in payload).to.equal(false);
  });

  it('sends the edited pre-check, and null once it is removed', async () => {
    const element = await mount({ precheck });
    const edited = { ...precheck, max_skip_hours: 24, skip_unchanged: true };
    editor(element).dispatchEvent(
      new CustomEvent('precheck-change', {
        detail: { value: edited },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    expect((await submit(element)).precheck).to.deep.equal(edited);

    editor(element).dispatchEvent(
      new CustomEvent('precheck-change', {
        detail: { value: null },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    const payload = await submit(element);
    expect('precheck' in payload).to.equal(true);
    expect(payload.precheck).to.equal(null);
  });

  it('offers the section on schedule flows, and shows a stored one anywhere', async () => {
    const webhook = await mount({
      trigger_event_source: 'webhook',
      schedule_config: null,
      precheck: null,
    });
    expect(section(webhook)).to.equal(null);
    expect('precheck' in (await submit(webhook))).to.equal(false);
    fixtureCleanup();

    const stored = await mount({
      trigger_event_source: 'webhook',
      schedule_config: null,
      precheck: { ...precheck, applies_to: ['event'] },
    });
    expect(section(stored)).to.exist;
    expect(section(stored).open).to.equal(true);
  });

  it('refuses to save a pre-check the server would refuse', async () => {
    const element = await mount({ precheck });
    editor(element).dispatchEvent(
      new CustomEvent('precheck-change', {
        detail: { value: { ...precheck, checks: [] } },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    const listener = sandbox.spy();
    element.addEventListener('flow-submit', listener);
    await (element as any).handleFormSubmit(new Event('submit'));
    expect(listener.callCount).to.equal(0);
    expect((element as any).formError).to.contain('at least one check');
  });

  it('refuses out-of-range hours and counts before the server sees them', async () => {
    const element = await mount({ precheck });
    const listener = sandbox.spy();
    element.addEventListener('flow-submit', listener);
    const cases: Array<[Record<string, unknown>, string]> = [
      [{ idle_hours: 0 }, 'idle hours'],
      [{ min_count: 0 }, 'minimum count'],
      [{ max_items: 51 }, 'most items'],
      [{ since: { hours: -1 } }, 'since hours'],
    ];
    for (const [patch, message] of cases) {
      const [first, ...rest] = precheck.checks;
      editor(element).dispatchEvent(
        new CustomEvent('precheck-change', {
          detail: {
            value: { ...precheck, checks: [{ ...first, ...patch }, ...rest] },
          },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      await (element as any).handleFormSubmit(new Event('submit'));
      expect((element as any).formError, message).to.contain(message);
    }
    editor(element).dispatchEvent(
      new CustomEvent('precheck-change', {
        detail: { value: { ...precheck, max_skip_hours: 0 } },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    await (element as any).handleFormSubmit(new Event('submit'));
    expect((element as any).formError).to.contain('Run anyway after');
    expect(listener.callCount).to.equal(0);
  });
});
