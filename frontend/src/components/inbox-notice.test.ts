import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { InboxRow } from '../console-inbox-item';
import './inbox-notice';
import { noticeSource, type InboxNotice } from './inbox-notice';

function row(
  kind: InboxRow['kind'],
  evidence: Record<string, unknown>,
  extra: Partial<InboxRow> = {}
): InboxRow {
  return {
    id: 'notice:1',
    kind,
    priority: 4,
    deadline: null,
    requested_at: new Date().toISOString(),
    decided_at: null,
    revision: '1',
    eligible: true,
    title: 'Example notice',
    detail: 'Example detail',
    evidence,
    case_id: null,
    fingerprint: 'fp-1',
    state: 'waiting',
    ...extra,
  };
}

async function mount(
  item: InboxRow,
  permissions: string[] | null = null
): Promise<InboxNotice> {
  const element = await fixture<InboxNotice>(
    html`<inbox-notice .row=${item} .permissions=${permissions}></inbox-notice>`
  );
  await element.updateComplete;
  return element;
}

const text = (element: InboxNotice) =>
  element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

const button = (element: InboxNotice, label: string) =>
  [...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')].find(
    (item) => item.textContent!.trim() === label
  );

describe('inbox-notice', () => {
  it('links an overdue hold to the exact settings, flow and run', async () => {
    const notice = await mount(
      row('limits', {
        source: 'governor',
        flow_id: 'flow',
        execution_id: 'run',
        held_since: '2026-01-01T00:00:00Z',
      })
    );
    const links = Array.from(notice.shadowRoot!.querySelectorAll('a'), (a) =>
      a.getAttribute('href')
    );
    expect(links).to.include.members([
      '/console/flows/settings?flow_id=flow',
      '/console/flows/flow',
      '/console/runs/run',
    ]);
    expect(text(notice)).to.contain('Remind me in 7 days');
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('keeps the full setup command, inspectable before copying, in Inbox', async () => {
    const notice = await mount(
      row(
        'failures',
        {
          source: 'agent',
          agent_id: 'one',
          agent_kind: 'codex',
          onboarding_state: 'incomplete',
          can_manage: true,
        },
        { title: 'Example agent', id: 'agent:one' }
      ),
      ['view_agents', 'manage_agents']
    );
    expect(notice.shadowRoot!.querySelector('code')!.textContent).to.equal(
      "preloop agents onboard 'Example agent'"
    );
    const copy = button(notice, 'Copy command')!;
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    copy.click();
    await waitUntil(() => copy.textContent!.includes('Copied'));
    expect(write.firstCall.args[0]).to.equal(
      "preloop agents onboard 'Example agent'"
    );
    expect(!!button(notice, 'Remove agent')).to.equal(true);
  });

  it('puts the compact agent links on the title line with one short sentence', async () => {
    const started = new Date(Date.now() - 3600 * 1000).toISOString();
    const notice = await fixture<InboxNotice>(
      html`<inbox-notice
        compact
        .row=${row(
          'failures',
          {
            source: 'agent',
            agent_id: 'one',
            agent_kind: 'codex',
            failed: 3,
            total: 12,
            started_at: started,
            session_id: 's1',
            live_validation_status: 'failed',
            last_validated_at: started,
          },
          { title: 'Example agent', id: 'agent:one' }
        )}
        .permissions=${['view_agents', 'view_runtime_sessions']}
        ><p slot="title">Example agent</p></inbox-notice
      >`
    );
    const root = notice.shadowRoot!;
    const head = root.querySelector('.head')!;
    expect(head.querySelector('slot[name="title"]')).to.exist;
    // One link to the evidence: the session whose requests failed.
    const links = [...head.querySelectorAll('.actions a')].map(
      (a) => a.textContent
    );
    expect(links).to.deep.equal(['Open session']);
    const short = root.querySelectorAll('p.short');
    expect(short).to.have.length(1);
    expect(short[0].textContent!.replace(/\s+/g, ' ')).to.contain(
      '3 of 12 requests failed in the session started'
    );
    expect(short[0].textContent).to.contain('live check failed');
    // No dismissal or removal from Home: those stay in Inbox.
    expect(!!root.querySelector('sl-dropdown, sl-button')).to.equal(false);
  });

  it('hides Open session from a person who may not read sessions', async () => {
    const notice = await fixture<InboxNotice>(
      html`<inbox-notice
        compact
        .row=${row('failures', {
          source: 'agent',
          agent_id: 'one',
          agent_kind: 'custom',
          onboarding_state: 'incomplete',
          failed: 1,
          total: 2,
          session_id: 's1',
        })}
        .permissions=${['view_agents']}
      ></inbox-notice>`
    );
    const links = [...notice.shadowRoot!.querySelectorAll('.actions a')].map(
      (a) => a.textContent!.trim()
    );
    expect(links).to.deep.equal(['Open agent']);
    expect(notice.shadowRoot!.textContent).to.contain(
      'This custom agent has not connected yet.'
    );
  });

  it('limits custom agent repair, session and dismissal actions to their readers', async () => {
    const item = row('failures', {
      source: 'agent',
      agent_id: 'one',
      agent_kind: 'custom',
      session_id: 'first',
      onboarding_state: 'incomplete',
      can_manage: true,
    });
    const reader = await mount(item, ['view_agents', 'manage_own_agents']);
    expect(text(reader)).not.to.contain('Remind me');
    expect(text(reader)).not.to.contain('Remove agent');
    expect(text(reader)).not.to.contain('Open session');
    expect(text(reader)).to.contain('Open agent');
    const manager = await mount(item, [
      'view_agents',
      'manage_agents',
      'view_runtime_sessions',
    ]);
    expect(!!button(manager, 'Copy command')).to.equal(false);
    expect(text(manager)).to.contain('Remove agent');
    expect(text(manager)).to.contain('This is expected, do not tell me again');
  });

  it('opens the assigned step without trusting a supplied URL', async () => {
    const element = await mount(
      row('assignments', {
        step: 'controls',
        href: 'https://example.com/',
      })
    );
    expect(
      element.shadowRoot!.querySelector('a')?.getAttribute('href')
    ).to.equal('/console/plan#controls');
  });

  it('says which step was handed over, its need and its place', async () => {
    const element = await mount(
      row(
        'assignments',
        {
          step: 'agents',
          number: 2,
          sender: 'Jane Doe',
          state: 'waiting',
          sentence: '3 machines report. 4 of 6 people have an agent.',
          back: false,
        },
        {
          title: 'Jane Doe handed you Onboard agents',
          detail: '',
          fingerprint: null,
        }
      ),
      ['manage_agents']
    );
    expect(text(element)).to.contain(
      'A Claude organization or the CLI on each machine.'
    );
    expect(text(element)).to.contain(
      'Step 2 of 6 · Waiting · 3 machines report. 4 of 6 people have an agent.'
    );
    // A handed step cannot be dismissed; it leaves by itself.
    expect(text(element)).not.to.contain('Dismiss');
    expect(text(element)).not.to.contain('Expected');
  });

  it('keeps a step row without its state when the state cannot be read', async () => {
    const element = await mount(
      row(
        'assignments',
        { step: 'reports', number: 6, state: null, sentence: null },
        { fingerprint: null }
      )
    );
    expect(element.shadowRoot!.querySelector('.place')!.textContent).to.equal(
      'Step 6 of 6'
    );
  });

  it('offers Hand back on a step another member gave this person', async () => {
    const element = await mount(
      row(
        'assignments',
        {
          step: 'agents',
          number: 2,
          sender: 'Jane Doe',
          state: 'todo',
          sentence: 'No device reports yet.',
          can_hand_back: true,
          revision: 4,
        },
        { fingerprint: null }
      )
    );
    const button = [
      ...element.shadowRoot!.querySelectorAll<HTMLElement>(
        '.actions sl-button'
      ),
    ].find((b) => b.textContent!.trim() === 'Hand back')!;
    expect(button).to.exist;
    button.click();
    const dialog = element.shadowRoot!.querySelector('plan-handback')!;
    await waitUntil(() => dialog.open);
    expect(dialog.step!.revision).to.equal(4);
    expect(dialog.shadowRoot!.textContent).to.contain(
      'Jane Doe gets this step back in their Inbox'
    );
  });

  it('shows a handed-back step with its reason', async () => {
    const element = await mount(
      row(
        'assignments',
        {
          step: 'controls',
          number: 5,
          state: 'todo',
          sentence: '1 of 3 in place.',
          back: true,
          reason: 'Not my area.',
        },
        { fingerprint: null }
      )
    );
    expect(text(element)).to.contain('"Not my area."');
    expect(text(element)).to.contain('Step 5 of 6 · To do · 1 of 3 in place.');
  });

  it('lets the editor dismiss a hand-off that did not land', async () => {
    const element = await mount(
      row(
        'assignments',
        {
          step: 'agents',
          number: 2,
          notice: 'expired',
          email: 'a@example.com',
        },
        {
          id: 'plan-invite:agents',
          title: 'The invitation for a@example.com expired.',
          detail: 'Onboard agents is still with Jane Doe.',
          fingerprint: 'invite-1',
        }
      ),
      ['manage_agents']
    );
    expect(text(element)).to.contain('Onboard agents is still with Jane Doe.');
    const dismissed = new Promise<CustomEvent>((resolve) =>
      element.addEventListener(
        'inbox-notice-dismiss',
        (e) => resolve(e as CustomEvent),
        { once: true }
      )
    );
    const button = [
      ...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
    ].find((b) => b.textContent!.trim() === 'Dismiss')!;
    button.click();
    expect((await dismissed).detail.row.id).to.equal('plan-invite:agents');
  });

  it('opens a delivered week without treating it as a rollout step', async () => {
    const element = await mount(row('assignments', { report_id: 'week-2' }));
    expect(
      element.shadowRoot!.querySelector('a')?.getAttribute('href')
    ).to.equal('/console/reports/delivery/week-2');
  });

  it('opens the exact budget policy for both viewers and editors', async () => {
    for (const can_edit of [false, true]) {
      const element = await mount(
        row('limits', { policy_id: 'limit-1', can_edit })
      );
      const link = element.shadowRoot!.querySelector(
        'a[href="/console/spend/budgets?policy=limit-1"]'
      );
      expect(link?.textContent?.trim()).to.equal('Open budget');
      expect(!!button(element, 'Change budget')).to.equal(can_edit);
    }
  });

  it('says when a budget resets, ahead of time and after it', async () => {
    const at = (days: number) =>
      new Date(Date.now() + days * 86_400_000 - 1000).toISOString();
    for (const [reset, words] of [
      [at(3), 'in 3d'],
      [at(-2), '2d ago'],
    ]) {
      const element = await mount(
        row('limits', { stopped: true, hard_limit_usd: 10, reset })
      );
      const said = text(element);
      expect(said).to.contain(`or the period ends ${words}`);
      expect(said).to.match(new RegExp(`Resets\\s*${words}`));
      expect(said).not.to.contain('just now');
    }
  });

  it('calls an estimated amount an estimate, never spend', async () => {
    const element = await mount(
      row('limits', {
        policy_id: 'limit-1',
        basis: 'api_equivalent_estimate',
        spent_usd: 131.4,
        soft_limit_usd: 120,
        hard_limit_usd: null,
      })
    );
    const words = element.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain(
      '$131.40 of estimated usage at API prices in this period.'
    );
    expect(words).to.contain('This is an estimate, not a bill.');
    expect(words).to.not.contain('Spent this period');
    expect(words).to.not.contain('Stop at');
  });

  it('distinguishes a refused projection from recorded spend and a test', async () => {
    const refused = await mount(
      row('limits', {
        refused: true,
        projected: 12,
        spent_usd: 2,
        hard_limit_usd: 10,
      })
    );
    expect(refused.shadowRoot!.textContent).to.include(
      'projected call was refused'
    );
    expect(refused.shadowRoot!.textContent).to.include('$12');
    const test = await mount(row('limits', { test: true }));
    expect(test.shadowRoot!.textContent).to.include(
      'This is a test. No spend changed.'
    );
  });

  it('names the source of core and registered rows', () => {
    expect(noticeSource(row('failures', { flow_id: 'f' }))).to.equal('flow');
    expect(noticeSource(row('limits', { price_gap: true }))).to.equal(
      'price_gap'
    );
    expect(noticeSource(row('limits', {}))).to.equal('budget');
    expect(noticeSource(row('failures', { source: 'policy' }))).to.equal(
      'policy'
    );
  });

  it('shows the policy rule, count, last match and redacted excerpt', async () => {
    const element = await mount(
      row('failures', {
        source: 'policy',
        rule_id: 'notify-secrets',
        target: 'tool_args',
        count: 4,
        last_at: new Date().toISOString(),
        last_excerpt: 'token=[redacted]',
        last_username: 'member-' + 'a'.repeat(32),
        last_display_name: 'Jane Doe',
        last_latency_ms: 42,
        last_cache_hit: true,
      })
    );
    const words = text(element);
    expect(words).to.contain('notify-secrets');
    expect(words).to.contain('matched tool arguments 4 times');
    expect(words).to.contain('token=[redacted]');
    expect(words).to.contain('by Jane Doe');
    expect(words).to.not.contain('member-');
    expect(words).to.contain('42 ms (cached)');
    expect(
      element.shadowRoot!.querySelector('a')!.getAttribute('href')
    ).to.equal('/console/policies');
  });

  it('lists model failures newest first with status and error class', async () => {
    const element = await mount(
      row('failures', {
        source: 'model',
        model: 'example-model',
        ai_model_id: 'model-1',
        count: 3,
        failures: [
          {
            at: new Date().toISOString(),
            status_code: 502,
            error_class: 'upstream_error',
            provider: 'example-provider',
          },
        ],
      })
    );
    expect(text(element)).to.contain('3 requests to example-model failed');
    expect(text(element)).to.contain('502, the provider could not be reached');
    expect(
      element.shadowRoot!.querySelector('a')!.getAttribute('href')
    ).to.equal('/console/models/model-1');
  });

  it('shows unpriced requests with Set price and no dismissal', async () => {
    const element = await mount(
      row(
        'limits',
        {
          price_gap: true,
          model: 'example',
          ai_model_id: 'model-1',
          can_edit_model: true,
          cause: 'unknown_price',
          requests: 7,
          first_at: null,
          last_at: null,
        },
        { fingerprint: null }
      )
    );
    // One sentence and the action: the row already names model and count.
    expect(
      [...element.shadowRoot!.querySelectorAll('p')].map((p) =>
        p.textContent!.trim()
      )
    ).to.deep.equal(['Spend for example reads low until it has a price.']);
    expect(element.shadowRoot!.querySelector('dl')).to.equal(null);
    expect(!!element.shadowRoot!.querySelector('sl-dropdown')).to.equal(false);
    button(element, 'Set price')!.click();
    await waitUntil(
      () => !!element.shadowRoot!.querySelector('inbox-price-form')
    );
  });

  it('shows spend outlier numbers and Spend alerts only for budget managers', async () => {
    const evidence = {
      source: 'spend_outlier',
      rule: 'daily_spend',
      rule_label: 'Unusual daily spend',
      user_name: 'Jane Doe',
      day: '2026-12-01',
      details: {
        spend_usd: 90,
        median_usd: 10,
        multiple: 9,
        threshold_multiple: 3,
      },
    };
    const reader = await mount(row('limits', { ...evidence, can_edit: false }));
    expect(text(reader)).to.contain('9.0x (alert at 3x)');
    expect(
      Array.from(reader.shadowRoot!.querySelectorAll('sl-button')).some((b) =>
        b.textContent!.includes('Spend alerts')
      )
    ).to.equal(false);
    const manager = await mount(row('limits', { ...evidence, can_edit: true }));
    const opened = sinon.spy();
    manager.addEventListener('inbox-spend-alerts', opened);
    Array.from(manager.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'))
      .find((b) => b.textContent!.includes('Spend alerts'))!
      .click();
    expect(opened.calledOnce).to.equal(true);
  });

  it('shows the allowance line with both ways to continue', async () => {
    const element = await mount(
      row('limits', {
        source: 'allowance',
        line: 90,
        at_limit: 'Nothing stops yet.',
        renewal: 'The allowance renews on 1 January 2027 (UTC).',
        ways: [
          { label: 'Buy credit', path: '/console/settings/plan#credit' },
          {
            label: 'Use your own model',
            path: '/console/spend/allowance#own-model',
          },
          // Not for this reader: no address, so no button.
          { label: 'Choose a larger plan', path: null },
        ],
      })
    );
    expect(text(element)).to.contain('Nothing stops yet.');
    const links = Array.from(element.shadowRoot!.querySelectorAll('[href]'));
    expect(links.map((link) => link.textContent!.trim())).to.deep.equal([
      'Buy credit',
      'Use your own model',
      'See where it went',
    ]);
  });

  it('lists report proposals with stale and tracker chips', async () => {
    const element = await mount(
      row('failures', {
        source: 'delivery_report',
        report_id: 'report-1',
        proposals: [
          {
            key: 'a',
            kind: 'issue',
            title: 'Close stale issue',
            stale_reason: 'Closed already',
          },
          {
            key: 'b',
            kind: 'issue',
            title: 'Link the pull request',
            unconfirmed: true,
          },
        ],
      })
    );
    expect(text(element)).to.contain('Close stale issue');
    expect(text(element)).to.contain('Stale');
    expect(text(element)).to.contain('Check tracker');
    expect(
      element.shadowRoot!.querySelector('a')!.getAttribute('href')
    ).to.equal('/console/delivery-reports/report-1#needs-you');
  });

  it('asks the Inbox to dismiss with the chosen reason', async () => {
    const element = await mount(
      row('failures', { source: 'policy', rule_id: 'r', count: 1 })
    );
    const heard = sinon.spy();
    element.addEventListener('inbox-notice-dismiss', heard);
    const menu = element.shadowRoot!.querySelector('sl-menu')!;
    const items = [...menu.querySelectorAll('sl-menu-item')];
    expect(items.map((item) => item.textContent!.trim())).to.deep.equal([
      'This is expected, do not tell me again',
      'Remind me in 7 days',
      'I fixed it, tell me if it returns',
    ]);
    menu.dispatchEvent(
      new CustomEvent('sl-select', { detail: { item: items[0] } })
    );
    expect(heard.firstCall.args[0].detail.reason).to.equal('expected');
  });

  it('decides a server finding only with the matching permission', async () => {
    const finding = {
      id: 'finding-1',
      server_id: 'example-server',
      registry_revision: '1',
      evidence_class: 'configured_route',
      source: 'account_registry',
      approval_state: 'unknown',
      state: 'open',
      first_seen_at: new Date().toISOString(),
      last_seen_at: new Date().toISOString(),
      ignored_until: null,
      agent_id: null,
      person_id: null,
      limitation: 'Configuration only; no call was observed.',
    };
    const reader = await mount(row('failures', { source: 'mcp', finding }), [
      'view_policies',
    ]);
    expect(reader.shadowRoot!.querySelector('sl-button')).not.to.exist;
    localStorage.setItem('accessToken', 'test-only');
    const fetchStub = sinon
      .stub(window, 'fetch')
      .resolves(new Response('{}', { status: 200 }));
    const item = row(
      'failures',
      { source: 'mcp', finding },
      {
        id: 'mcp:' + finding.id,
      }
    );
    const blind = await mount(item, ['approve_mcp_servers']);
    expect(text(blind)).not.to.include(finding.server_id);
    const approver = await mount(item, [
      'view_mcp_findings',
      'approve_mcp_servers',
    ]);
    expect(text(approver)).not.to.include('Ignore for 7 days');
    const decided = sinon.spy();
    approver.addEventListener('inbox-decided', decided);
    approver.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid="confirm-dialog-confirm"]'
        );
    await waitUntil(confirm);
    const writes = () =>
      fetchStub.getCalls().filter((call) => call.args[1]?.method === 'POST');
    expect(writes()).to.have.length(0);
    confirm()!.click();
    await waitUntil(() => decided.called);
    expect(writes()).to.have.length(1);
    expect(String(writes()[0].args[0])).to.contain(
      '/mcp-findings/finding-1/approve'
    );
    expect(text(approver)).to.contain('Saved.');
  });

  it('says why summaries turned themselves off and turns them on', async () => {
    const item = row('failures', {
      source: 'session_summaries',
      model: 'Example main',
      off_since: '2026-01-02T05:10:00+00:00',
    });
    item.detail =
      'The summary model did not answer 5 times in a row (bad gateway from the model host)';
    const reader = await mount(item, []);
    expect(text(reader)).to.contain('did not answer 5 times in a row');
    expect(text(reader)).to.contain('Example main');
    expect(button(reader, 'Turn on')).to.equal(undefined);
    expect(
      reader.shadowRoot!.querySelector(
        'a[href="/console/settings/account#session-summaries"]'
      )
    ).to.not.equal(null);

    localStorage.setItem('accessToken', 'test-token');
    const fetched = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response('{"enabled":true}'));
    try {
      const manager = await mount(item, ['edit_ai_models']);
      button(manager, 'Turn on')!.click();
      await waitUntil(() =>
        text(manager).includes('Session summaries are on.')
      );
      const put = fetched
        .getCalls()
        .find((call) => call.args[1]?.method === 'PUT')!;
      expect(String(put.args[0])).to.contain('/settings/summaries');
      expect(put.args[1]!.body).to.equal('{"enabled":true}');
    } finally {
      fetched.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
