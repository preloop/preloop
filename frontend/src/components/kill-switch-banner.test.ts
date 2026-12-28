/**
 * Behavior contract for the kill-switch banner (#157).
 *
 * The banner is the console's halted-state surface: while any scope of the
 * account kill switch is active it must render on every page, state which
 * traffic classes are blocked, attribute the halt, and expose the staged
 * recovery (per-scope resume + resume-all). While inactive it renders
 * nothing.
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './kill-switch-banner.ts';
import type { KillSwitchBanner } from './kill-switch-banner.ts';
import type { KillSwitchStatus } from '../types';
import { resetKillSwitchStore } from '../services/kill-switch-store';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { setNewConsoleForTest } from '../utils/console-preferences';
import { resetConfirmDialogForTests } from './confirm-dialog';

const INACTIVE: KillSwitchStatus = { active: false, scopes: [] };

const FULL_HALT: KillSwitchStatus = {
  active: true,
  scopes: [
    {
      scope: 'gateway',
      activated_by_user_id: 'user-1',
      activated_by_username: 'jdoe',
      activated_at: '2026-09-06T12:00:00Z',
      reason: 'runaway spend loop',
    },
    {
      scope: 'tools',
      activated_by_user_id: 'user-1',
      activated_by_username: 'jdoe',
      activated_at: '2026-09-06T12:00:00Z',
      reason: null,
    },
    {
      scope: 'flows',
      activated_by_user_id: 'user-1',
      activated_by_username: 'jdoe',
      activated_at: '2026-09-06T12:00:00Z',
      reason: null,
    },
  ],
};

const PARTIAL_HALT: KillSwitchStatus = {
  active: true,
  scopes: [
    {
      scope: 'flows',
      activated_by_user_id: 'user-2',
      activated_by_username: 'asmith',
      activated_at: '2026-09-06T13:30:00Z',
      reason: 'verify behavior before resuming',
    },
  ],
};

function deactivateRequests(): string[] {
  // Captured by the fetch fixture below via a closure on window.fetch calls.
  return (
    (window as unknown as { __deactivateBodies?: string[] })
      .__deactivateBodies ?? []
  );
}

describe('kill-switch-banner', () => {
  let restoreFetch: () => void;
  let el: KillSwitchBanner;

  beforeEach(async () => {
    resetKillSwitchStore();
    localStorage.setItem('accessToken', 'test-token');
    (
      window as unknown as { __deactivateBodies?: string[] }
    ).__deactivateBodies = [];
  });

  afterEach(() => {
    restoreFetch?.();
    localStorage.removeItem('accessToken');
  });

  async function mount(statusByCall: KillSwitchStatus[]): Promise<void> {
    // Each mount is a fresh page: forget the state the last one read.
    resetKillSwitchStore();
    const original = window.fetch;
    const bodies: string[] = [];
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/account/kill-switch/deactivate')) {
        bodies.push(String(init?.body ?? ''));
        return new Response(JSON.stringify(INACTIVE), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/account/kill-switch/status')) {
        return new Response(JSON.stringify(statusByCall[0] ?? INACTIVE), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return original(input, init);
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = original;
    };
    (
      window as unknown as { __deactivateBodies?: string[] }
    ).__deactivateBodies = bodies;

    el = await fixture<KillSwitchBanner>(
      html`<kill-switch-banner></kill-switch-banner>`
    );
    await waitUntil(() => (el as any).status !== null);
    await el.updateComplete;
  }

  it("takes its colours from the console theme, not the OS's", async () => {
    // The console theme is a class the reader picks on <html>; it need not
    // match prefers-color-scheme. Text that followed the OS went near-white
    // on a pale strip whenever the two disagreed.
    const cssText = (
      customElements.get('kill-switch-banner') as unknown as {
        styles: { cssText: string };
      }
    ).styles.cssText;
    expect(cssText).to.not.contain('prefers-color-scheme');
    expect(cssText).to.not.match(/#[0-9a-f]{3,6}\b/i);

    await mount([FULL_HALT]);
    el.style.setProperty('--console-body-color', 'rgb(1, 2, 3)');
    const banner = el.shadowRoot!.querySelector('.banner')!;
    expect(getComputedStyle(banner).color).to.equal('rgb(1, 2, 3)');
  });

  it('renders nothing while the account is not halted', async () => {
    await mount([INACTIVE]);
    expect(el.shadowRoot?.textContent?.trim()).to.equal('');
  });

  it('names who halted, never a generated username', async () => {
    const generated = 'member-' + 'a'.repeat(32);
    const halt = (name: string | null): KillSwitchStatus => ({
      active: true,
      scopes: [
        {
          ...PARTIAL_HALT.scopes[0],
          activated_by_username: generated,
          activated_by_display_name: name,
        },
      ],
    });
    await mount([halt('Jane Doe')]);
    expect(el.shadowRoot!.textContent).to.contain('Jane Doe');
    expect(el.shadowRoot!.textContent).to.not.contain(generated);
    restoreFetch();
    await mount([halt(null)]);
    expect(el.shadowRoot!.textContent).to.not.contain(generated);
  });

  it('announces a full halt with every blocked traffic class', async () => {
    await mount([FULL_HALT]);
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.contain('Agent requests are halted');
    expect(text).to.contain('Model requests blocked');
    expect(text).to.contain('Tool calls blocked');
    expect(text).to.contain('Flow executions blocked');
  });

  for (const iso of [
    '2026-09-06T12:30:00',
    '2026-09-06T12:30:00Z',
    '2026-09-06T14:30:00+02:00',
  ]) {
    it(`renders a valid activation timestamp for ${iso}`, async () => {
      await mount([
        {
          ...FULL_HALT,
          scopes: FULL_HALT.scopes.map((scope) => ({
            ...scope,
            activated_at: iso,
          })),
        },
      ]);
      const expected = new Date('2026-09-06T12:30:00Z').toLocaleString(
        undefined,
        { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
      );
      expect(el.shadowRoot!.textContent).to.include(expected);
    });
  }

  it('attributes the halt: who and why', async () => {
    await mount([FULL_HALT]);
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.contain('by jdoe');
    expect(text).to.contain('runaway spend loop');
  });

  it('marks the alert role so assistive tech announces it', async () => {
    await mount([FULL_HALT]);
    const banner = el.shadowRoot!.querySelector('.banner');
    expect(banner?.getAttribute('role')).to.equal('alert');
  });

  it('distinguishes a partial (staged) halt', async () => {
    await mount([PARTIAL_HALT]);
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.contain('partially halted');
    expect(text).to.contain('Flow executions blocked');
    expect(text).to.not.contain('Model requests blocked');
  });

  it('resumes a single scope from a partial halt (staged recovery)', async () => {
    await mount([PARTIAL_HALT]);
    const button = [...(el.shadowRoot?.querySelectorAll('button') || [])].find(
      (candidate) => candidate.textContent?.includes('Resume flow executions')
    );
    expect(button, 'per-scope resume button').to.exist;
    (button as HTMLElement).click();
    await el.updateComplete;

    const bodies = deactivateRequests();
    expect(bodies).to.have.length(1);
    expect(JSON.parse(bodies[0])).to.deep.equal({
      scopes: ['flows'],
      reason: 'Staged recovery from console banner',
    });
  });

  it('offers resume-all only when more than one scope is halted', async () => {
    await mount([PARTIAL_HALT]);
    expect(el.shadowRoot!.textContent?.includes('Resume all')).to.be.false;

    await mount([FULL_HALT]);
    const resumeAll = [
      ...(el.shadowRoot?.querySelectorAll('button') || []),
    ].find((candidate) => candidate.textContent?.trim() === 'Resume all');
    expect(resumeAll, 'resume-all button').to.exist;
    (resumeAll as HTMLElement).click();
    await el.updateComplete;

    const bodies = deactivateRequests();
    expect(bodies).to.have.length(1);
    expect(JSON.parse(bodies[0])).to.deep.equal({
      scopes: ['gateway', 'tools', 'flows'],
      reason: 'Staged recovery from console banner',
    });
  });

  /** Answer the status poll with `status` from now on (a 500 when null). */
  function answerPollWith(status: KillSwitchStatus | null): void {
    const previous = window.fetch;
    const restorePrevious = restoreFetch;
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/account/kill-switch/status')) {
        return status
          ? new Response(JSON.stringify(status), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            })
          : new Response(JSON.stringify({ detail: 'unavailable' }), {
              status: 500,
              headers: { 'Content-Type': 'application/json' },
            });
      }
      return previous(input, init);
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = previous;
      restorePrevious?.();
    };
  }

  it('keeps the halt banner up when a status poll fails', async () => {
    await mount([FULL_HALT]);
    answerPollWith(null);

    await (el as any).refresh();
    await el.updateComplete;

    // A transient failure is not news that the halt was lifted.
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.contain('Agent requests are halted');
    expect(text).to.contain('Model requests blocked');
    expect(text).to.contain("Couldn't refresh the halt status");

    // Only a successful read clears it.
    restoreFetch();
    await mount([FULL_HALT]);
    answerPollWith(INACTIVE);
    await (el as any).refresh();
    await el.updateComplete;
    expect(el.shadowRoot?.textContent?.trim()).to.equal('');
  });

  it('drops the stale note once a poll succeeds again', async () => {
    await mount([PARTIAL_HALT]);
    answerPollWith(null);
    await (el as any).refresh();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain(
      "Couldn't refresh the halt status"
    );

    answerPollWith(PARTIAL_HALT);
    await (el as any).refresh();
    await el.updateComplete;
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.contain('Agent requests are partially halted');
    expect(text).to.not.contain("Couldn't refresh the halt status");
  });

  it('keeps the banner up with an inline error when the lift fails', async () => {
    const original = window.fetch;
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/account/kill-switch/status')) {
        return new Response(JSON.stringify(FULL_HALT), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/account/kill-switch/deactivate')) {
        return new Response(
          JSON.stringify({
            detail: 'Insufficient permissions. Required: manage_kill_switch',
          }),
          { status: 403, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return original(input);
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = original;
    };

    el = await fixture<KillSwitchBanner>(
      html`<kill-switch-banner></kill-switch-banner>`
    );
    await waitUntil(() => el.shadowRoot?.querySelector('.banner') !== null);
    await el.updateComplete;

    const button = [...(el.shadowRoot?.querySelectorAll('button') || [])].find(
      (candidate) => candidate.textContent?.includes('Resume model requests')
    );
    (button as HTMLElement).click();
    await el.updateComplete;
    await el.updateComplete;

    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Insufficient permissions')
    );
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.include('Insufficient permissions');
    expect(text).to.include('Agent requests are halted');
  });

  describe('in the new console', () => {
    const signIn = (permissions: string[] | null) =>
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          person: 'member',
          effectivePerson: 'member',
          account: 'account',
          scope: 'account',
          accessRevision: 'one',
        }),
      });
    const buttons = () =>
      [...el.shadowRoot!.querySelectorAll('button')].map((b) =>
        b.textContent!.trim()
      );
    const press = (name: string) =>
      [...el.shadowRoot!.querySelectorAll('button')]
        .find((b) => b.textContent!.trim() === name)!
        .click();
    const dialog = async () => {
      await waitUntil(
        () =>
          document.body
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('sl-dialog[open]'),
        'no confirmation'
      );
      return document.body.querySelector('confirm-dialog')!.shadowRoot!;
    };
    const answer = (root: ShadowRoot, name: string) =>
      [...root.querySelectorAll<HTMLElement>('sl-button')]
        .find((b) => b.textContent!.trim() === name)!
        .click();

    beforeEach(() => setNewConsoleForTest(true));
    afterEach(() => {
      setNewConsoleForTest(false);
      setConsoleSession(null);
      resetConfirmDialogForTests();
    });

    it('offers no resume to a person who may not manage the stop', async () => {
      signIn(['view_agents']);
      await mount([FULL_HALT]);
      expect(el.shadowRoot!.textContent).to.contain('Emergency stop is on');
      expect(buttons()).to.deep.equal([]);
      expect(el.shadowRoot!.querySelector('a')).to.equal(null);
    });

    it('uses the words of the Emergency stop page, which has the buttons', async () => {
      signIn(['manage_kill_switch']);
      await mount([PARTIAL_HALT]);
      const said = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(said).to.contain('Emergency stop is on for some areas');
      expect(said).to.contain('Flow starts blocked');
      expect(said).not.to.match(/kill switch|flow executions/i);
      expect(buttons()).to.deep.equal(['Resume flow starts']);
      (el as any).onPage = true;
      await el.updateComplete;
      expect(buttons()).to.deep.equal([]);
      expect(el.shadowRoot!.textContent).to.contain('Flow starts blocked');
    });

    it('says what was not checked, then resumes only the stop it showed', async () => {
      signIn(['manage_kill_switch']);
      await mount([PARTIAL_HALT]);
      press('Resume flow starts');
      const root = await dialog();
      expect(root.textContent!.replace(/\s+/g, ' ')).to.contain(
        'Not checked: example requests were not compared'
      );
      expect(deactivateRequests()).to.have.length(0);
      answerPollWith(INACTIVE);
      answer(root, 'Resume');
      await waitUntil(() => el.shadowRoot!.textContent!.trim() === '');
      expect(JSON.parse(deactivateRequests()[0]!)).to.deep.include({
        scopes: ['flows'],
        expected_account_id: 'account',
        expected_activation: { flows: '2026-09-06T13:30:00Z' },
      });
    });

    it('resumes nothing when cancelled or when the stop changed meanwhile', async () => {
      signIn(['manage_kill_switch']);
      await mount([PARTIAL_HALT]);
      press('Resume flow starts');
      answer(await dialog(), 'Cancel');
      await waitUntil(
        () =>
          !document.body
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('sl-dialog[open]')
      );
      press('Resume flow starts');
      const root = await dialog();
      answerPollWith({
        active: true,
        scopes: [
          { ...PARTIAL_HALT.scopes[0]!, activated_at: '2026-09-06T15:00:00Z' },
        ],
      });
      await (el as any).refresh();
      answer(root, 'Resume');
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Review it again')
      );
      expect(deactivateRequests()).to.have.length(0);
    });
  });
});
