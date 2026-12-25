import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { InboxRow } from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import type { UserPermissions } from '../permissions';
import {
  dismissBody,
  dismissChoices,
  dismissedText,
} from '../utils/inbox-wording';
import { workerRow } from '../test-helpers/worker-row';
import './inbox-worker';
import type { InboxWorker } from './inbox-worker';
import type { InboxDecidedDetail } from './inbox-decision';
import type { NoticeDismissDetail } from './inbox-notice';

const failed = (evidence: Record<string, unknown> = {}): InboxRow =>
  workerRow(
    {
      worker_state: 'failed',
      question: null,
      summary: 'The build could not finish.',
      exit_code: 2,
      exited_at: new Date().toISOString(),
      ...evidence,
    },
    {
      kind: 'failures',
      title: 'Worker docs-1 failed',
      detail: 'The build could not finish. · Refresh docs',
      fingerprint: 'failed:outcome-1',
    }
  );

describe('inbox-worker', () => {
  const mount = (
    row: InboxRow,
    permissions: UserPermissions = null,
    compact = false
  ) =>
    fixture<InboxWorker>(
      html`<inbox-worker
        .row=${row}
        .permissions=${permissions}
        ?compact=${compact}
      ></inbox-worker>`
    );
  const $ = <T extends HTMLElement = HTMLElement>(
    el: InboxWorker,
    selector: string
  ) => el.shadowRoot!.querySelector<T>(selector);
  /** The line that says who reads the answer. */
  const reader = (el: InboxWorker) =>
    $(el, '#reader')?.textContent?.replace(/\s+/g, ' ').trim();
  const type = async (el: InboxWorker, text: string) => {
    const field = $<HTMLElement & { value: string }>(el, 'sl-textarea')!;
    field.value = text;
    field.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'fixture');
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
  });

  it('says who reads the answer, sends it once and names the reader again', async () => {
    const fetch = sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).includes('/answer')
        ? Response.json({
            item_id: 'worker:spawn-1',
            delivered_to: {
              kind: 'parent',
              session_id: 'parent-session',
              name: 'Release conductor',
              agent: 'Example agent',
            },
            delivery: 'note',
            queued: false,
            reason: null,
            state: 'pending',
          })
        : Response.json({ waiting: 0, decided: 0, mine: 0, by_kind: {} })
    );
    const el = await mount(workerRow());
    expect($(el, '.question')!.textContent).to.equal(
      'Which branch?\nmain or release?'
    );
    expect(reader(el)).to.equal(
      'This worker has ended. Your answer goes to its parent, Example agent, session parent-s, which can start it again.'
    );
    const send = $<HTMLElement & { disabled: boolean }>(el, '[data-send]')!;
    expect(send.disabled).to.equal(true);
    await type(el, '  main  ');
    expect(send.disabled).to.equal(false);
    const decided = oneEvent(el, 'inbox-decided');
    send.click();
    send.click();
    const { detail } = (await decided) as CustomEvent<InboxDecidedDetail>;
    expect(detail.text).to.equal(
      'Answer sent to its parent, Example agent, session parent-s. It is a note, read at the next step of that session.'
    );
    expect(detail.linkLabel).to.equal('Open session');
    expect(detail.href).to.contain('/parent-session');
    const sent = fetch
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/answer'));
    expect(sent.length).to.equal(1);
    expect(String(sent[0].args[0])).to.equal(
      '/api/v1/console/inbox/workers/spawn-1/answer'
    );
    expect(JSON.parse(String(sent[0].args[1]!.body))).to.deep.equal({
      answer: 'main',
      outcome_id: 'outcome-1',
    });
  });

  it('keeps the text and says why when the answer is refused', async () => {
    const stub = sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json(
          { detail: 'This question is no longer waiting for an answer' },
          { status: 409 }
        )
      );
    const el = await mount(workerRow());
    let decided = false;
    el.addEventListener('inbox-decided', () => (decided = true));
    await type(el, 'main');
    $(el, '[data-send]')!.click();
    await waitUntil(() => $(el, '[role=alert]'));
    expect($(el, '[role=alert]')!.textContent).to.equal(
      'This question is no longer waiting for an answer'
    );
    expect($<HTMLTextAreaElement>(el, 'sl-textarea')!.value).to.equal('main');
    // A lost reply is not a refusal: the answer may have gone out.
    stub.callsFake(async () => Response.json({}, { status: 502 }));
    $(el, '[data-send]')!.click();
    await waitUntil(() =>
      $(el, '[role=alert]')?.textContent?.includes('Could not confirm')
    );
    expect(decided).to.equal(false);
  });

  it('names a worker that still runs by its alias, not by its session', async () => {
    const el = await mount(
      workerRow({
        running: true,
        answer_to: {
          kind: 'worker',
          session_id: 'worker-session',
          name: 'Refresh docs',
        },
      })
    );
    expect(reader(el)).to.equal(
      'Your answer goes to worker docs-1, which is still running.'
    );
  });

  it('links the parent by its agent above the answer, not by its first prompt', async () => {
    const el = await mount(
      workerRow({
        answer_to: {
          kind: 'parent',
          session_id: '1a2b3c4d-0000-4000-8000-000000000000',
          name: 'Read docs/START.md and begin',
          alias: 'conductor',
          agent: 'Example agent',
        },
      })
    );
    const link = $<HTMLAnchorElement>(el, '[data-link=reader]')!;
    expect(link.textContent!.trim()).to.equal(
      'its parent, conductor, Example agent, session 1a2b3c4d'
    );
    expect(link.getAttribute('href')).to.contain('/1a2b3c4d-0000');
    expect(reader(el)).not.to.contain('START.md');
    expect(
      link.compareDocumentPosition($(el, 'sl-textarea')!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.greaterThan(0);
  });

  it('says how the answer will be read', async () => {
    const lead =
      'This worker has ended. Your answer goes to its parent, Example agent, session parent-s, which can start it again.';
    for (const [mode, queued, words] of [
      ['prompt', false, 'It starts a turn there.'],
      ['prompt', true, 'It is queued there as the next prompt.'],
      ['note', false, 'It is a note, read at the next step of that session.'],
    ] as const) {
      const el = await mount(
        workerRow({ answer_delivery: { mode, queued, reason: null } })
      );
      expect(reader(el)).to.equal(`${lead} ${words}`);
    }
  });

  it('holds a draft back when the question changes', async () => {
    const el = await mount(workerRow());
    await type(el, 'main');
    el.row = workerRow({ outcome_id: 'outcome-2', question: 'Which day?' });
    await el.updateComplete;
    expect($(el, '[role=alert]')!.textContent).to.contain(
      'The worker asked something else.'
    );
    const send = $<HTMLElement & { disabled: boolean }>(el, '[data-send]')!;
    expect(send.disabled).to.equal(true);
    await type(el, 'Monday');
    expect(send.disabled).to.equal(false);
    expect($(el, '[role=alert]')).to.equal(null);
  });

  it('offers no answer box when nobody can read an answer', async () => {
    const el = await mount(
      workerRow({
        can_answer: false,
        answer_blocked: {
          message: 'The session has ended.',
          resume_command: 'opencode --session example',
        },
      })
    );
    expect($(el, 'sl-textarea')).to.equal(null);
    expect($(el, '[data-send]')).to.equal(null);
    expect($(el, '[data-blocked]')!.textContent!.trim()).to.equal(
      'No answer can reach its parent, Example agent, session parent-s: The session has ended.'
    );
    expect($(el, 'code')!.textContent).to.equal('opencode --session example');
    // It can still be put away.
    expect($(el, '[data-handled]')).to.exist;
    el.row = workerRow({ can_answer: false });
    await el.updateComplete;
    expect($(el, '[data-blocked]')!.textContent).to.contain(
      'not send text to sessions'
    );
    el.row = workerRow({ can_answer: false, answer_to: null });
    await el.updateComplete;
    expect($(el, '[data-blocked]')!.textContent).to.contain(
      'No session you can write to'
    );
  });

  it('says when an earlier answer did not arrive', async () => {
    const el = await mount(
      workerRow({ undelivered_answer: { state: 'expired', text: 'main' } })
    );
    const lost = $(el, '[data-lost]')!.textContent!.replace(/\s+/g, ' ');
    expect(lost).to.contain('not read in time. It said: main');
    expect($(el, 'sl-textarea')).to.exist;
  });

  it('shows a failure with its evidence and marks it as handled', async () => {
    const row = failed();
    const el = await mount(row);
    const text = el.shadowRoot!.textContent!;
    // Line breaks are kept, so the template may not add any.
    expect($(el, '.words')!.textContent).to.equal(
      'The build could not finish.'
    );
    for (const fact of [
      'The build could not finish.',
      'Refresh docs',
      'Release conductor',
    ])
      expect(text).to.contain(fact);
    expect($(el, 'dl')!.textContent).to.contain('Exit code');
    const links = [...el.shadowRoot!.querySelectorAll('a')];
    // Only the plain web address becomes a link.
    expect(
      links.filter((a) => a.target === '_blank').map((a) => a.href)
    ).to.deep.equal(['https://example.com/pull/42']);
    const own = $<HTMLAnchorElement>(el, '[data-link=session]')!;
    expect(own.getAttribute('href')).to.contain(
      '/worker-session?spawn_id=spawn-1'
    );
    expect($(el, '[data-link=results]')!.getAttribute('href')).to.contain(
      'worker-results?parent=parent-session'
    );
    // Whose queue it clears, and the way back, are said before the press.
    expect($(el, '[data-handled]')!.textContent!.trim()).to.equal(
      'Mark as handled for everyone'
    );
    expect($(el, '[data-scope]')!.textContent!.replace(/\s+/g, ' ')).to.contain(
      'everyone in this account. You can undo it'
    );
    const event = oneEvent(el, 'inbox-notice-dismiss');
    $(el, '[data-handled]')!.click();
    const { detail } = (await event) as CustomEvent<NoticeDismissDetail>;
    expect(detail).to.deep.equal({ row, reason: 'fixed' });
    expect(dismissBody(row, detail.reason)).to.deep.equal({
      fingerprint: 'failed:outcome-1',
      reason: 'fixed',
    });
    expect(dismissedText(row, detail.reason)).to.equal(
      'Worker docs-1 failed: marked as handled for everyone.'
    );
    expect(dismissChoices(row)).to.deep.equal([
      ['fixed', 'Mark as handled for everyone'],
    ]);
  });

  it('does not offer Mark as handled without the right to do it', async () => {
    const el = await mount(failed(), ['view_runtime_sessions']);
    expect($(el, '[data-handled]')).to.equal(null);
    expect($(el, '[data-link=session]')).to.exist;
  });

  it('opens an unregistered worker under its parent', async () => {
    const el = await mount(failed({ session_id: null }));
    const link = $<HTMLAnchorElement>(el, '[data-link=session]')!;
    expect(link.textContent).to.equal('Open parent session');
    expect(link.getAttribute('href')).to.contain(
      '/parent-session?spawn_id=spawn-1'
    );
    expect($(el, '[data-link=parent]')).to.equal(null);
  });

  it('is one line on Home until the question is opened', async () => {
    const el = await mount(workerRow(), null, true);
    expect($(el, 'sl-textarea')).to.equal(null);
    expect(el.shadowRoot!.textContent).to.contain('Which branch?');
    $(el, '[data-open]')!.click();
    await waitUntil(() => $(el, 'sl-textarea'));
  });

  it('shows the answer and its reader in Decided', async () => {
    const el = await mount(
      workerRow(
        { comment: 'Use main', answered_by: 'Jane Doe', status: 'approved' },
        { state: 'decided', decided_at: new Date().toISOString() }
      )
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Jane Doe answered');
    expect(text).to.contain('Use main');
    expect(text).to.contain(
      'Sent to its parent, Example agent, session parent-s'
    );
    expect($(el, 'sl-textarea, sl-button')).to.equal(null);
  });
});
