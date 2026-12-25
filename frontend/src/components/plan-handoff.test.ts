import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import type { PlanStep } from '../console-plan-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PlanHandoff } from './plan-handoff';
import './plan-handoff';
import './plan-step-dialogs';
import './invite-person';
import type { PlanStepDialogs } from './plan-step-dialogs';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const step: PlanStep = {
  key: 'agents',
  state: 'todo',
  evidence: 'No device reports yet.',
  href: null,
  facts: {},
  revision: 3,
  owner: { id: 'u-1', name: 'Jane Doe' },
};

describe('Hand off', () => {
  let people: {
    id: string;
    name: string;
    email: string;
    eligible?: boolean;
  }[];
  const searches: URLSearchParams[] = [];
  let assign: () => Response;
  const patches: Record<string, unknown>[] = [];

  const mount = async (): Promise<PlanHandoff> => {
    const view = await fixture<PlanHandoff>(
      html`<plan-handoff .step=${step} open canInvite></plan-handoff>`
    );
    await waitUntil(() =>
      view.shadowRoot!.querySelector('li[role="option"], .need[role="status"]')
    );
    return view;
  };
  const root = (view: PlanHandoff) => view.shadowRoot!;
  const primary = (view: PlanHandoff) =>
    root(view).querySelector<HTMLElement & { disabled: boolean }>(
      'sl-button[variant="primary"]'
    )!;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    patches.length = 0;
    people = [
      { id: 'u-2', name: 'Alex Example', email: 'alex@example.com' },
      { id: 'u-3', name: 'Sam Example', email: 'sam@example.com' },
    ];
    assign = () => json({ team: null });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PATCH') {
        patches.push(JSON.parse(String(init.body)));
        return assign();
      }
      if (url.pathname.endsWith('/invitations/issued-id'))
        return json({
          id: 'issued-id',
          email: 'confirmed@example.com',
          status: 'pending',
        });
      searches.push(url.searchParams);
      const q = url.searchParams.get('q') ?? '';
      return json({
        people: people.filter((p) =>
          p.name.toLowerCase().includes(q.toLowerCase())
        ),
        next_offset: null,
      });
    });
  });

  afterEach(() => {
    sessionStorage.clear();
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('names the step, its need and the current owner', async () => {
    const view = await mount();
    const need = root(view).querySelector('.need')!.textContent!;
    expect(need).to.contain('Onboard agents');
    expect(need).to.contain('Current owner: Jane Doe');
    expect(primary(view).disabled).to.be.true;
  });

  it('marks the signed-in person by ID in the roster', async () => {
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        scope: 'test',
        account: 'account-1',
        person: 'u-1',
        effectivePerson: 'u-3',
        accessRevision: '1',
      }),
    });
    const view = await mount();
    const [other, self] = root(view).querySelectorAll('li[role="option"]');
    expect(other.textContent).not.to.contain('· you');
    expect(self.textContent).to.contain('· you');
    expect(self.getAttribute('aria-disabled')).to.equal('false');
  });

  it('previews the consequence and assigns exactly once', async () => {
    const view = await mount();
    root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
    await view.updateComplete;
    expect(
      root(view)
        .querySelector('.summary')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal(
      'Alex Example will receive this step in Inbox. Their access stays the same.'
    );
    const saved = new Promise((resolve) =>
      view.addEventListener('plan-saved', resolve, { once: true })
    );
    primary(view).click();
    await saved;
    expect(patches).to.deep.equal([
      { action: 'hand_off', revision: 3, owner_id: 'u-2' },
    ]);
  });

  it('reaches people by keyboard', async () => {
    const view = await mount();
    const input = root(view).querySelector<HTMLInputElement>('#person')!;
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
    await view.updateComplete;
    expect(input.getAttribute('aria-activedescendant')).to.equal('person-1');
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    await view.updateComplete;
    expect(root(view).querySelector('.summary')!.textContent).to.contain(
      'Sam Example'
    );
  });

  it('requires another review after a concurrent change', async () => {
    assign = () => json({ detail: { message: 'x' } }, 409);
    const view = await mount();
    root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
    await view.updateComplete;
    primary(view).click();
    await waitUntil(() => root(view).querySelector('.error'));
    expect(root(view).querySelector('.error')!.textContent).to.contain(
      'This step changed.'
    );
    expect(primary(view).disabled).to.be.true;
  });

  it('explains why a recipient cannot take the step', async () => {
    const view = await mount();
    root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
    await view.updateComplete;
    assign = () => json({ detail: 'Choose someone in this account.' }, 422);
    primary(view).click();
    await waitUntil(() =>
      root(view).querySelector('.error')?.textContent?.includes('more access')
    );
  });

  it('offers Retry without a second send when delivery fails', async () => {
    assign = () => json({ detail: 'down' }, 500);
    const view = await mount();
    root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
    await view.updateComplete;
    primary(view).click();
    await waitUntil(() => root(view).querySelector('.error'));
    expect(root(view).querySelector('.error')!.textContent).to.contain(
      'Could not deliver the assignment.'
    );
    expect(primary(view).textContent!.trim()).to.equal('Retry');
    expect(patches).to.have.length(1);
  });

  it('keeps the sent invitation separate until the editor confirms Hand off', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: ['invite_users'], cache });
    const host = await fixture<PlanStepDialogs>(
      html`<plan-step-dialogs></plan-step-dialogs>`
    );
    // Closed dialogs take no box, so a column with gaps shows none for them.
    for (const name of ['plan-handoff', 'plan-handback', 'plan-skip'])
      expect(
        getComputedStyle(host.shadowRoot!.querySelector(name)!).display
      ).to.equal('contents');
    host.dispatchEvent(new CustomEvent('plan-handoff', { detail: step }));
    await host.updateComplete;
    const handoff = host.shadowRoot!.querySelector('plan-handoff')!;
    const input =
      handoff.shadowRoot!.querySelector<HTMLInputElement>('#person')!;
    input.value = 'first@example.com';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => handoff.shadowRoot!.querySelector('button.more'));
    handoff.shadowRoot!.querySelector<HTMLElement>('button.more')!.click();
    await waitUntil(() => host.shadowRoot!.querySelector('invite-person'));
    const form = host.shadowRoot!.querySelector('invite-person')!;
    expect(form.initialEmail).to.equal('first@example.com');
    form.dispatchEvent(
      new CustomEvent('invite-person-sent', {
        detail: { id: 'invite-2', email: 'edited@example.com' },
      })
    );
    form.dispatchEvent(new CustomEvent('invite-person-closed'));
    await host.updateComplete;
    await handoff.updateComplete;
    expect(root(handoff).querySelector('.summary')!.textContent).to.contain(
      'edited@example.com'
    );
    expect(patches).to.be.empty;
    primary(handoff).click();
    await waitUntil(() => patches.length === 1);
    expect(patches[0]).to.eql({
      action: 'hand_off',
      revision: 3,
      invitation_id: 'invite-2',
    });
    cache.dispose();
    await host.updateComplete;
    expect(host.shadowRoot!.querySelector('invite-person')).to.equal(null);
  });

  it('offers an invitation first when nobody matches an email', async () => {
    const view = await mount();
    const input = root(view).querySelector<HTMLInputElement>('#person')!;
    input.value = 'new.person@example.com';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => root(view).querySelector('button.more'));
    const invited = new Promise<CustomEvent>((resolve) =>
      view.addEventListener('plan-invite', (e) => resolve(e as CustomEvent), {
        once: true,
      })
    );
    root(view).querySelector<HTMLElement>('button.more')!.click();
    expect((await invited).detail.email).to.equal('new.person@example.com');
    expect(patches).to.have.length(0);
  });

  it('requires fresh confirmation if the owner changed during interruption', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'a',
      person: 'p',
      effectivePerson: 'p',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['invite_users', 'view_users'],
      cache,
    });
    sessionStorage.setItem(
      'plan.invite.current.1.agents',
      JSON.stringify({ id: 'issued-id', revision: 2 })
    );
    const host = await fixture<PlanStepDialogs>(
      html`<plan-step-dialogs></plan-step-dialogs>`
    );
    host.dispatchEvent(new CustomEvent('plan-handoff', { detail: step }));
    const view = host.shadowRoot!.querySelector('plan-handoff')!;
    await waitUntil(() =>
      root(view)
        .querySelector('.summary')
        ?.textContent?.includes('This step changed')
    );
    expect(patches).to.be.empty;
    primary(view).click();
    await waitUntil(() => patches.length === 1);
    expect(patches[0]).to.eql({
      action: 'hand_off',
      revision: step.revision,
      invitation_id: 'issued-id',
    });
  });

  it('recovers only the returned ID after interruption without resending mail', async () => {
    const cache = new ConsoleReadCache({
      scope: 'test',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['invite_users', 'view_users'],
      cache,
    });
    const host = await fixture<PlanStepDialogs>(
      html`<plan-step-dialogs></plan-step-dialogs>`
    );
    host.dispatchEvent(new CustomEvent('plan-handoff', { detail: step }));
    await host.updateComplete;
    host.dispatchEvent(
      new CustomEvent('plan-invite', {
        detail: { step, email: 'draft@example.com' },
      })
    );
    await host.updateComplete;
    const form = host.shadowRoot!.querySelector('invite-person')!;
    form.dispatchEvent(
      new CustomEvent('invite-person-sent', {
        detail: { id: 'issued-id', email: 'confirmed@example.com' },
      })
    );
    expect(JSON.stringify(sessionStorage)).not.to.contain('@');
    host.remove();
    const again = await fixture<PlanStepDialogs>(
      html`<plan-step-dialogs></plan-step-dialogs>`
    );
    again.dispatchEvent(new CustomEvent('plan-handoff', { detail: step }));
    const view = again.shadowRoot!.querySelector('plan-handoff')!;
    await waitUntil(() =>
      root(view)
        .querySelector('.summary')
        ?.textContent?.includes('confirmed@example.com')
    );
    expect(patches).to.be.empty;
    assign = () => json({}, 503);
    primary(view).click();
    await waitUntil(() => root(view).querySelector('.error'));
    assign = () => json({ team: null });
    primary(view).click();
    await waitUntil(() => patches.length === 2);
    expect(patches[0]).to.eql({
      action: 'hand_off',
      revision: 3,
      invitation_id: 'issued-id',
    });
    expect(patches[1]).to.eql(patches[0]);
    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some(
          (c) =>
            c.args[1]?.method === 'POST' &&
            String(c.args[0]).endsWith('/invitations')
        )
    ).to.be.false;
  });

  describe('who can take the step, and the receipt', () => {
    const controls: PlanStep = { ...step, key: 'controls', revision: 5 };

    it('lists a person without access, marked, and never chooses them', async () => {
      people = [
        {
          id: 'u-2',
          name: 'Priya Example',
          email: 'p@example.com',
          eligible: true,
        },
        {
          id: 'u-3',
          name: 'Tom Example',
          email: 't@example.com',
          eligible: false,
        },
      ];
      const view = await fixture<PlanHandoff>(
        html`<plan-handoff .step=${controls} open></plan-handoff>`
      );
      await waitUntil(() => root(view).querySelector('li[role="option"]'));
      expect(searches.at(-1)!.get('step')).to.equal('controls');
      const [priya, tom] = [
        ...root(view).querySelectorAll<HTMLElement>('li[role="option"]'),
      ];
      expect(tom.getAttribute('aria-disabled')).to.equal('true');
      expect(tom.textContent!.replace(/\s+/g, ' ')).to.contain(
        'Needs more access: cannot change rules'
      );
      expect(priya.querySelector('.missing')).to.equal(null);
      tom.click();
      await view.updateComplete;
      expect(root(view).querySelector('.summary')).to.equal(null);
      expect(primary(view).disabled).to.be.true;
      const input = root(view).querySelector<HTMLInputElement>('#person')!;
      const key = (k: string) =>
        input.dispatchEvent(new KeyboardEvent('keydown', { key: k }));
      key('ArrowDown');
      key('ArrowDown');
      await view.updateComplete;
      expect(tom.getAttribute('aria-selected')).to.equal('true');
      key('Enter');
      await view.updateComplete;
      expect(root(view).querySelector('.summary')).to.equal(null);
      expect(primary(view).disabled).to.be.true;
    });

    it('shows a receipt with Copy link and Done after handing to a member', async () => {
      assign = () =>
        json({
          team: {
            steps: [{ ...step, owner: { id: 'u-2', name: 'Alex Updated' } }],
          },
        });
      const view = await mount();
      root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
      await view.updateComplete;
      primary(view).click();
      await waitUntil(() => root(view).querySelector('.receipt'));
      expect(root(view).querySelector('.need')!.textContent).to.contain(
        'Current owner: Alex Updated'
      );
      expect(
        root(view)
          .querySelector('.receipt')!
          .textContent!.replace(/\s+/g, ' ')
          .trim()
      ).to.equal(
        'Handed to Alex Updated. It is in their Inbox now. Their access stays the same.'
      );
      const write = sinon.stub().resolves();
      sinon.stub(navigator, 'clipboard').value({ writeText: write });
      const buttons = [
        ...root(view).querySelectorAll<HTMLElement>('sl-button'),
      ];
      expect(buttons.map((b) => b.textContent!.trim())).to.deep.equal([
        'Copy link',
        'Done',
      ]);
      buttons[0].click();
      await waitUntil(() => write.called);
      expect(write.firstCall.args[0]).to.equal(
        `${location.origin}/console/plan#agents`
      );
      const closed = new Promise((resolve) =>
        view.addEventListener('plan-dialog-close', resolve, { once: true })
      );
      buttons[1].click();
      await closed;
    });

    it('says an invited person gets the step on acceptance', async () => {
      const cache = new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      });
      setConsoleSession({
        enabled: true,
        permissions: ['invite_users'],
        cache,
      });
      const host = await fixture<PlanStepDialogs>(
        html`<plan-step-dialogs></plan-step-dialogs>`
      );
      host.dispatchEvent(new CustomEvent('plan-handoff', { detail: step }));
      await host.updateComplete;
      const handoff = host.shadowRoot!.querySelector('plan-handoff')!;
      const input =
        handoff.shadowRoot!.querySelector<HTMLInputElement>('#person')!;
      input.value = 'new@example.com';
      input.dispatchEvent(new Event('input'));
      await waitUntil(() => handoff.shadowRoot!.querySelector('button.more'));
      handoff.shadowRoot!.querySelector<HTMLElement>('button.more')!.click();
      await waitUntil(() => host.shadowRoot!.querySelector('invite-person'));
      const form = host.shadowRoot!.querySelector('invite-person')!;
      form.dispatchEvent(
        new CustomEvent('invite-person-sent', {
          detail: { id: 'invite-9', email: 'new@example.com' },
        })
      );
      form.dispatchEvent(new CustomEvent('invite-person-closed'));
      await host.updateComplete;
      await handoff.updateComplete;
      primary(handoff).click();
      await waitUntil(() => root(handoff).querySelector('.receipt'));
      expect(
        root(handoff)
          .querySelector('.receipt')!
          .textContent!.replace(/\s+/g, ' ')
          .trim()
      ).to.equal(
        'new@example.com gets this step when they accept. Until then it stays with Jane Doe.'
      );
      cache.dispose();
    });
  });
});
