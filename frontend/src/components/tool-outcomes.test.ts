import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { outcomeCounts } from './tool-outcomes';
import type {
  OutcomeTotals,
  RuleAccess,
  ToolGroups,
  ToolOutcome,
} from './tool-outcomes';

const tool = {
  id: 'one',
  name: 'shop_archive',
  source_id: 'shop',
  outcome: 'allowed',
  outcome_reason: 'No rule stops it.',
  control: 'choose',
  rule_id: null,
} as const;
const review = {
  outcome: 'approval',
  route: 'Shop leads',
  changes: [{ id: 'one', name: 'shop_archive', from: 'allowed' }],
  unchanged: [],
  kept: [],
  revision: 'r1',
};

describe('Tool outcomes', () => {
  let sent: { path: string; body: Record<string, unknown> }[];
  let answers: Record<string, () => Response>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    sent = [];
    answers = {
      review: () => Response.json(review),
      apply: () =>
        Response.json({
          // The rules did something else than the click asked for.
          items: [
            {
              id: 'one',
              name: 'shop_archive',
              outcome: 'blocked',
              outcome_reason: 'The server is turned off.',
              control: 'choose',
            },
          ],
          undo: { tool_id: 'one', rule_id: 'rule', previous: null },
        }),
      undo: () =>
        Response.json({ items: [{ ...tool, outcome_reason: 'Restored.' }] }),
      propose: () => Response.json({ id: 'p', status: 'pending' }),
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      sent.push({ path: url, body: JSON.parse(String(init?.body)) });
      return answers[url.split('/').pop()!]();
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  const mount = async (
    access: RuleAccess,
    fields: object = {}
  ): Promise<ToolOutcome> =>
    fixture<ToolOutcome>(
      html`<tool-outcome
        rules
        test
        .tool=${{ ...tool, ...fields }}
        .access=${access}
      ></tool-outcome>`
    );
  const radio = (host: Element, value: string): HTMLInputElement =>
    host.shadowRoot!.querySelector(`input[value=${value}]`)!;
  const text = (host: Element): string =>
    host.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim();
  const button = (host: Element, label: string): HTMLElement =>
    [
      ...host.shadowRoot!.querySelectorAll<HTMLElement>('sl-button, button'),
    ].find((b) =>
      b.textContent!.replace(/\s+/g, ' ').trim().startsWith(label)
    )!;

  it('saves only after Confirm and shows the answer of the server', async () => {
    const host = await mount('write');
    expect(radio(host, 'allowed').checked).to.be.true;
    radio(host, 'approval').click();
    await waitUntil(() => text(host).includes('will wait for approval'));
    expect(text(host)).to.include(
      'Calls to shop_archive will wait for approval. They go to Shop leads.'
    );
    expect(sent.map((s) => s.path.split('/').pop())).to.deep.equal(['review']);
    expect(sent[0].body).to.deep.equal({ outcome: 'approval', tools: ['one'] });

    const changed = oneEvent(host, 'outcomes-changed');
    button(host, 'Confirm').click();
    expect((await changed).detail[0].outcome).to.equal('blocked');
    await waitUntil(() => text(host).includes('Saved. Now blocked'));
    expect(sent[1].body.revision).to.equal('r1');
    expect(radio(host, 'blocked').checked).to.be.true;
    await waitUntil(
      () => host.shadowRoot!.activeElement === radio(host, 'blocked')
    );

    button(host, 'Undo').click();
    await waitUntil(() => text(host).includes('Undone.'));
    expect(sent[2].body.rule_id).to.equal('rule');
    expect(text(host)).to.include('Restored.');
    expect(button(host, 'Undo')).to.be.undefined;
  });

  it('works with the keyboard and Cancel changes nothing', async () => {
    const host = await mount('write');
    radio(host, 'allowed').focus();
    await sendKeys({ press: 'ArrowRight' });
    await waitUntil(() => text(host).includes('will wait for approval'));
    button(host, 'Cancel').click();
    await host.updateComplete;
    expect(radio(host, 'allowed').checked).to.be.true;
    expect(sent).to.have.length(1);
  });

  it('says why a save was refused', async () => {
    answers.apply = () =>
      Response.json({ detail: 'The rules changed.' }, { status: 409 });
    const host = await mount('write');
    radio(host, 'blocked').click();
    await waitUntil(() => text(host).includes('will be refused'));
    button(host, 'Confirm').click();
    await waitUntil(() => text(host).includes('The rules changed.'));
    expect(text(host)).to.include('Allowed');
  });

  it('opens the rule of a tool that depends, and never replaces it', async () => {
    const host = await mount('write', {
      outcome: 'depends',
      control: 'rule',
      rule_id: 'r 1',
      outcome_reason: 'Held when amount > 100. Otherwise allowed.',
    });
    expect(host.shadowRoot!.querySelector('input')).to.be.null;
    expect(host.shadowRoot!.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/rules?rule=r%201'
    );
    expect(text(host)).to.include('Held when amount > 100.');
  });

  it('offers no control to a reader and proposes for a proposer', async () => {
    const reader = await mount(null);
    expect(reader.shadowRoot!.querySelector('input')).to.be.null;
    const host = await mount('propose');
    radio(host, 'approval').click();
    await waitUntil(() => text(host).includes('If accepted:'));
    expect(button(host, 'Confirm')).to.be.undefined;
    button(host, 'Propose').click();
    await waitUntil(() => text(host).includes('Sent for review.'));
    expect(sent[1].path).to.match(/propose$/);
    expect(text(host)).to.include('Allowed');
    expect(button(host, 'Undo')).to.be.undefined;
  });

  it('asks the page to test a call', async () => {
    const host = await mount(null);
    const event = oneEvent(host, 'test-call');
    button(host, 'Test a call').click();
    expect((await event).detail.id).to.equal('one');
  });

  it('counts groups and lists what a group change does', async () => {
    answers.review = () =>
      Response.json({
        ...review,
        kept: [
          {
            id: 'two',
            name: 'shop_ship',
            from: 'depends',
            reason: 'Has its own rules',
            rule_id: 'r2',
          },
        ],
        unchanged: [{ id: 'three', name: 'shop_legacy', from: 'approval' }],
      });
    const totals = {
      matched: 3,
      total: 3,
      rule_access: 'write',
      groups: { unmarked: { allowed: 1, depends: 1, approval: 1 } },
    } as OutcomeTotals;
    const host = await fixture<ToolGroups>(
      html`<tool-groups server="shop" .totals=${totals}></tool-groups>`
    );
    expect(text(host)).to.include('Not marked3');
    expect(text(host)).to.include('1 allowed, 1 needs approval, 1 depends');
    expect(host.shadowRoot!.querySelector('[data-kind=read] input')).to.be.null;
    radio(host, 'approval').click();
    await waitUntil(() => text(host).includes('will change'));
    expect(sent[0].body).to.deep.equal({
      outcome: 'approval',
      kind: 'unmarked',
    });
    expect(text(host)).to.include('1 tool will stay as it is');
    expect(text(host)).to.include('shop_ship Has its own rules.');
    expect(text(host)).to.include('1 tool already set this way');
    const changed = oneEvent(host, 'outcomes-changed');
    button(host, 'Change 1 tool').click();
    await changed;
    expect(sent[1].body).to.deep.equal({
      outcome: 'approval',
      kind: 'unmarked',
      revision: 'r1',
    });
    await waitUntil(() => text(host).includes('Saved for 1 tool.'));
    host.filtered = true;
    await host.updateComplete;
    expect(host.shadowRoot!.querySelector('input')).to.be.null;
    expect(text(host)).to.include('Clear the filters');
  });

  const several = {
    ...review,
    route: null,
    routes: [
      { id: 'day', name: 'Day shift' },
      { id: 'night', name: 'Night shift' },
    ],
  };
  const choose = async (host: Element, id: string): Promise<void> => {
    const select = host.shadowRoot!.querySelector('sl-select')!;
    await select.updateComplete;
    expect(select.querySelectorAll('sl-option')).to.have.length(2);
    select.value = id;
    select.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
  };
  const locked = (host: Element): boolean =>
    host
      .shadowRoot!.querySelector('sl-button[variant=primary]')!
      .hasAttribute('disabled');

  it('asks which route when none of several is the default', async () => {
    answers.review = () =>
      Response.json(
        sent[sent.length - 1].body.approval_workflow_id
          ? { ...review, route: 'Night shift', revision: 'r2' }
          : several
      );
    const host = await mount('write');
    radio(host, 'approval').click();
    await waitUntil(() =>
      text(host).includes('Who approves calls to shop_archive?')
    );
    expect(locked(host)).to.equal(true);
    await choose(host, 'night');
    await waitUntil(() => text(host).includes('They go to Night shift.'));
    button(host, 'Confirm').click();
    await waitUntil(() => sent.some((s) => s.path.endsWith('apply')));
    expect(sent[sent.length - 1].body).to.deep.equal({
      outcome: 'approval',
      tools: ['one'],
      revision: 'r2',
      approval_workflow_id: 'night',
    });
  });

  it('asks the same for a whole group, and links to the routes when there are none', async () => {
    answers.review = () => Response.json(several);
    const host = await fixture<ToolGroups>(
      html`<tool-groups
        server="shop"
        .totals=${{ matched: 1, groups: { read: { allowed: 1 } }, rule_access: 'write' } as unknown as OutcomeTotals}
      ></tool-groups>`
    );
    radio(host, 'approval').click();
    await waitUntil(() =>
      text(host).includes('Choose who approves calls to 1 tool.')
    );
    expect(locked(host)).to.equal(true);
    answers.review = () => Response.json({ ...review, route: 'Night shift' });
    await choose(host, 'night');
    await waitUntil(() => text(host).includes('They go to Night shift.'));
    expect(sent[1].body).to.deep.equal({
      kind: 'read',
      outcome: 'approval',
      approval_workflow_id: 'night',
    });
    answers.review = () =>
      Response.json(
        {
          detail: {
            code: 'approval_route_missing',
            message: 'Set up an approval route first.',
          },
        },
        { status: 422 }
      );
    radio(host, 'approval').dispatchEvent(new Event('change'));
    await waitUntil(() =>
      text(host).includes('Set up an approval route first.')
    );
    expect(
      host.shadowRoot!.querySelector('[role=alert] a')!.getAttribute('href')
    ).to.equal('/console/inbox/approval-routes');
  });

  it('writes counts as words', () => {
    expect(outcomeCounts({ allowed: 1200, approval: 1, depends: 2 })).to.equal(
      '1,200 allowed, 1 needs approval, 2 depend on the call'
    );
  });
});
