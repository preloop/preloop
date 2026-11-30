import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import './next-steps-card';
import type { NextStepsCard } from './next-steps-card';
import type { ResolvedStep } from '../utils/guide-steps';

function step(id: string, overrides: Partial<ResolvedStep> = {}): ResolvedStep {
  return {
    id,
    kind: 'setup',
    label: `Label ${id}`,
    reason: `Reason ${id}.`,
    done: false,
    skipped: false,
    fingerprint: '1',
    target: { href: `/console/${id}` },
    ...overrides,
  };
}

const STEPS: ResolvedStep[] = [
  step('fix-a', { kind: 'fix' }),
  step('setup-b'),
  step('setup-c', { done: true }),
  step('setup-d', { target: { action: 'open-budget-limits' } }),
  step('grow-e', { kind: 'grow', skipped: true }),
  step('grow-f', { kind: 'grow' }),
];

async function mount(
  steps: ResolvedStep[] = STEPS,
  expanded = false,
  skippable = true
): Promise<NextStepsCard> {
  return fixture(
    html`<next-steps-card
      .steps=${steps}
      ?expanded=${expanded}
      ?skippable=${skippable}
    ></next-steps-card>`
  );
}

const rows = (el: NextStepsCard) => [
  ...el.shadowRoot!.querySelectorAll<HTMLElement>('.next-step'),
];
const rowIds = (el: NextStepsCard) => rows(el).map((row) => row.dataset.step);
const toggle = (el: NextStepsCard) =>
  el.shadowRoot!.querySelector<HTMLElement>('.next-steps-toggle')!;

describe('next-steps-card', () => {
  // Protects AC 14: three rows at most when collapsed.
  it('caps the collapsed list at three open steps', async () => {
    const el = await mount();
    expect(rowIds(el)).to.deep.equal(['fix-a', 'setup-b', 'setup-d']);
  });

  // Protects AC 14: a done or skipped step never takes a collapsed row.
  it('shows no done or skipped steps collapsed', async () => {
    const el = await mount();
    expect(el.shadowRoot!.querySelector('.next-step.done')).to.not.exist;
    expect(el.shadowRoot!.querySelector('.next-step.skipped')).to.not.exist;
  });

  // Protects AC 14 and AC 27: "Show all (n)" expands to n rows, and the
  // footer counts progress in both states. Rejects a count that leaves out
  // done or skipped steps.
  it('expands to every step and states the progress', async () => {
    const el = await mount();
    expect(toggle(el).textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Show all (6) · 1 of 6 done'
    );
    toggle(el).click();
    await el.updateComplete;
    expect(rows(el)).to.have.length(6);
    expect(el.shadowRoot!.querySelector('.next-step.done')).to.exist;
    expect(el.shadowRoot!.querySelector('.next-step.skipped')).to.exist;
    expect(toggle(el).textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Show fewer · 1 of 6 done'
    );
    const none = await mount([step('setup-x')]);
    expect(toggle(none).textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Show all (1) · 0 of 1 done'
    );
  });

  // Protects AC 18 at the component: Skip names its step.
  it('emits guide-step-skip with the step id', async () => {
    const el = await mount();
    const skip = rows(el)[0].querySelector<HTMLElement>('.next-step-skip')!;
    setTimeout(() => skip.click());
    const event = await oneEvent(el, 'guide-step-skip');
    expect(event.detail).to.deep.equal({ id: 'fix-a' });
  });

  it('emits guide-step-unskip from "Undo skip" when expanded', async () => {
    const el = await mount(STEPS, true);
    const undo = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-step="grow-e"] .next-step-unskip'
    )!;
    expect(undo.textContent!.trim()).to.equal('Undo skip');
    setTimeout(() => undo.click());
    const event = await oneEvent(el, 'guide-step-unskip');
    expect(event.detail).to.deep.equal({ id: 'grow-e' });
  });

  // An older server keeps no skips, so the card offers none. Rejects an x
  // on every row that does nothing when clicked.
  it('draws no Skip control when skipping is not available', async () => {
    const el = await mount(STEPS, true, false);
    expect(el.shadowRoot!.querySelector('.next-step-skip')).to.not.exist;
    expect(el.shadowRoot!.querySelector('.next-step-unskip')).to.not.exist;
  });

  // Protects AC 19 at the component: the X only asks; the host confirms.
  it('emits next-steps-hide from the card X', async () => {
    const el = await mount();
    const hide = el.shadowRoot!.querySelector<HTMLElement>('.next-steps-hide')!;
    setTimeout(() => hide.click());
    await oneEvent(el, 'next-steps-hide');
    expect(el.isConnected).to.be.true;
  });

  // An action target is a button that tells the host which action, not a
  // link to nowhere. Rejects an <a href="#"> for the budget dialog.
  it('renders an action target as a button carrying the target', async () => {
    const el = await mount();
    const link = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-step="setup-d"] .next-step-link'
    )!;
    expect(link.tagName).to.equal('BUTTON');
    setTimeout(() => link.click());
    const event = await oneEvent(el, 'guide-step-open');
    expect(event.detail).to.deep.equal({
      id: 'setup-d',
      target: { action: 'open-budget-limits' },
    });
    expect(
      el
        .shadowRoot!.querySelector('[data-step="setup-b"] a.next-step-link')
        ?.getAttribute('href')
    ).to.equal('/console/setup-b');
  });

  // Protects AC 26 at the component, and the controls' accessible names.
  it('renders the reason under each label and names every control', async () => {
    const el = await mount();
    const first = rows(el)[0];
    expect(first.querySelector('.next-step-reason')!.textContent).to.equal(
      'Reason fix-a.'
    );
    expect(
      first.querySelector('.next-step-skip')!.getAttribute('label')
    ).to.equal('Skip Label fix-a');
    expect(
      el.shadowRoot!.querySelector('.next-steps-hide')!.getAttribute('label')
    ).to.equal('Hide Next steps');
    expect(toggle(el).getAttribute('aria-expanded')).to.equal('false');
  });
});
