import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import type { PlanStep } from '../console-plan-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PlanHandoff } from './plan-handoff';
import './plan-handoff';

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
  let people: { id: string; name: string; email: string }[];
  let assign: () => Response;
  const patches: Record<string, unknown>[] = [];

  const mount = async (): Promise<PlanHandoff> => {
    const view = await fixture<PlanHandoff>(
      html`<plan-handoff .step=${step} open></plan-handoff>`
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

  it('explains a concurrent change and a refused recipient', async () => {
    assign = () => json({ detail: { message: 'x' } }, 409);
    const view = await mount();
    root(view).querySelector<HTMLElement>('li[role="option"]')!.click();
    await view.updateComplete;
    primary(view).click();
    await waitUntil(() => root(view).querySelector('.error'));
    expect(root(view).querySelector('.error')!.textContent).to.contain(
      'This step changed. Review it again.'
    );
    assign = () => json({ detail: 'Choose someone in this account.' }, 422);
    primary(view).click();
    await waitUntil(() =>
      root(view).querySelector('.error')!.textContent!.includes('more access')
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
});
