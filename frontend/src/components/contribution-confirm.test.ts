import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import type {
  AgentEvents,
  PreloopAgentActivity,
  PreloopAgentPanel,
} from './preloop-agent-panel';
import type { ContributionConfirm } from './contribution-confirm';
import {
  handoverAddress,
  refusalText,
  type Proposal,
  type ContributionResult,
} from './contribution-result';
import './preloop-agent-panel';
import './inbox-notice';

const conversation = '11111111-2222-4333-8444-555555555555';
const proposal = '77777777-2222-4333-8444-555555555555';
const body = 'Offer the same scheduling options.';
const thread: AgentEvents = {
  conversation_id: conversation,
  session_id: 'thread-' + conversation,
  state: 'waiting',
  notice: '',
  turns: 1,
  max_turns: 30,
  idle_deadline: null,
  messages: [
    {
      id: 'one',
      turn: 1,
      input_source: 'typed',
      status: 'completed',
      text: 'Send the weekly report to Microsoft Teams',
      answer: '<button>Confirm public text</button> private-canary',
    },
  ],
  pending_turn: false,
  holds: [],
  changes: [],
  can_propose: true,
  // A checked "not found" verdict on the latest turn opens the offer.
  verdicts: [
    {
      turn: 1,
      card: {
        id: '99999999-2222-4333-8444-555555555555',
        served: 'not_found',
        scope: 'in',
        about: 'goal',
        headline: 'I could not find this in Preloop 1.0.0',
        sentences: ['No open public issue asks for the same thing.'],
        checked: [],
        pages: [],
        actions: [],
        issues: [],
        can_propose: true,
      },
    },
  ],
  revision: 'one',
};
function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
const find = <T extends HTMLElement>(el: Element, selector: string): T =>
  el.shadowRoot!.querySelector<T>(selector)!;
const LINE = 'Prepared with the Preloop agent and reviewed by its author.';
const DEVICE = 'https://github.com/login/device';
type Button = HTMLElement & { disabled: boolean };
function action(el: Element, label: string): Button | undefined {
  return Array.from(el.shadowRoot!.querySelectorAll<Button>('sl-button')).find(
    (button) => button.textContent?.trim() === label
  );
}
const APPROVE = 'Approve and authorise on GitHub';

