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
const creditBox = (el: Element): HTMLInputElement =>
  find<HTMLInputElement>(el, 'input[type=checkbox]');
function action(el: Element, label: string): HTMLElement | undefined {
  return Array.from(
    el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
  ).find((button) => button.textContent?.trim() === label);
}

describe('Private contribution review and verified receipts', () => {
  let calls: { path: string; method: string; data?: Record<string, unknown> }[];
  let row: Proposal;
  let error = 0;
  let lost = false;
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
    lost = false;
    row = {
      id: proposal,
      conversation_id: conversation,
      title: 'Schedule weekly reports',
      description: body,
      body,
      kind: 'issue',
      credit: null,
      credit_line: 'Credit to Contributor',
      repository: 'preloop/preloop',
      bot: 'Preloop bot',
      status: 'draft',
      revision: 'a'.repeat(64),
      funding: {
        mode: 'cloud',
        cap: 2,
        used: 1,
        reserved: 0,
        remaining: 1,
        reset: '2027-01-01',
      },
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input);
      if (!path.includes('/contribution/')) return response({});
      const data = init?.body ? JSON.parse(String(init.body)) : undefined;
      const method = init?.method ?? 'GET';
      calls.push({ path, method, data });
      if (error) return response({}, error);
      if (data?.title) {
        const credit = data.credit ? row.credit_line : null;
        row = {
          ...row,
          status: 'draft',
          title: data.title,
          description: data.description,
          body: data.description + (credit ? '\n\n' + credit : ''),
          credit,
          kind: data.kind,
          revision: String(calls.length).repeat(64),
        };
      }
      if (path.endsWith('/confirm')) {
        row = {
          ...row,
          status: 'opened',
          number: 101,
          url: 'https://github.com/preloop/preloop/issues/101',
        };
        if (lost) throw new TypeError('timeout');
      }
      return response(row);
    });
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
        !!action(dialog, 'Confirm public text') ||
        !!action(dialog, 'Confirm and open GitHub') ||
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
    await waitUntil(() => !!action(el, 'Confirm public text'));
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
        expect(creditBox(el).checked).to.be.false;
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
    await waitUntil(() => !!action(dialog, 'Confirm public text'));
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
    expect(action(el, 'Confirm public text')).not.to.exist;
    action(el, 'Cancel')!.click();
    await waitUntil(() => !el.isConnected);
    expect(calls.filter((c) => c.path.endsWith('/cancel')).length).to.equal(1);
  });
  it('flags suspect passages locally and requires a new review after any edit or credit change', async () => {
    const el = await open();
    const area = find<HTMLTextAreaElement>(el, 'textarea');
    area.value = 'private-canary person@example.com <img>';
    area.dispatchEvent(new Event('input'));
    await el.updateComplete;
    expect(find(el, 'mark')).to.exist;
    expect(action(el, 'Confirm public text')).not.to.exist;
    expect(find(el, 'img')).not.to.exist;
    expect(calls.length).to.equal(1);
    area.value = body + '!';
    area.dispatchEvent(new Event('input'));
    creditBox(el).click();
    await el.updateComplete;
    await review(el);
    expect(calls[1].method).to.equal('PUT');
    expect(row.body).to.equal(body + '!\n\nCredit to Contributor');
    action(el, 'Confirm public text')!.click();
    await waitUntil(() => calls.length === 3);
    expect(calls[2].data).to.deep.equal({ revision: '2'.repeat(64) });
  });
  it('clears selected credit in both directions when switching at the cap', async () => {
    row.funding.blocked = 'cap';
    row.funding.remaining = 0;
    const el = await open();
    expect(action(el, 'Confirm public text')).not.to.exist;
    const credit = creditBox(el);
    credit.click();
    await el.updateComplete;
    expect(credit.checked).to.be.true;
    delete row.funding.blocked;
    await review(el, 'Review a pull request');
    expect(calls[1].data).to.include({ kind: 'pull', credit: false });
    const words = row.title + '\n' + row.description;
    expect(find(el, '.preview').textContent).to.equal(words);
    expect(credit.checked).to.be.false;

    credit.click();
    await el.updateComplete;
    expect(find(el, '.preview')).not.to.exist;
    await review(el);
    expect(calls[2].data).to.include({ kind: 'pull', credit: true });
    expect(find(el, '.preview').textContent).to.equal(
      words + '\n\n' + row.credit_line
    );
    await review(el, 'Review a public issue instead');
    expect(calls[3].data).to.include({ kind: 'issue', credit: false });
    expect(credit.checked).to.be.false;
    expect(find(el, '.preview').textContent).to.equal(words);
    expect(calls.some((c) => c.path.endsWith('/confirm'))).to.be.false;
  });
  it('requires fresh credit after editing the reviewed words or losing the revision', async () => {
    const el = await open();
    const credit = creditBox(el);
    credit.click();
    await el.updateComplete;
    await review(el);
    const title = find<HTMLInputElement>(el, 'input');
    title.value += '!';
    title.dispatchEvent(new Event('input'));
    await el.updateComplete;
    expect(credit.checked).to.be.false;
    expect(find(el, '.preview')).not.to.exist;
    expect(action(el, 'Confirm public text')).not.to.exist;

    credit.click();
    await el.updateComplete;
    await review(el);
    error = 409;
    action(el, 'Confirm public text')!.click();
    await waitUntil(() => !!action(el, 'Retry'));
    expect(credit.checked).to.be.false;
    expect(find(el, '.preview')).not.to.exist;
    error = 0;
    await review(el, 'Retry');
    expect(calls.at(-1)?.data).to.include({
      title: title.value,
      credit: false,
    });
    expect(find(el, '.preview').textContent).to.equal(
      title.value + '\n' + row.description
    );
  });
  for (const drift of [
    'reused revision',
    'changed credit line',
    'refused edit',
  ]) {
    it('does not offer confirmation after a ' + drift, async () => {
      const el = await open();
      const credit = creditBox(el);
      const line =
        drift === 'changed credit line'
          ? 'Credit to Reviewer'
          : row.credit_line!;
      const preview = {
        ...row,
        revision: drift === 'reused revision' ? row.revision : 'b'.repeat(64),
        credit: line,
        credit_line: line,
        body: row.description + '\n\n' + line,
      };
      (window.fetch as sinon.SinonStub)
        .onCall(1)
        .resolves(
          drift === 'refused edit' ? response({}, 422) : response(preview)
        );
      credit.click();
      await el.updateComplete;
      action(el, 'Review public text')!.click();
      await waitUntil(
        () => !!action(el, 'Retry') || !!action(el, 'Confirm public text')
      );
      expect(action(el, 'Confirm public text')).not.to.exist;
      expect(find(el, '.preview')).not.to.exist;
      expect(credit.checked).to.be.false;
    });
  }
  it('checks the existing submission if receipt credit disagrees with the review', async () => {
    const el = await open();
    (window.fetch as sinon.SinonStub)
      .onCall(1)
      .resolves(
        response({ ...row, status: 'opened', credit: row.credit_line })
      );
    action(el, 'Confirm public text')!.click();
    await waitUntil(() => !!action(el, 'Check submission'));
    expect(creditBox(el).checked).to.be.false;
    expect(creditBox(el).disabled).to.be.true;
    expect(action(el, 'Confirm public text')).not.to.exist;
  });
  it('recovers a lost confirmation by reading the same operation', async () => {
    lost = true;
    const el = await open();
    action(el, 'Confirm public text')!.click();
    await waitUntil(() => !!action(el, 'Check submission'));
    action(el, 'Check submission')!.click();
    await waitUntil(() => calls.length === 3);
    expect(calls[2].method).to.equal('GET');
    expect(calls.filter((c) => c.path.endsWith('/confirm')).length).to.equal(1);
  });
  it('keeps safe edits on failure, requires re-review after drift and clears them after access loss', async () => {
    const el = await open();
    error = 409;
    action(el, 'Confirm public text')!.click();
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
  it('keeps a private draft on a missing runner and requires fresh credit on resume', async () => {
    row.funding = {
      mode: 'self-hosted',
      blocked: 'runner',
      model: 'Local model',
    };
    const el = await open();
    expect(el.shadowRoot!.textContent).to.contain('No verified runner');
    action(el, 'Keep draft')!.click();
    expect(calls.length).to.equal(1);
    row.credit = row.credit_line!;
    const host = await mount({ ...thread, contribution_draft: proposal });
    action(host, 'Review the draft')!.click();
    await host.updateComplete;
    const resumed = find<ContributionConfirm>(host, 'contribution-confirm');
    await waitUntil(() => !!action(resumed, 'Keep draft'));
    expect(calls.map((c) => c.method)).to.deep.equal(['POST', 'GET', 'PUT']);
    expect(calls[2].data?.credit).to.be.false;
    expect(creditBox(resumed).checked).to.be.false;
  });
  it('opens a new issue preview from private-code results without sending', async () => {
    row = {
      ...row,
      status: 'private_code',
      started: true,
      credit: row.credit_line!,
      body: row.description + '\n\n' + row.credit_line,
    };
    const host = await mount({
      ...thread,
      contribution: { id: proposal, revision: 'one', status: 'private_code' },
    });
    const result = find<ContributionResult>(host, 'contribution-result');
    await waitUntil(() => !!action(result, 'Review public issue'));
    action(result, 'Review public issue')!.click();
    await host.updateComplete;
    const dialog = find<ContributionConfirm>(host, 'contribution-confirm');
    await waitUntil(() => !!action(dialog, 'Confirm public text'));
    expect(action(dialog, 'Review a pull request')).not.to.exist;
    expect(calls[1].data?.private_run).to.equal(proposal);
    expect(calls[1].data?.kind).to.equal('issue');
    expect(calls[1].data?.credit).to.be.false;
    expect(creditBox(dialog).checked).to.be.false;
    expect(find(dialog, '.preview').textContent).to.equal(
      row.title + '\n' + row.description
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
    let findings: Pick<Proposal, 'blocked' | 'flagged'>;
    const address = (title: string, text: string): string =>
      'https://github.com/preloop/preloop/issues/new?title=' +
      encodeURIComponent(title) +
      '&body=' +
      encodeURIComponent(text);
    beforeEach(() => {
      findings = { blocked: [], flagged: [] };
      tab = { opener: window, location: { href: '' }, close: sinon.spy() };
      opened = sinon.stub(window, 'open').returns(tab as unknown as Window);
      row = {
        ...row,
        bot: null,
        credit_line: null,
        prepared_by: 'person',
        funding: { mode: 'cloud', path: 'browser' },
      };
      (window.fetch as sinon.SinonStub).callsFake(
        async (input: unknown, init?: RequestInit) => {
          const path = String(input);
          if (!path.includes('/contribution/')) return response({});
          const data = init?.body ? JSON.parse(String(init.body)) : undefined;
          calls.push({ path, method: init?.method ?? 'GET', data });
          if (error) return response({}, error);
          if (data?.title)
            row = {
              ...row,
              ...findings,
              title: data.title,
              description: data.description,
              body: data.description,
              keep: (data.keep ?? []) as string[],
              revision: String(calls.length).repeat(64),
            };
          if (path.endsWith('/confirm'))
            row = {
              ...row,
              status: 'handed_over',
              handover: { url: address(row.title, row.body), paste: false },
            };
          if (path.endsWith('/link'))
            row = {
              ...row,
              reported_url: 'https://github.com/preloop/preloop/issues/12',
            };
          return response(row);
        }
      );
    });
    it('opens GitHub’s form with exactly the approved text and sends nothing itself', async () => {
      const el = await open();
      const words = el.shadowRoot!.textContent!;
      expect(words).to.contain('You post this on GitHub yourself');
      expect(words).to.contain('appears under your GitHub name');
      expect(words).not.to.contain('Preloop bot');
      expect(find(el, 'input[type=checkbox]')).not.to.exist;
      expect(action(el, 'Review a pull request')).not.to.exist;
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
      const confirm = action(el, 'Confirm and open GitHub') as HTMLElement & {
        disabled: boolean;
      };
      expect(confirm.disabled).to.be.true;
      confirm.click();
      expect(opened.called).to.be.false;
      findings = { blocked: [], flagged: [] };
      await write(el, 'Post reports to another chat service.');
      action(el, 'Review public text')!.click();
      await waitUntil(() => !find(el, '.findings'));
    });
    it('keeps a name from the account only after its own tick, in a new review', async () => {
      findings = {
        blocked: [],
        flagged: [{ kind: 'Your organization', text: 'Example Works' }],
      };
      const el = await open();
      const confirm = (): HTMLElement & { disabled: boolean } =>
        action(el, 'Confirm and open GitHub') as HTMLElement & {
          disabled: boolean;
        };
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
