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
  let pending: { email: string; tool_set_name: string | null }[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    posted = [];
    pending = [];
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
        .draft=${{ email: 'noor@example.com', access: 'Member · Engineers' }}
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
    expect(posted[0]).to.include({ email: 'noor@example.com' });
    expect(posted[0]).to.not.have.any.keys('tool_set_id', 'no_tools');
  });

  it('finds a pending invitation when its address is typed', async () => {
    pending = [{ email: 'Noor@example.com', tool_set_name: 'Support tools' }];
    const el = await fixture<MemberCreateDialog>(
      html`<member-create-dialog></member-create-dialog>`
    );
    type(el, 1, 'noor@example.com');
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('[data-testid=invited-access]')
        ?.textContent?.includes('Support tools')
    );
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