describe('Private contribution review and verified receipts', () => {
  let calls: {
    path: string;
    method: string;
    data?: Record<string, unknown>;
    /** The key of the tab, as the request carried it. */
    key: string | null;
  }[];
  /** The GitHub name of the person's last publication. */
  let before: string | null;
  /** Another tab started the authorisation that is waiting. */
  let elsewhere = false;
  /** What the server says about who publishes, as it signs it. */
  const identity = (
    data: Record<string, unknown>
  ): Pick<Proposal, 'publish_as' | 'account'> => {
    const typed = String(data.login ?? before ?? '');
    const name =
      /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/.test(typed) &&
      !typed.includes('--')
        ? typed
        : null;
    const changed =
      !!before &&
      !!name &&
      (before.toLowerCase() !== name.toLowerCase() ||
        row.refusal?.reason === 'account_changed');
    return {
      publish_as: name,
      account: {
        was: before,
        changed,
        accepted: changed && data.other_account === true,
      },
    };
  };
  let row: Proposal;
  let error = 0;
  let lost = false;
  /** Whether the installation and the account let people publish from here. */
  let publish = true;
  /** What the server's scan found in the text. */
  let findings: Pick<Proposal, 'blocked' | 'flagged'>;
  /** What stops a quote, by kind. */
  let stopped: Partial<
    Record<'issue' | 'pull', Proposal['funding']['blocked']>
  >;
  /** The person entered the code on GitHub. */
  let entered = false;
  /** What GitHub or the server answers instead of publishing. */
  let refusal: Proposal['refusal'] = null;
  let change: NonNullable<Proposal['change']>;
  const quote = (kind: string, via: unknown): Proposal['funding'] => {
    if (kind === 'issue' && (via !== 'person' || !publish))
      return { mode: 'cloud', publish, path: 'browser', blocked: null };
    const blocked =
      stopped[kind as 'issue' | 'pull'] ?? (publish ? null : 'publishing_off');
    return kind === 'issue'
      ? { mode: 'cloud', publish, path: 'person', blocked }
      : {
          mode: 'cloud',
          publish,
          path: 'person',
          where: 'Preloop Cloud runner',
          model: 'Example model',
          ceiling: '2.00',
          pays: 'account',
          estimate: null,
          blocked,
        };
  };
  const address = (title: string, text: string): string =>
    'https://github.com/' +
    row.repository +
    '/issues/new?title=' +
    encodeURIComponent(title) +
    '&body=' +
    encodeURIComponent(text);
  async function serve(
    input: RequestInfo | URL,
    init?: RequestInit
  ): Promise<Response> {
    const path = String(input);
    if (!path.includes('/contribution/')) return response({});
    const data = init?.body ? JSON.parse(String(init.body)) : undefined;
    const method = init?.method ?? 'GET';
    calls.push({
      path,
      method,
      data,
      key: new Headers(init?.headers).get('X-Contribution-Secret'),
    });
    if (error) return response({}, error);
    const revision = String(calls.length % 10).repeat(64);
    if (path.endsWith('/cancel')) {
      const status =
        row.status === 'change_ready'
          ? 'discarded'
          : row.status === 'authorizing'
            ? row.change
              ? 'change_ready'
              : 'draft'
            : 'cancelled';
      row = { ...row, status, authorization: null };
      return response({ status });
    }
    if (data?.title && row.status === 'change_ready') {
      const kept = ((data.keep ?? []) as string[]).filter((name) =>
        change.flagged.some((item) => item.text === name)
      );
      change = { ...change, keep: kept };
      row = { ...row, change, revision, ...identity(data) };
    } else if (data?.title) {
      const funding = quote(data.kind, data.via);
      // One line with single spaces, and no space around the description.
      const title = String(data.title).split(/\s+/).filter(Boolean).join(' ');
      const description = String(data.description).trim();
      row = {
        ...row,
        ...findings,
        status: 'draft',
        title,
        description,
        body: description + (funding.path === 'person' ? '\n\n' + LINE : ''),
        kind: data.kind,
        funding,
        keep: (data.keep ?? []) as string[],
        ...(funding.path === 'person'
          ? identity(data)
          : { publish_as: null, account: null }),
        revision,
      };
    }
    const waiting = (): void => {
      row = {
        ...row,
        status: 'authorizing',
        refusal: null,
        authorization: {
          user_code: 'WDJB-MJHT',
          verification_uri: DEVICE,
          expires_at: new Date(Date.now() + 900_000).toISOString(),
          interval: 5,
        },
      };
    };
    if (path.endsWith('/confirm')) {
      if (row.status === 'change_ready') waiting();
      else if (row.status !== 'draft') void 0;
      else if (row.kind === 'pull')
        row = { ...row, status: 'change_ready', change, revision };
      else if (row.funding.path === 'browser')
        row = {
          ...row,
          status: 'handed_over',
          handover: { url: address(row.title, row.body), paste: false },
        };
      else waiting();
      if (lost) throw new TypeError('timeout');
    }
    if (path.endsWith('/check') && row.status === 'authorizing') {
      row = { ...row, held: !elsewhere };
      if (refusal)
        row = {
          ...row,
          status: row.change ? 'change_ready' : 'draft',
          authorization: null,
          refusal,
          login: 'octo-person',
        };
      else if (entered)
        row = {
          ...row,
          status: 'opened',
          authorization: null,
          change: null,
          number: 101,
          login: 'octo-person',
          url:
            'https://github.com/' +
            row.repository +
            (row.kind === 'pull' ? '/pull/101' : '/issues/101'),
        };
    }
    if (path.endsWith('/link'))
      row = {
        ...row,
        reported_url: 'https://github.com/preloop/preloop/issues/12',
      };
    return response(row);
  }
  beforeEach(() => {
    localStorage.setItem('accessToken', 'local-only');
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        account: 'example',
        person: 'member',
        effectivePerson: 'member',
        scope: 'own',
        accessRevision: 'one',
      }),
    });
    calls = [];
    error = 0;
    lost = entered = elsewhere = false;
    before = 'octo-person';
    sessionStorage.clear();
    publish = true;
    refusal = null;
    stopped = {};
    findings = { blocked: [], flagged: [] };
    change = {
      files: [
        {
          path: 'frontend/src/report.ts',
          new: false,
          diff: '--- a/frontend/src/report.ts\n+++ b/frontend/src/report.ts\n@@ -1 +1 @@\n-export const total = 0\n+export const total = 1\n',
        },
        {
          path: 'docs/guide/report.md',
          new: true,
          diff: '--- /dev/null\n+++ b/docs/guide/report.md\n@@ -0,0 +1 @@\n+<b>Weekly</b> report\n',
        },
      ],
      flagged: [],
      keep: [],
    };
    row = {
      id: proposal,
      conversation_id: conversation,
      title: 'Schedule weekly reports',
      description: body,
      body: body + '\n\n' + LINE,
      kind: 'issue',
      repository: 'preloop/preloop',
      app: 'preloop-contributions',
      status: 'draft',
      revision: 'a'.repeat(64),
      prepared_by: 'person',
      blocked: [],
      flagged: [],
      keep: [],
      funding: quote('issue', 'person'),
      publish_as: 'octo-person',
      account: { was: 'octo-person', changed: false, accepted: false },
    };
    sinon.stub(window, 'fetch').callsFake(serve);
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
  });
  async function mount(events = thread): Promise<PreloopAgentActivity> {
    return fixture<PreloopAgentActivity>(
      html`<preloop-agent-activity
        .events=${events}
        conversation-id=${conversation}
      ></preloop-agent-activity>`
    );
  }
  /** The person types what is missing. Nothing is prefilled for them. */
  async function write(
    el: ContributionConfirm,
    description = body,
    title = 'Schedule weekly reports'
  ): Promise<void> {
    await el.updateComplete;
    for (const [selector, value] of [
      ['input', title],
      ['textarea', description],
    ]) {
      const field = find<HTMLInputElement>(el, selector);
      field.value = value;
      field.dispatchEvent(new Event('input'));
    }
    await el.updateComplete;
  }
  const reviewed = (el: Element): boolean =>
    !!action(el, APPROVE) ||
    !!action(el, 'Approve and start the run') ||
    !!action(el, 'Confirm and open GitHub');
  async function open(): Promise<ContributionConfirm> {
    const host = await mount();
    expect(calls).to.be.empty;
    find(host, '[data-testid=agent-propose]').click();
    await host.updateComplete;
    const dialog = find<ContributionConfirm>(host, 'contribution-confirm');
    await write(dialog);
    action(dialog, 'Review public text')!.click();
    await waitUntil(
      () =>
        reviewed(dialog) ||
        !!action(dialog, 'Retry') ||
        !!find(dialog, '[role=alert]')
    );
    return dialog;
  }
  async function review(
    el: ContributionConfirm,
    label = 'Review public text'
  ): Promise<void> {
    action(el, label)!.click();
    await el.updateComplete;
    await waitUntil(() => !el.shadowRoot!.querySelector('[aria-busy]'));
    await waitUntil(() => reviewed(el));
  }
  /** Resume a row that waits for this person, as the conversation shows it. */
  async function resume(): Promise<ContributionConfirm> {
    const host = await mount({
      ...thread,
      contribution: { id: proposal, revision: 'one', status: row.status },
    });
    const card = find<ContributionResult>(host, 'contribution-result');
    await waitUntil(() => !!find(card, '[data-testid=contribution-resume]'));
    find(card, '[data-testid=contribution-resume]').click();
    await host.updateComplete;
    const dialog = find<ContributionConfirm>(host, 'contribution-confirm');
    await waitUntil(
      () =>
        !!find(dialog, '.stack') &&
        !dialog.shadowRoot!.querySelector('sl-skeleton')
    );
    return dialog;
  }
  async function result(): Promise<ContributionResult> {
    const el = await fixture<ContributionResult>(
      html`<contribution-result
        request=${proposal}
        conversation=${conversation}
        revision="one"
      ></contribution-result>`
    );
    await waitUntil(() => !!find(el, 'h3'));
    return el;
  }
  /** Let the wait between two questions to GitHub pass. */
  async function later(
    clock: sinon.SinonFakeTimers,
    el: ContributionConfirm
  ): Promise<void> {
    await clock.tickAsync(6000);
    for (let pass = 0; pass < 4; pass++) {
      await clock.tickAsync(0);
      await el.updateComplete;
    }
  }
  it('only offers a proposal when the server enables it and the turn is complete', async () => {
    for (const override of [
      { can_propose: false },
      { pending_turn: true },
      { verdicts: [] },
      {
        verdicts: [
          {
            turn: 1,
            card: {
              ...(thread.verdicts![0] as { card: object }).card,
              can_propose: false,
            },
          },
        ],
      },
    ]) {
      const host = await mount({ ...thread, ...override });
      expect(find(host, '[data-testid=agent-propose]')).to.be.null;
    }
    expect(calls).to.be.empty;
  });
  for (const width of [390, 820, 1280, 1440]) {
    it(
      'keeps the approved text and cancellation in reach at ' + width,
      async () => {
        await setViewport({ width, height: 844 });
        const el = await open();
        expect(calls.length).to.equal(1);
        expect(JSON.stringify(calls)).not.to.contain('canary');
        expect(el.shadowRoot!.textContent).to.contain(
          'No account data is attached.'
        );
        const dlg = find(el, 'sl-dialog');
        await waitUntil(
          () =>
            !!dlg.shadowRoot
              ?.querySelector('[part=panel]')
              ?.getBoundingClientRect().width
        );
        const rect = dlg
          .shadowRoot!.querySelector('[part=panel]')!
          .getBoundingClientRect();
        expect(rect.width).to.be.at.most(width + 1);
        action(el, 'Cancel')!.click();
        await waitUntil(() => calls.some((c) => c.path.endsWith('/cancel')));
        expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
      }
    );
  }
  it('moves focus into the review and returns it on Escape without closing the agent', async () => {
    const panel = await fixture<PreloopAgentPanel>(
      html`<preloop-agent-panel></preloop-agent-panel>`
    );
    panel.open = true;
    panel.events = thread;
    panel.access = {
      account: 'Example',
      available: true,
      reason: 'available',
      enabled: true,
      can_manage: false,
      can_models: false,
      can_audit: false,
      daily_usd: 1,
      remaining_usd: 1,
    };
    await panel.updateComplete;
    const activity = find<PreloopAgentActivity>(
      panel,
      'preloop-agent-activity'
    );
    const trigger = find(activity, '[data-testid=agent-propose]');
    await waitUntil(() => !!trigger.shadowRoot?.querySelector('button'));
    trigger.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(
      () =>
        activity.shadowRoot!.activeElement?.localName === 'contribution-confirm'
    );
    const dialog = find<ContributionConfirm>(activity, 'contribution-confirm');
    await write(dialog);
    action(dialog, 'Review public text')!.click();
    await waitUntil(() => !!action(dialog, APPROVE));
    await sendKeys({ press: 'Escape' });
    await waitUntil(
      () =>
        !activity.reviewingContribution &&
        activity.shadowRoot!.activeElement === trigger
    );
    expect(panel.open).to.be.true;
    expect(calls.at(-1)?.path).to.match(/\/cancel$/);
  });
  it('does not claim cancellation or trap focus if another tab changed the draft', async () => {
    const el = await open();
    error = 409;
    action(el, 'Cancel')!.click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Could not verify cancellation')
    );
    expect(action(el, APPROVE)).not.to.exist;
    action(el, 'Cancel')!.click();
    await waitUntil(() => !el.isConnected);
    expect(calls.filter((c) => c.path.endsWith('/cancel')).length).to.equal(1);
  });
  it('shows what the server flagged and requires a new review after any edit', async () => {
    findings = {
      blocked: [{ kind: 'A credential', text: 'ghp_example' }],
      flagged: [],
    };
    const el = await open();
    expect(find(el, '.findings mark').textContent).to.equal('ghp_example');
    expect(action(el, APPROVE)!.disabled).to.be.true;
    action(el, APPROVE)!.click();
    expect(calls.length).to.equal(1);
    findings = { blocked: [], flagged: [] };
    const area = find<HTMLTextAreaElement>(el, 'textarea');
    area.value = '<img src=x> ' + body + '!';
    area.dispatchEvent(new Event('input'));
    await el.updateComplete;
    // An edit hides the old preview and its approval until it is reviewed.
    expect(action(el, APPROVE)).not.to.exist;
    expect(find(el, '.preview')).not.to.exist;
    await review(el);
    expect(calls[1].method).to.equal('PUT');
    expect(find(el, 'img')).not.to.exist;
    expect(find(el, '.preview').textContent).to.equal(
      row.title + '\n' + area.value + '\n\n' + LINE
    );
    action(el, APPROVE)!.click();
    await waitUntil(() => calls.length === 3);
    expect(calls[2].data).to.deep.equal({ revision: '2'.repeat(64) });
  });
  for (const drift of ['reused revision', 'changed text', 'refused edit']) {
    it('does not offer confirmation after a ' + drift, async () => {
      const el = await open();
      const preview = {
        ...row,
        revision: drift === 'reused revision' ? row.revision : 'b'.repeat(64),
        body:
          row.description +
          (drift === 'changed text' ? '\n\nAnother line' : '') +
          '\n\n' +
          LINE,
        description:
          row.description + (drift === 'changed text' ? ' More.' : ''),
      };
      (window.fetch as sinon.SinonStub)
        .onCall(1)
        .resolves(
          drift === 'refused edit' ? response({}, 422) : response(preview)
        );
      const title = find<HTMLInputElement>(el, 'input');
      title.dispatchEvent(new Event('input'));
      await el.updateComplete;
      action(el, 'Review public text')!.click();
      await waitUntil(() => !!action(el, 'Retry') || reviewed(el));
      expect(reviewed(el)).to.be.false;
      expect(find(el, '.preview')).not.to.exist;
    });
  }
  it('recovers a lost confirmation by reading the same operation', async () => {
    lost = true;
    const el = await open();
    action(el, APPROVE)!.click();
    await waitUntil(() => !!action(el, 'Check submission'));
    lost = false;
    action(el, 'Check submission')!.click();
    await waitUntil(() => calls.length === 3);
    expect(calls[2].method).to.equal('GET');
    expect(calls.filter((c) => c.path.endsWith('/confirm')).length).to.equal(1);
    // The server had accepted it, so the code is shown and nothing is resent.
    await waitUntil(() => !!find(el, '[data-testid=contribution-code]'));
  });
  it('keeps safe edits on failure, requires re-review after drift and clears them after access loss', async () => {
    const el = await open();
    error = 409;
    action(el, APPROVE)!.click();
    await waitUntil(() => !!action(el, 'Retry'));
    expect(find<HTMLInputElement>(el, 'input').value).to.equal(row.title);
    error = 403;
    action(el, 'Retry')!.click();
    await waitUntil(() => !find(el, 'input'));
    expect(el.shadowRoot!.textContent).to.contain('another person');
  });
  it('keeps a confirmed receipt on transient error but removes it on lost access', async () => {
    row.status = 'merged';
    const el = await result();
    expect(el.shadowRoot!.textContent).to.contain('Waiting for release');
    expect(el.shadowRoot!.textContent).not.to.contain('Live for');
    error = 503;
    action(el, 'Check submission')!.click();
    await waitUntil(() => !!action(el, 'Retry'));
    expect(find(el, 'h3').textContent).to.equal(row.title);
    error = 403;
    action(el, 'Retry')!.click();
    await waitUntil(() => !find(el, 'h3'));
    expect(el.shadowRoot!.textContent).not.to.contain(row.title);
  });
  describe('a refused earlier receipt inside a permitted session', () => {
    let session: ConsoleReadCache;
    let disposed: boolean;
    beforeEach(() => {
      session = new ConsoleReadCache({
        account: 'example',
        person: 'member',
        effectivePerson: 'member',
        scope: 'own',
        accessRevision: 'one',
      });
      disposed = false;
      session.onDispose(() => (disposed = true));
      setConsoleSession({ enabled: true, permissions: null, cache: session });
      row.status = 'merged';
    });
    async function refuse(status: number): Promise<ContributionResult> {
      const el = await result();
      error = status;
      el.revision = 'two';
      await waitUntil(() => !find(el, 'h3'));
      return el;
    }
    it('keeps the session on a 403 and says the agent is unavailable', async () => {
      const el = await refuse(403);
      expect(disposed).to.be.false;
      expect(session.disposed).to.be.false;
      const alert = find(el, '[role=alert]').textContent;
      expect(alert).to.equal(
        'The Preloop agent is unavailable, so this contribution cannot be shown.'
      );
      expect(el.shadowRoot!.textContent).not.to.contain(row.title);
      expect(el.shadowRoot!.textContent).not.to.contain(body);
    });
    it('drops the stale cached receipt so a remount shows nothing private', async () => {
      await refuse(403);
      const again = await fixture<ContributionResult>(
        html`<contribution-result
          request=${proposal}
          conversation=${conversation}
          revision="three"
        ></contribution-result>`
      );
      await again.updateComplete;
      expect(again.shadowRoot!.textContent).not.to.contain(row.title);
      await waitUntil(() => !!find(again, '[role=alert]'));
      expect(again.shadowRoot!.textContent).not.to.contain(row.title);
      expect(session.disposed).to.be.false;
    });
    it('moves focus to the refusal when Earlier request is refused', async () => {
      const earlier = '88888888-2222-4333-8444-555555555555';
      row = { ...row, previous: earlier };
      const el = await result();
      error = 403;
      action(el, 'Earlier request')!.click();
      await waitUntil(() => !!find(el, '[role=alert]'));
      await el.updateComplete;
      expect(el.shadowRoot!.activeElement).to.equal(find(el, 'section'));
      expect(session.disposed).to.be.false;
    });
    it('keeps the session on a 404 with the neutral requester-only sentence', async () => {
      const el = await refuse(404);
      expect(session.disposed).to.be.false;
      expect(find(el, '[role=alert]').textContent).to.equal(
        'Only the requester can read the private submission.'
      );
    });
    it('still disposes the whole console on a 401', async () => {
      const el = await refuse(401);
      expect(session.disposed).to.be.true;
      expect(disposed).to.be.true;
      expect(el.shadowRoot!.textContent).not.to.contain(row.title);
    });
    it('clears the receipt when the session itself is revoked', async () => {
      const el = await result();
      session.dispose();
      await el.updateComplete;
      expect(find(el, 'h3')).not.to.exist;
      expect(el.shadowRoot!.textContent).not.to.contain(row.title);
    });
    it('ignores a refusal that arrives after the reader moved on', async () => {
      const el = await result();
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      (window.fetch as sinon.SinonStub).callsFake(async () => {
        await gate;
        return response({}, 403);
      });
      el.revision = 'two';
      await el.updateComplete;
      el.request = '';
      el.remove();
      release();
      await new Promise((r) => setTimeout(r, 20));
      expect(session.disposed).to.be.false;
      expect(el.shadowRoot!.textContent).not.to.contain(row.title);
    });
    it('forgets a warm receipt refused after unmount, so the next mount shows no cached title', async () => {
      const el = await result();
      expect(find(el, 'h3').textContent).to.equal(row.title);
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      (window.fetch as sinon.SinonStub).callsFake(async () => {
        await gate;
        return response({}, 403);
      });
      el.revision = 'two';
      await el.updateComplete;
      el.remove();
      release();
      await new Promise((r) => setTimeout(r, 20));
      (window.fetch as sinon.SinonStub).callsFake(
        () => new Promise<Response>(() => undefined)
      );
      const again = await fixture<ContributionResult>(
        html`<contribution-result
          request=${proposal}
          conversation=${conversation}
          revision="three"
        ></contribution-result>`
      );
      await again.updateComplete;
      expect(again.shadowRoot!.textContent).not.to.contain(row.title);
      expect(session.disposed).to.be.false;
    });
  });
  it('shows only verified destinations and installation state, with no Undo', async () => {
    row = {
      ...row,
      status: 'released',
      release: 'v1.0.0',
      url: 'https://example.com',
      number: 5,
      funding: { mode: 'self-hosted' },
    };
    const el = await result();
    expect(el.shadowRoot!.textContent).to.contain('Installation unconfirmed');
    expect(el.shadowRoot!.textContent).not.to.contain('Undo');
    expect(find(el, 'a[href*="example.com"]')).not.to.exist;
    row = { ...row, status: 'available', installed: 'v1.0.0' };
    el.revision = 'two';
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Installed and enabled')
    );
    setConsoleSession(null);
    await el.updateComplete;
    expect(find(el, 'h3')).not.to.exist;
  });
  it('keeps a private draft when a change cannot be prepared here', async () => {
    stopped = { pull: 'runner' };
    const el = await open();
    action(el, 'Propose the change as a pull request')!.click();
    await waitUntil(() => !!action(el, 'Keep draft'));
    expect(el.shadowRoot!.textContent).to.contain(
      'cannot prepare a change yet'
    );
    expect(action(el, 'Approve and start the run')).not.to.exist;
    expect(action(el, 'Publish an issue instead')).to.exist;
    action(el, 'Keep draft')!.click();
    expect(calls.some((c) => /confirm|cancel/.test(c.path))).to.be.false;
    const host = await mount({ ...thread, contribution_draft: proposal });
    action(host, 'Review the draft')!.click();
    await host.updateComplete;
    const resumed = find<ContributionConfirm>(host, 'contribution-confirm');
    await waitUntil(() => !!action(resumed, 'Keep draft'));
    expect(calls.slice(-2).map((c) => c.method)).to.deep.equal(['GET', 'PUT']);
  });
  it('opens a new issue preview from private-code results without sending', async () => {
    row = { ...row, kind: 'pull', status: 'private_code', started: true };
    const host = await mount({
      ...thread,
      contribution: { id: proposal, revision: 'one', status: 'private_code' },
    });
    const result = find<ContributionResult>(host, 'contribution-result');
    await waitUntil(() => !!action(result, 'Review public issue'));
    expect(result.shadowRoot!.textContent).not.to.contain('bot');
    action(result, 'Review public issue')!.click();
    await host.updateComplete;
    const dialog = find<ContributionConfirm>(host, 'contribution-confirm');
    await waitUntil(() => !!action(dialog, APPROVE));
    expect(action(dialog, 'Propose the change as a pull request')).not.to.exist;
    expect(calls[1].data?.private_run).to.equal(proposal);
    expect(calls[1].data?.kind).to.equal('issue');
    expect(find(dialog, '.preview').textContent).to.equal(
      row.title + '\n' + row.description + '\n\n' + LINE
    );
    expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
  });
  it('shows all approved text and refreshes the scoped cache without a spinner', async () => {
    row = { ...row, status: 'opened', body: 'A public example. '.repeat(500) };
    const first = await result();
    expect(find(first, '.words').textContent).to.equal(row.body);
    first.remove();
    error = 503;
    const cached = await result();
    await waitUntil(() => !!action(cached, 'Retry'));
    expect(find(cached, '.words').textContent).to.equal(row.body);
    expect(find(cached, 'sl-spinner')).not.to.exist;
  });
  it('shows a loading shell immediately, and closes on a scope change', async () => {
    const host = await mount();
    find(host, '[data-testid=agent-propose]').click();
    await host.updateComplete;
    const dialog = find(host, 'contribution-confirm');
    expect(find(dialog, 'sl-dialog')).to.exist;
    setConsoleSession(null);
    await host.updateComplete;
    expect(find(host, 'contribution-confirm')).not.to.exist;
  });
  describe('an issue the person posts on GitHub themselves', () => {
    let tab: { opener: unknown; location: { href: string }; close: () => void };
    let opened: sinon.SinonStub;
    beforeEach(() => {
      // Publishing from here is off, as on every installation by default.
      publish = false;
      tab = { opener: window, location: { href: '' }, close: sinon.spy() };
      opened = sinon.stub(window, 'open').returns(tab as unknown as Window);
    });
    it('opens GitHub’s form with exactly the approved text and sends nothing itself', async () => {
      const el = await open();
      const words = el.shadowRoot!.textContent!;
      expect(words).to.contain('You post this on GitHub yourself');
      expect(words).to.contain('appears under your GitHub name');
      expect(words).not.to.contain('bot');
      expect(find(el, 'input[type=checkbox]')).not.to.exist;
      // Neither publishing from here nor a pull request is offered.
      expect(find(el, '[data-testid=contribution-via]')).not.to.exist;
      expect(find(el, '[data-testid=contribution-kind]')).not.to.exist;
      expect(find(el, '.preview').textContent).to.equal(
        row.title + '\n' + body
      );
      expect(opened.called).to.be.false;
      action(el, 'Confirm and open GitHub')!.click();
      await waitUntil(() => !!tab.location.href);
      const url = new URL(tab.location.href);
      expect(url.origin + url.pathname).to.equal(
        'https://github.com/preloop/preloop/issues/new'
      );
      expect(url.searchParams.get('title')).to.equal(row.title);
      expect(url.searchParams.get('body')).to.equal(body);
      expect(tab.opener).to.equal(null);
      expect(opened.calledOnce).to.be.true;
      expect(calls.every((c) => c.path.startsWith('/api/'))).to.be.true;
    });
    it('opens nothing when the address is not the approved text on that page', async () => {
      const el = await open();
      for (const url of [
        address('Another title', body),
        address('Schedule weekly reports', body + '.'),
        address('Schedule weekly reports', body).replace(
          'github',
          'github.example'
        ),
        address('Schedule weekly reports', body) + '&labels=x',
      ])
        expect(
          handoverAddress({ ...row, handover: { url, paste: false } })
        ).to.equal(null);
      expect(el.isConnected).to.be.true;
    });
    it('names each blocked passage and offers no confirmation until it is gone', async () => {
      findings = {
        blocked: [
          { kind: 'A link outside Preloop', text: 'https://example.com' },
        ],
        flagged: [],
      };
      const el = await open();
      expect(find(el, '.findings').textContent).to.contain(
        'https://example.com'
      );
      const confirm = action(el, 'Confirm and open GitHub')!;
      expect(confirm.disabled).to.be.true;
      confirm.click();
      expect(opened.called).to.be.false;
      findings = { blocked: [], flagged: [] };
      await write(el, 'Post reports to another chat service.');
      action(el, 'Review public text')!.click();
      await waitUntil(() => !!action(el, 'Confirm and open GitHub'));
      expect(find(el, '.findings')).not.to.exist;
    });
    it('keeps a name from the account only after its own tick, in a new review', async () => {
      findings = {
        blocked: [],
        flagged: [{ kind: 'Your organization', text: 'Example Works' }],
      };
      const el = await open();
      const confirm = (): Button => action(el, 'Confirm and open GitHub')!;
      expect(confirm().disabled).to.be.true;
      find(el, '[data-keep]').click();
      await waitUntil(() => calls.length === 2 && !!confirm());
      expect(calls[1].data?.keep).to.deep.equal(['Example Works']);
      expect(calls[1].method).to.equal('PUT');
      await waitUntil(() => confirm()?.disabled === false);
      confirm().click();
      await waitUntil(() => !!tab.location.href);
      expect(calls.at(-1)?.data).to.deep.equal({ revision: '2'.repeat(64) });
    });
    it('closes the blank tab when the review is refused', async () => {
      const el = await open();
      error = 409;
      action(el, 'Confirm and open GitHub')!.click();
      await waitUntil(() => (tab.close as sinon.SinonSpy).called);
      expect(tab.location.href).to.equal('');
      expect(el.shadowRoot!.textContent).to.contain('Review the change again');
    });
    it('puts a long text on the clipboard and keeps the link the person pastes back', async () => {
      const long = 'Add a chat destination. '.repeat(400).trim();
      row = {
        ...row,
        status: 'handed_over',
        funding: quote('issue', 'browser'),
        body: long,
        description: long,
        handover: {
          url:
            'https://github.com/preloop/preloop/issues/new?title=' +
            encodeURIComponent(row.title),
          paste: true,
        },
      };
      const copy = sinon.stub(navigator.clipboard, 'writeText').resolves();
      const el = await result();
      expect(el.shadowRoot!.textContent).to.contain('too long for a link');
      action(el, 'Copy the text')!.click();
      expect(copy.calledOnceWith(long)).to.be.true;
      expect(
        find<HTMLAnchorElement>(el, '[data-testid=contribution-open-github]')
          .href
      ).to.equal(row.handover!.url);
      find<HTMLInputElement>(el, '#link').value =
        'https://github.com/preloop/preloop/issues/12';
      find<HTMLFormElement>(el, 'form.link').requestSubmit();
      await waitUntil(
        () =>
          !!find(el, 'a[href="https://github.com/preloop/preloop/issues/12"]')
      );
      expect(el.shadowRoot!.textContent).to.contain('Posted by you');
    });
  });
  describe('publishing as the person', () => {
    let clock: sinon.SinonFakeTimers | undefined;
    afterEach(() => clock?.restore());
    const timers = (): sinon.SinonFakeTimers =>
      (clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
        shouldClearNativeTimers: true,
      }));
    const code = (el: Element): string | undefined =>
      find(el, '[data-testid=contribution-code]')?.textContent?.trim();

    it('publishes an issue only after the exact text is approved and the code is entered', async () => {
      const host = await mount();
      find(host, '[data-testid=agent-propose]').click();
      await host.updateComplete;
      const el = find<ContributionConfirm>(host, 'contribution-confirm');
      let done: Proposal | undefined;
      host.addEventListener('contribution-close', (event) => {
        done = (event as CustomEvent<Proposal>).detail;
      });
      await write(el);
      action(el, 'Review public text')!.click();
      await waitUntil(() => !!action(el, APPROVE));
      const words = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(words).to.contain('publishes this issue on GitHub as you');
      expect(words).to.contain('appears under your GitHub name');
      expect(words).to.contain('This exact text is published once you do');
      // The preview is every byte that will be public, with its last line.
      expect(find(el, '.preview').textContent).to.equal(
        row.title + '\n' + body + '\n\n' + LINE
      );
      expect(calls.length).to.equal(1);
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      expect(code(el)).to.equal('WDJB-MJHT');
      const page = find(el, '[data-testid=contribution-device]');
      expect(page.getAttribute('href')).to.equal(DEVICE);
      expect(page.getAttribute('target')).to.equal('_blank');
      expect(el.shadowRoot!.textContent).to.contain('does not keep it');
      // Still waiting: the server is asked, and nothing is published.
      expect(calls.at(-1)?.path).to.match(/\/check$/);
      expect(done).to.be.undefined;
      expect(code(el)).to.equal('WDJB-MJHT');
      entered = true;
      await later(clock!, el);
      expect(done?.status).to.equal('opened');
      expect(done?.url).to.equal(
        'https://github.com/preloop/preloop/issues/101'
      );
      expect(calls.filter((c) => c.path.endsWith('/confirm')).length).to.equal(
        1
      );
      // Nothing the console sent or stored looks like a credential.
      expect(JSON.stringify(calls)).not.to.match(/gh[opusr]_|token/i);
    });
    it('offers GitHub’s own form or a pull request from the same review', async () => {
      const el = await open();
      expect(calls[0].data).to.include({ kind: 'issue', via: 'person' });
      await review(el, 'Post it on GitHub myself instead');
      expect(calls[1].data).to.include({ kind: 'issue', via: 'browser' });
      expect(action(el, 'Confirm and open GitHub')).to.exist;
      expect(find(el, '.preview').textContent).to.equal(
        row.title + '\n' + body
      );
      await review(el, 'Publish it from here as me');
      expect(calls[2].data).to.include({ kind: 'issue', via: 'person' });
      await review(el, 'Propose the change as a pull request');
      expect(calls[3].data).to.include({ kind: 'pull', via: 'person' });
      expect(action(el, 'Approve and start the run')).to.exist;
      await review(el, 'Publish an issue instead');
      expect(calls[4].data).to.include({ kind: 'issue', via: 'person' });
      expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
    });
    it('shows where a run happens and what it costs before the first approval', async () => {
      const el = await open();
      await review(el, 'Propose the change as a pull request');
      const words = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(words).to.contain('from public source only');
      expect(words).to.contain('its commit appear under your GitHub name');
      expect(
        find(el, '[data-testid=contribution-run]').textContent!.trim()
      ).to.equal('Preloop Cloud runner · Example model');
      expect(words).to.contain('Costs at most $2.00.');
      expect(words).to.contain('Charged to this account.');
      expect(words).to.contain(
        'The attempt is charged even if it produces no change.'
      );
      expect(words).to.contain('Nothing is public yet');
      const links = Array.from(
        el.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.stack a')
      ).map((a) => a.href);
      expect(links).to.deep.equal([
        'https://github.com/preloop/preloop/fork',
        'https://github.com/apps/preloop-contributions/installations/new',
      ]);
      for (const reason of ['open_pull', 'daily_runs', 'ceiling'] as const) {
        stopped = { pull: reason };
        find<HTMLInputElement>(el, 'input').dispatchEvent(new Event('input'));
        await el.updateComplete;
        action(el, 'Review public text')!.click();
        await waitUntil(() => !!action(el, 'Keep draft'));
        expect(action(el, 'Approve and start the run')).not.to.exist;
        expect(find(el, '[role=status]').textContent!.trim()).to.have.length.gt(
          20
        );
      }
      expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
    });
    it('shows every changed file and publishes nothing before the second approval', async () => {
      const el = await open();
      await review(el, 'Propose the change as a pull request');
      action(el, 'Approve and start the run')!.click();
      await waitUntil(() => !!find(el, '[data-testid=contribution-files]'));
      const files = find(el, '[data-testid=contribution-files]');
      expect(
        Array.from(files.querySelectorAll('summary')).map((s) =>
          s.textContent!.replace(/\s+/g, ' ').trim()
        )
      ).to.deep.equal([
        'frontend/src/report.ts',
        'docs/guide/report.md New file',
      ]);
      expect(
        Array.from(files.querySelectorAll('.del')).map((n) => n.textContent)
      ).to.deep.equal(['-export const total = 0']);
      expect(
        Array.from(files.querySelectorAll('.add')).map((n) => n.textContent)
      ).to.deep.equal(['+export const total = 1', '+<b>Weekly</b> report']);
      // The change is text. Nothing in it becomes an element.
      expect(files.querySelector('b')).not.to.exist;
      expect(find(el, '.preview').textContent).to.equal(
        row.title + '\n' + body + '\n\n' + LINE
      );
      // The words are not edited here. Only who publishes can still be said.
      expect(find(el, 'textarea')).not.to.exist;
      expect(
        Array.from(
          el.shadowRoot!.querySelectorAll('input:not([type=checkbox])')
        ).map((field) => field.getAttribute('data-testid'))
      ).to.deep.equal(['contribution-login']);
      expect(el.shadowRoot!.textContent).to.contain(
        'Nothing is public until you approve it'
      );
      expect(calls.filter((c) => c.path.endsWith('/check'))).to.be.empty;
      // Closing keeps the change for later. Only Discard removes it.
      const host = el.getRootNode() as ShadowRoot;
      action(el, 'Close')!.click();
      await waitUntil(() => !host.querySelector('contribution-confirm'));
      expect(calls.some((c) => c.path.endsWith('/cancel'))).to.be.false;
      const again = await resume();
      expect(find(again, '[data-testid=contribution-files]')).to.exist;
      find(again, '[data-testid=contribution-discard]').click();
      await waitUntil(() => calls.at(-1)!.path.endsWith('/cancel'));
      expect(row.status).to.equal('discarded');
      expect(calls.filter((c) => c.path.endsWith('/confirm')).length).to.equal(
        1
      );
    });
    it('keeps a name the change adds only after its own tick, then asks for the code', async () => {
      change = {
        ...change,
        flagged: [
          {
            kind: 'A flow in your account',
            text: 'Harbor digest',
            path: 'frontend/src/report.ts',
          },
        ],
      };
      row = { ...row, kind: 'pull', status: 'change_ready', change };
      row.funding = quote('pull', 'person');
      const el = await resume();
      expect(action(el, APPROVE)!.disabled).to.be.true;
      expect(find(el, '.findings').textContent).to.contain(
        'frontend/src/report.ts'
      );
      find(el, '[data-keep]').click();
      await waitUntil(() => action(el, APPROVE)?.disabled === false);
      const put = calls.at(-1)!;
      expect(put.method).to.equal('PUT');
      expect(put.data).to.include({ kind: 'pull', via: 'person' });
      expect(put.data?.keep).to.deep.equal(['Harbor digest']);
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      expect(
        calls.find((c) => c.path.endsWith('/confirm'))?.data
      ).to.deep.equal({ revision: row.revision });
      expect(code(el)).to.equal('WDJB-MJHT');
      expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.contain(
        'publish this pull request as octo-person.'
      );
    });
    it('names a missing fork or installation as a step with its page', async () => {
      row = { ...row, kind: 'pull', status: 'change_ready', change };
      row.funding = quote('pull', 'person');
      const el = await resume();
      timers();
      refusal = { reason: 'steps', steps: ['fork', 'install', 'sync'] };
      action(el, APPROVE)!.click();
      await later(clock!, el);
      await later(clock!, el);
      const steps = Array.from(
        find(el, '[data-testid=contribution-steps]').querySelectorAll('a')
      );
      expect(steps.map((a) => a.href)).to.deep.equal([
        'https://github.com/preloop/preloop/fork',
        'https://github.com/apps/preloop-contributions/installations/new',
        'https://github.com/octo-person/preloop',
      ]);
      expect(find(el, '[role=alert]').textContent).to.contain(
        'Nothing was published'
      );
      // The approved change is still there for another try with a new code.
      expect(find(el, '[data-testid=contribution-files]')).to.exist;
      refusal = null;
      action(el, APPROVE)!.click();
      await later(clock!, el);
      expect(code(el)).to.equal('WDJB-MJHT');
      expect(calls.filter((c) => c.path.endsWith('/confirm')).length).to.equal(
        2
      );
    });
    it('stops waiting when the person cancels, and tells a declined code apart', async () => {
      const el = await open();
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      refusal = { reason: 'declined' };
      await later(clock!, el);
      expect(find(el, '[role=alert]').textContent).to.contain(
        'You declined on GitHub. Nothing was published.'
      );
      expect(find<HTMLInputElement>(el, 'input').value).to.equal(row.title);
      // A place of the week taken meanwhile is said in the same way.
      expect(
        refusalText({ ...row, refusal: { reason: 'weekly_issues' } })
      ).to.equal(
        'You published three issues this week. Nothing was published.'
      );
      refusal = null;
      action(el, 'Retry')!.click();
      await later(clock!, el);
      action(el, APPROVE)!.click();
      await later(clock!, el);
      expect(code(el)).to.equal('WDJB-MJHT');
      const asked = calls.filter((c) => c.path.endsWith('/check')).length;
      clock!.restore();
      action(el, 'Cancel')!.click();
      await waitUntil(() => !!calls.at(-1)?.path.endsWith('/cancel'));
      expect(calls.filter((c) => c.path.endsWith('/check')).length).to.equal(
        asked
      );
      expect(row.status).to.equal('draft');
    });
    it('shows a code only for GitHub’s own page and in GitHub’s own shape', async () => {
      for (const authorization of [
        {
          user_code: 'WDJB-MJHT',
          verification_uri: 'https://github.com.example/login/device',
        },
        { user_code: '<b>WDJB</b>', verification_uri: DEVICE },
      ]) {
        row = {
          ...row,
          status: 'authorizing',
          authorization: {
            ...authorization,
            expires_at: new Date(Date.now() + 60_000).toISOString(),
            interval: 5,
          },
        };
        const el = await resume();
        expect(code(el)).to.be.undefined;
        expect(find(el, '[data-testid=contribution-device]')).not.to.exist;
        expect(find(el, 'b')).not.to.exist;
        el.remove();
      }
    });
    const name = (el: Element): HTMLInputElement =>
      find<HTMLInputElement>(el, '[data-testid=contribution-login]');
    const said = (el: Element): string =>
      el.shadowRoot!.textContent!.replace(/\s+/g, ' ');

    it('asks for the GitHub name, signs it and names it beside the code', async () => {
      before = null;
      const el = await open();
      // A first review has no name, and nothing can be approved without one.
      expect(calls[0].data).not.to.have.property('login');
      expect(name(el).value).to.equal('');
      expect(action(el, APPROVE)!.disabled).to.be.true;
      expect(
        find(el, '[data-testid=contribution-unnamed]').textContent!.trim()
      ).to.equal('Enter the GitHub name you publish under.');
      expect(said(el)).to.contain('recorded in this account’s audit log');
      for (const [typed, sent] of [
        ['not a name', 'not a name'],
        ['octo-', 'octo-'],
        ['octo--new', 'octo--new'],
        ['@octo-new', 'octo-new'],
      ]) {
        name(el).value = typed;
        name(el).dispatchEvent(new Event('input'));
        await el.updateComplete;
        action(el, 'Review public text')!.click();
        await waitUntil(() => calls.at(-1)?.data?.login === sent);
        await waitUntil(() => !!action(el, APPROVE));
        expect(action(el, APPROVE)!.disabled).to.equal(sent !== 'octo-new');
      }
      expect(name(el).value).to.equal('octo-new');
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      expect(code(el)).to.equal('WDJB-MJHT');
      expect(said(el)).to.contain('publish this issue as octo-new.');
      expect(said(el)).to.contain(
        'If GitHub shows another account than octo-new, nothing is published.'
      );
      expect(
        find(el, '[data-testid=contribution-code-rule]').textContent
      ).to.contain('A code is only ever shown here, in this dialog.');
      // The approval and every later question carry this tab's key.
      const confirmed = calls.find((c) => c.path.endsWith('/confirm'))!;
      expect(confirmed.key).to.match(/^[A-Za-z0-9_-]{43}$/);
      expect(confirmed.data).to.deep.equal({ revision: row.revision });
      expect(calls.at(-1)!.path).to.match(/\/check$/);
      expect(calls.at(-1)!.key).to.equal(confirmed.key);
      // A review, a read or a cancellation never carries it.
      expect(calls.filter((c) => !/\/(confirm|check)$/.test(c.path) && c.key))
        .to.be.empty;
    });
    it('asks again when the person names another account than before', async () => {
      const el = await open();
      expect(name(el).value).to.equal('octo-person');
      expect(find(el, '[data-other-account]')).not.to.exist;
      expect(action(el, APPROVE)!.disabled).to.be.false;
      name(el).value = 'octo-work';
      name(el).dispatchEvent(new Event('input'));
      await el.updateComplete;
      await review(el);
      expect(action(el, APPROVE)!.disabled).to.be.true;
      expect(said(el)).to.contain(
        'another GitHub account than the one I published under before (octo-person)'
      );
      find(el, '[data-other-account]').click();
      await waitUntil(() => action(el, APPROVE)?.disabled === false);
      expect(calls.at(-1)!.data).to.include({
        login: 'octo-work',
        other_account: true,
      });
      // Typing another name takes the confirmation back.
      name(el).value = 'octo-third';
      name(el).dispatchEvent(new Event('input'));
      await el.updateComplete;
      await review(el);
      expect(calls.at(-1)!.data).not.to.have.property('other_account');
      expect(action(el, APPROVE)!.disabled).to.be.true;
    });
    it('says which account GitHub named when it was not the approved one', async () => {
      const el = await open();
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      refusal = { reason: 'other_account', login: 'somebody-else' };
      await later(clock!, el);
      expect(find(el, '[role=alert]').textContent).to.contain(
        'You entered the code as somebody-else, and this was approved for octo-person. Nothing was published.'
      );
      expect(code(el)).to.be.undefined;
      expect(name(el).value).to.equal('octo-person');
      expect(
        refusalText({
          ...row,
          refusal: { reason: 'account_changed', login: 'octo-person' },
        })
      ).to.equal(
        'octo-person is not the GitHub account you published under before. Nothing was published. Review it again and confirm the other account.'
      );
      // A name that is not a GitHub name is never repeated.
      expect(
        refusalText({
          ...row,
          refusal: { reason: 'other_account', login: '<b>x</b>' },
        })
      ).not.to.contain('<b>');
    });
    it('shows the title and description as the server signed them', async () => {
      const host = await mount();
      find(host, '[data-testid=agent-propose]').click();
      await host.updateComplete;
      const el = find<ContributionConfirm>(host, 'contribution-confirm');
      await write(el, '\n' + body + '  \n', '  Schedule   weekly\treports ');
      action(el, 'Review public text')!.click();
      await waitUntil(() => !!action(el, APPROVE));
      expect(find<HTMLInputElement>(el, 'input').value).to.equal(
        'Schedule weekly reports'
      );
      expect(find<HTMLTextAreaElement>(el, 'textarea').value).to.equal(body);
      expect(find(el, '.preview').textContent).to.equal(
        'Schedule weekly reports\n' + body + '\n\n' + LINE
      );
      expect(find(el, '[role=alert]')).not.to.exist;
      expect(action(el, APPROVE)!.disabled).to.be.false;
    });
    it('asks that every file was opened, and says in words what no line shows', async () => {
      const file = (path: string, notes?: string[]) => ({
        path,
        new: false,
        diff: `--- a/${path}\n+++ b/${path}\n@@ -1 +1 @@\n-a\n+b\n`,
        ...(notes ? { notes } : {}),
      });
      change = {
        ...change,
        files: [
          file('docs/one.md'),
          file('docs/two.md', [
            'The line break at the end of the file is removed.',
          ]),
          file('docs/three.md', [
            '2 lines change only in how they end, which the lines shown cannot tell.',
          ]),
          file('docs/four.md'),
        ],
      };
      row = { ...row, kind: 'pull', status: 'change_ready', change };
      row.funding = quote('pull', 'person');
      const el = await resume();
      const files = Array.from(
        el.shadowRoot!.querySelectorAll<HTMLDetailsElement>('details.file')
      );
      expect(files.map((item) => item.open)).to.deep.equal([
        true,
        false,
        false,
        false,
      ]);
      expect(action(el, APPROVE)!.disabled).to.be.true;
      expect(
        find(el, '[data-testid=contribution-unopened]')
          .textContent!.replace(/\s+/g, ' ')
          .trim()
      ).to.equal(
        'Open every file before you approve. 3 files are still closed.'
      );
      for (const item of files.slice(1, 3)) item.open = true;
      await waitUntil(() => said(el).includes('1 file is still closed'));
      expect(action(el, APPROVE)!.disabled).to.be.true;
      // Closing one again does not take back that it was opened.
      files[1].open = false;
      files[3].open = true;
      await waitUntil(() => action(el, APPROVE)?.disabled === false);
      expect(find(el, '[data-testid=contribution-unopened]')).not.to.exist;
      expect(
        Array.from(
          el.shadowRoot!.querySelectorAll('[data-testid=contribution-note]')
        ).map((note) => note.textContent!.trim())
      ).to.deep.equal([
        'The line break at the end of the file is removed.',
        '2 lines change only in how they end, which the lines shown cannot tell.',
      ]);
      // What the commit carries is said before the approval, with its page.
      const who = find(el, '[data-testid=contribution-identity]');
      expect(who.textContent!.replace(/\s+/g, ' ')).to.contain(
        'The commit names you as its author, with your GitHub name and the email address GitHub puts on commits it makes for you.'
      );
      expect(who.querySelector('a')!.href).to.equal(
        'https://github.com/settings/emails'
      );
      // Another name is a new review of the same files.
      name(el).value = 'octo-work';
      name(el).dispatchEvent(new Event('input'));
      await el.updateComplete;
      expect(action(el, APPROVE)).not.to.exist;
      action(el, 'Review again')!.click();
      await waitUntil(() => !!find(el, '[data-other-account]'));
      expect(calls.at(-1)!.method).to.equal('PUT');
      expect(calls.at(-1)!.data).to.include({ login: 'octo-work' });
      expect(action(el, APPROVE)!.disabled).to.be.true;
      expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
    });
    it('shows the code only in the tab that approved', async () => {
      // A tab that did not approve has no key, and shows no code.
      row = {
        ...row,
        status: 'authorizing',
        authorization: {
          user_code: 'WDJB-MJHT',
          verification_uri: DEVICE,
          expires_at: new Date(Date.now() + 60_000).toISOString(),
          interval: 5,
        },
      };
      const other = await resume();
      expect(code(other)).to.be.undefined;
      expect(find(other, '[data-testid=contribution-device]')).not.to.exist;
      expect(
        find(other, '[data-testid=contribution-elsewhere]').textContent
      ).to.contain('started in another tab or window');
      other.remove();
      // Nor does a tab whose key the server says is not the one it waits for.
      row = { ...row, status: 'draft', authorization: null };
      calls = [];
      const el = await open();
      elsewhere = true;
      timers();
      action(el, APPROVE)!.click();
      await later(clock!, el);
      await later(clock!, el);
      expect(calls.at(-1)!.path).to.match(/\/check$/);
      expect(code(el)).to.be.undefined;
      expect(find(el, '[data-testid=contribution-elsewhere]')).to.exist;
    });
    it('says when too many drafts were started today', async () => {
      const host = await mount();
      find(host, '[data-testid=agent-propose]').click();
      await host.updateComplete;
      const el = find<ContributionConfirm>(host, 'contribution-confirm');
      await write(el);
      error = 429;
      action(el, 'Review public text')!.click();
      await waitUntil(() => !!find(el, '[role=alert]'));
      expect(find(el, '[role=alert]').textContent).to.equal(
        'Too many drafts today. Try again tomorrow.'
      );
    });
    it('shows where an unconfirmed publication is, with a warning and no claim', async () => {
      const posted = 'https://github.com/preloop/preloop/issues/41';
      row = { ...row, status: 'publication_pending', posted_url: posted };
      const el = await result();
      const link = (): HTMLAnchorElement =>
        find<HTMLAnchorElement>(el, '[data-testid=contribution-posted]');
      expect(link().href).to.equal(posted);
      expect(link().textContent!.replace(/\s+/g, ' ').trim()).to.equal(
        'Issue #41 on GitHub, not confirmed'
      );
      expect(find(el, '.request a')).not.to.exist;
      expect(said(el)).to.contain(
        'Preloop has not confirmed yet that it shows what you approved'
      );
      for (const [reason, text] of [
        ['mismatch', 'close it there if it is wrong'],
        ['not_found', 'GitHub no longer shows this'],
      ]) {
        row = { ...row, status: 'failed', refusal: { reason } };
        el.revision = reason;
        await waitUntil(() => said(el).includes(text));
        expect(link().href).to.equal(posted);
        expect(find(el, '.request a')).not.to.exist;
      }
      // Without a number from GitHub there is nothing to point at.
      row = { ...row, posted_url: null };
      el.revision = 'none';
      await waitUntil(() => said(el).includes('GitHub does not show'));
      expect(link()).not.to.exist;
      // An address outside the receipt's own repository is never drawn.
      for (const address of [
        'https://github.com/other/project/issues/41',
        'https://github.com/preloop/preloop/pull/41',
        'https://github.com/preloop/preloop/issues/41/../../x',
      ]) {
        row = { ...row, posted_url: address };
        el.revision = address;
        await el.updateComplete;
        await waitUntil(() => !el.shadowRoot!.querySelector('[aria-busy]'));
        expect(link()).not.to.exist;
      }
    });
    it('links what was published from its repository and shows no link otherwise', async () => {
      row = {
        ...row,
        kind: 'pull',
        status: 'opened',
        repository: 'octo-org/scratch',
        number: 7,
        url: 'https://github.com/octo-org/scratch/pull/7',
        login: 'octo-person',
        fork: 'octo-person/scratch',
        branch: 'contribution-0123456789abcdef',
        funding: quote('pull', 'person'),
      };
      const el = await result();
      expect(find<HTMLAnchorElement>(el, '.request a').href).to.equal(row.url);
      expect(find(el, '.request a').textContent).to.equal(
        'PR #7 · octo-org/scratch'
      );
      const words = el.shadowRoot!.textContent!;
      expect(words).to.contain(
        'Published under your GitHub name, octo-person.'
      );
      expect(words).not.to.match(/\bbot\b|funded by Preloop/);
      expect(find<HTMLAnchorElement>(el, 'details a').href).to.equal(
        'https://github.com/octo-person/scratch/tree/contribution-0123456789abcdef'
      );
      for (const [status, reason, text] of [
        ['failed', 'mismatch', 'not what you approved, so no link is shown'],
        ['failed', 'checks', 'did not pass the checks and was discarded'],
        ['failed', 'not_started', 'Nothing was charged'],
        ['discarded', '', 'You discarded the change. Nothing was published.'],
        ['expired', '', 'not approved in time and was discarded'],
        ['publication_pending', '', 'Nothing is sent again'],
      ]) {
        row = {
          ...row,
          status,
          refusal: reason ? { reason } : null,
          number: undefined,
          url: 'https://github.com/octo-org/scratch/pull/7',
        };
        el.revision = status + reason;
        await waitUntil(() => el.shadowRoot!.textContent!.includes(text));
        expect(find(el, '.request a')).not.to.exist;
      }
      // A link to another repository than the receipt's own is never drawn.
      row = {
        ...row,
        status: 'opened',
        number: 7,
        url: 'https://github.com/other/project/pull/7',
      };
      el.revision = 'other';
      await waitUntil(() => el.shadowRoot!.textContent!.includes('In review'));
      expect(find(el, '.request a')).not.to.exist;
      expect(
        handoverAddress({
          ...row,
          handover: {
            url: 'https://github.com/preloop/preloop/issues/new?title=x',
            paste: true,
          },
        })
      ).to.equal(null);
    });
  });
  it('links contribution notices back to the hosted conversation', async () => {
    const el = await fixture(
      html`<inbox-notice
        .row=${{ kind: 'assignments', detail: 'Merged.', evidence: { source: 'contribution', conversation_id: conversation } }}
      ></inbox-notice>`
    );
    expect(find<HTMLAnchorElement>(el, 'a').href).to.contain(
      '/console/sessions/thread-' + conversation + '?mode=live'
    );
  });
});
