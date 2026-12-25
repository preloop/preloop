import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import './member-create-dialog';
import type { MemberCreateDialog } from './member-create-dialog';

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status });

describe('member-create-dialog', () => {
  let posted: Record<string, unknown>[];
  let pending: {
    kind: string;
    id: string;
    email: string;
    tool_set_name: string | null;
  }[];
  let refusal: Record<string, unknown> | null;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    posted = [];
    pending = [];
    refusal = null;
    setConsoleSession({
      enabled: true,
      permissions: ['manage_users', 'view_users'],
      cache: new ConsoleReadCache({ user: 'u', account: 'a', permission: 'p' }),
    } as never);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/tool-sets/mine')) return json({ can_manage: true });
      if (url.endsWith('/tool-sets'))
        return json([{ id: 'set-1', name: 'Engineers', members: [] }]);
      if (url.includes('/people?')) return json({ items: pending });
      if (url.endsWith('/users')) {
        posted.push(JSON.parse(String(init?.body)));
        if (refusal) return json({ detail: refusal }, 409);
        return json({ id: 'new' }, 201);
      }
      return json({});
    });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  const type = (
    el: MemberCreateDialog,
    index: number,
    value: string
  ): HTMLInputElement => {
    const input = el.shadowRoot!.querySelectorAll('input')[index]!;
    input.value = value;
    input.dispatchEvent(new Event('input'));
    input.dispatchEvent(new Event('change'));
    return input;
  };
  const create = async (el: MemberCreateDialog): Promise<void> => {
    type(el, 0, 'noor_h');
    type(el, 3, 'synthetic-pass-1');
    el.shadowRoot!.querySelector<HTMLElement>(
      'sl-button[variant=primary]'
    )!.click();
    await waitUntil(() => posted.length === 1);
  };

  it('keeps the address and names the access of the pending invitation', async () => {
    const el = await fixture<MemberCreateDialog>(
      html`<member-create-dialog
        .draft=${{ email: 'noor@example.com', invitation: { id: 'inv-1', access: 'Member · Engineers' } }}
      ></member-create-dialog>`
    );
    expect(el.shadowRoot!.querySelectorAll('input')[1]!.value).to.equal(
      'noor@example.com'
    );
    expect(
      el.shadowRoot!.querySelector('[data-testid=invited-access]')!.textContent
    ).to.contain('Member · Engineers');
    expect(el.shadowRoot!.querySelector('select')).to.equal(null);
    await create(el);
    expect(posted[0]).to.include({
      email: 'noor@example.com',
      invitation_id: 'inv-1',
    });
    expect(posted[0]).to.not.have.any.keys('tool_set_id', 'no_tools');
  });

  it('finds a pending invitation when its address is typed', async () => {
    pending = [
      {
        kind: 'invitation',
        id: 'inv-2',
        email: 'Noor@example.com',
        tool_set_name: 'Support tools',
      },
    ];
    const el = await fixture<MemberCreateDialog>(
      html`<member-create-dialog></member-create-dialog>`
    );
    type(el, 1, 'noor@example.com');
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('[data-testid=invited-access]')
        ?.textContent?.includes('Support tools')
    );
    await create(el);
    expect(posted[0]!.invitation_id).to.equal('inv-2');
  });

  const text = (el: MemberCreateDialog) =>
    el.shadowRoot!.querySelector('[role=alert]')?.textContent?.trim() ?? '';
  const press = (el: MemberCreateDialog) =>
    el
      .shadowRoot!.querySelector<HTMLElement>('sl-button[variant=primary]')!
      .click();

  for (const [reason, message] of [
    ['cancelled', 'The invitation was cancelled.'],
    ['expired', 'The invitation has expired.'],
    ['accepted', 'The invitation was already accepted.'],
    ['other_address', 'The invitation is for another address.'],
    ['not_found', 'The invitation is no longer available.'],
  ])
    it(`asks for the tools when the invitation ended (${reason})`, async () => {
      const created = sinon.spy();
      const el = await fixture<MemberCreateDialog>(
        html`<member-create-dialog
          .draft=${{
            email: 'noor@example.com',
            invitation: { id: 'inv-1', access: 'Member · Engineers' },
          }}
          @member-created=${created}
        ></member-create-dialog>`
      );
      refusal = { code: 'invitation_not_pending', reason, message };
      await create(el);
      await waitUntil(() => text(el).includes(message));
      expect(text(el)).to.contain('No account was created.');
      expect(created.called).to.equal(false);
      expect(el.shadowRoot!.querySelector('[data-testid=invited-access]')).to
        .not.exist;

      // Nothing is chosen for the person, least of all everything.
      const select = el.shadowRoot!.querySelector('select')!;
      expect(select.value).to.equal('choose');
      refusal = null;
      press(el);
      await el.updateComplete;
      expect(text(el)).to.equal('Choose which tools they get.');
      expect(posted).to.have.length(1);

      select.value = 'set-1';
      select.dispatchEvent(new Event('change'));
      press(el);
      await waitUntil(() => created.called);
      expect(posted[1]).to.include({
        invitation_id: null,
        tool_set_id: 'set-1',
      });
    });

  for (const tools of ['', 'set-1'])
    it(`shows an invitation that appeared (${tools || 'no tool set chosen'})`, async () => {
      const el = await fixture<MemberCreateDialog>(
        html`<member-create-dialog
          .draft=${{ email: 'noor@example.com' }}
        ></member-create-dialog>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('select'));
      const select = el.shadowRoot!.querySelector('select')!;
      select.value = tools;
      select.dispatchEvent(new Event('change'));
      pending = [
        {
          kind: 'invitation',
          id: 'inv-3',
          email: 'noor@example.com',
          tool_set_name: 'Support tools',
        },
      ];
      refusal = { code: 'invitation_pending', invitation_id: 'inv-3' };
      await create(el);
      expect(posted[0]!.invitation_id).to.equal(null);
      await waitUntil(() => text(el).includes('invited in the meantime'));
      expect(
        el.shadowRoot!.querySelector('[data-testid=invited-access]')!
          .textContent
      ).to.contain('Support tools');
      refusal = null;
      press(el);
      await waitUntil(() => posted.length === 2);
      expect(posted[1]!.invitation_id).to.equal('inv-3');
      expect(posted[1]).to.not.have.any.keys('tool_set_id', 'no_tools');
    });

  it('asks which tools a person without an invitation gets', async () => {
    const el = await fixture<MemberCreateDialog>(
      html`<member-create-dialog
        .draft=${{ email: 'noor@example.com' }}
      ></member-create-dialog>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('select'));
    const select = el.shadowRoot!.querySelector('select')!;
    expect(select.selectedOptions[0]!.textContent!.trim()).to.equal(
      'Everything the account allows'
    );
    select.value = 'set-1';
    select.dispatchEvent(new Event('change'));
    await create(el);
    expect(posted[0]!.tool_set_id).to.equal('set-1');
  });
});
