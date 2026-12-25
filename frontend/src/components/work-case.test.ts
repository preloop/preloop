import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import './work-case';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { CHAIN_LABELS, type WorkCase } from './work-case';
import type { CaseRecord } from '../work-case-api';

const record: CaseRecord = {
  retention_days: 365,
  retention_class: 'approvals',
  can_open: true,
  events: [],
  more: false,
  missing: false,
  href: '/console/audit?approval_id=req-1',
};

const links = [
  {
    kind: 'agent',
    id: 'a-1',
    label: 'Example agent',
    href: '/console/agents/a-1',
  },
  {
    kind: 'rule',
    id: 'r-1',
    label: 'Refunds over 100',
    href: '/console/rules',
  },
];

function labels(el: WorkCase): string[] {
  return [...el.shadowRoot!.querySelectorAll('.step .eyebrow')].map((node) =>
    node.textContent!.trim()
  );
}

describe('work-case', () => {
  afterEach(async () => {
    await setViewport({ width: 1440, height: 900 });
  });

  it('puts the cause of a failure under the title on every screen', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="Nightly check failed."
        cause="The model provider refused the key."
      ></work-case>`
    );
    const cause = el.shadowRoot!.querySelector<HTMLElement>('.cause')!;
    expect(cause.textContent).to.equal('The model provider refused the key.');
    expect(cause.getBoundingClientRect().height).to.be.greaterThan(0);
    expect(cause.getBoundingClientRect().bottom).to.be.lessThan(400);
    await setViewport({ width: 1440, height: 900 });
    expect(cause.getBoundingClientRect().height).to.be.greaterThan(0);
    expect(cause.getBoundingClientRect().bottom).to.be.lessThan(400);
  });

  it('paints the chain labels, title and chip slots before any data', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        crumb="Inbox"
        crumbHref="/console/approvals"
        loading
      ></work-case>`
    );
    expect(labels(el)).to.deep.equal(CHAIN_LABELS.approval);
    expect(el.shadowRoot!.querySelector('h1 .stroke')).to.exist;
    expect(el.shadowRoot!.querySelector('.facts .stroke')).to.exist;
    expect(el.shadowRoot!.querySelector('sl-spinner')).not.to.exist;
    expect(
      el.shadowRoot!.querySelector('.page-crumb a')!.getAttribute('href')
    ).to.equal('/console/approvals');
  });

  it('keeps the approval and run step order and ends with the record line', async () => {
    for (const kind of ['approval', 'run'] as const) {
      const steps = CHAIN_LABELS[kind]
        .filter((label) => label !== 'Record')
        .map((label) => ({ id: label, label, body: label + ' body' }));
      const el = await fixture<WorkCase>(
        html`<work-case
          kind=${kind}
          heading="A case"
          chip="Held"
          chipTone="warn"
          .steps=${steps}
          .record=${record}
        ></work-case>`
      );
      expect(labels(el)).to.deep.equal(CHAIN_LABELS[kind]);
      const recordLine = el.shadowRoot!.querySelector('[data-step="record"]')!;
      expect(recordLine.textContent).to.include('Kept for 1 year');
      expect(recordLine.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/audit?approval_id=req-1'
      );
      expect(el.shadowRoot!.querySelectorAll('sl-badge')).to.have.length(1);
    }
  });

  it('draws no chain on a session and offers a slot for the reader', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="session"
        heading="Check refund retries"
        chip="Live"
        .record=${record}
      >
        <div slot="reader" id="reader">turns</div>
      </work-case>`
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;
    const slot = el.shadowRoot!.querySelector<HTMLSlotElement>(
      'slot[name="reader"]'
    )!;
    expect(slot.assignedElements()[0]!.id).to.equal('reader');
    el.loading = true;
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelectorAll('[data-skeleton-row]')
    ).to.have.length(3);
    el.loading = false;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-skeleton-row]')).to.equal(null);
    // With the side panel shown its Record block states retention.
    expect(el.shadowRoot!.querySelector('[data-testid="record-line"]')).to.not
      .exist;
    // The compact window has no side panel, so the line returns.
    el.compact = true;
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="record-line"]')!.textContent
    ).to.include('Kept for 1 year');
  });

  it('says when nothing names the case and when the record needs audit access', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        .record=${{ ...record, missing: true }}
      ></work-case>`
    );
    expect(el.shadowRoot!.textContent).to.include(
      'No audit events name this case yet.'
    );
    el.record = { ...record, can_open: false, href: null };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="record-link"]')).not.to
      .exist;
    expect(el.shadowRoot!.textContent).to.include('Audit log access is needed');
  });

  it('lists the visible objects on the right and folds them below 1100 px', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case kind="approval" heading="x" .links=${links}></work-case>`
    );
    const side = el.shadowRoot!.querySelector('[data-testid="in-this-case"]')!;
    expect(side.tagName).to.equal('SECTION');
    expect(
      [...side.querySelectorAll('a')].map((a) => a.textContent!.trim())
    ).to.deep.equal(['Example agent', 'Refunds over 100']);

    await setViewport({ width: 820, height: 900 });
    const medium = await fixture<WorkCase>(
      html`<work-case kind="approval" heading="x" .links=${links}></work-case>`
    );
    const folded = medium.shadowRoot!.querySelector(
      '[data-testid="in-this-case"]'
    )!;
    expect(folded.tagName).to.equal('DETAILS');
    expect((folded as HTMLDetailsElement).open).to.be.false;
  });

  it('uses 44 px targets below 768 px', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        crumb="Runs"
        crumbHref="/console/runs"
        .links=${links}
        .tabs=${[
          { id: 'timeline', label: 'Timeline' },
          { id: 'logs', label: 'Logs' },
        ]}
        tab="timeline"
      ></work-case>`
    );
    const summary = el.shadowRoot!.querySelector('details.side > summary')!;
    expect(summary.getBoundingClientRect().height).to.be.at.least(44);
    const tab = el.shadowRoot!.querySelector('nav.page-tabs button')!;
    expect(tab.getBoundingClientRect().height).to.be.at.least(44);
    // A button drawn inside a step and the error banner's Retry.
    el.steps = [
      {
        id: 'calls',
        label: 'Calls',
        body: html`<sl-button size="small" variant="text"
          >Inspect model reply</sl-button
        >`,
      },
    ];
    el.error = 'Case details could not load.';
    el.retry = () => {};
    await el.updateComplete;
    const inspect = el.shadowRoot!.querySelector('.chain sl-button')!;
    await (inspect as HTMLElement & { updateComplete: Promise<unknown> })
      .updateComplete;
    expect(
      inspect
        .shadowRoot!.querySelector('[part~="base"]')!
        .getBoundingClientRect().height
    ).to.be.at.least(44);
    const retry = el.shadowRoot!.querySelector('.notice button')!;
    expect(retry.getBoundingClientRect().height).to.be.at.least(44);
    expect(retry.getBoundingClientRect().width).to.be.at.least(44);
  });

  it('moves between tabs by keyboard and reports the choice', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        tab="timeline"
        .tabs=${[
          { id: 'timeline', label: 'Timeline' },
          { id: 'output', label: 'Output' },
          { id: 'logs', label: 'Logs' },
        ]}
      ></work-case>`
    );
    const first = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-tab="timeline"]'
    )!;
    first.focus();
    const event = oneEvent(el, 'case-tab');
    first.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })
    );
    expect((await event).detail.tab).to.equal('logs');
    await el.updateComplete;
    expect(el.shadowRoot!.activeElement?.getAttribute('data-tab')).to.equal(
      'logs'
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;
  });

  it('shows no access without any case data and an error with retry', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        crumb="Inbox"
        noAccess="This request is unavailable to you."
      ></work-case>`
    );
    expect(el.shadowRoot!.querySelector('h1')!.textContent).to.equal(
      'This request is unavailable to you.'
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;

    let retried = 0;
    const failed = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        heading="x"
        error="The latest decision is unavailable."
        .retry=${() => retried++}
      ></work-case>`
    );
    failed
      .shadowRoot!.querySelector<HTMLButtonElement>('[role="alert"] button')!
      .click();
    expect(retried).to.equal(1);
  });

  it('takes focus from the page body once its title loads', async () => {
    (document.activeElement as HTMLElement | null)?.blur();
    const el = await fixture<WorkCase>(
      html`<work-case kind="run" loading></work-case>`
    );
    expect(document.activeElement).to.equal(document.body);
    el.heading = 'Check refund retries';
    el.loading = false;
    await el.updateComplete;
    expect(el.shadowRoot!.activeElement?.tagName).to.equal('H1');
  });

  it('leaves focus a person already placed while the case loaded', async () => {
    const input = document.createElement('input');
    document.body.append(input);
    input.focus();
    const el = await fixture<WorkCase>(
      html`<work-case kind="session" loading></work-case>`
    );
    el.heading = 'Check refund retries';
    await el.updateComplete;
    expect(document.activeElement).to.equal(input);
    expect(el.shadowRoot!.activeElement).to.equal(null);
    input.remove();
  });

  it('says a failed read failed, not that nothing is visible', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case kind="run" heading="x" recordFailed></work-case>`
    );
    const side = el.shadowRoot!.querySelector('[data-testid="in-this-case"]')!;
    expect(side.textContent).to.include('Case details could not load');
    expect(side.textContent).not.to.include('visible to you');
    expect(
      el.shadowRoot!.querySelector('[data-testid="record-line"]')
    ).to.equal(null);
  });

  it('focuses its title for focus return', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case kind="run" heading="A run"></work-case>`
    );
    el.focusHeading();
    expect(el.shadowRoot!.activeElement?.tagName).to.equal('H1');
  });
});

describe('work-case long titles', () => {
  const LONG =
    'api · Please look through the failing integration suite, find out why ' +
    'the retry budget is exhausted on the second attempt, propose a fix ' +
    'with tests and explain the trade-offs of each option before changing ' +
    'anything in the shared retry helper';

  afterEach(async () => {
    await setViewport({ width: 1280, height: 800 });
  });

  it('clamps a sentence title to two lines at 390 and keeps it whole', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case kind="session" .heading=${LONG}></work-case>`
    );
    await el.updateComplete;
    await new Promise((r) => requestAnimationFrame(r));
    await el.updateComplete;
    const h1 = el.shadowRoot!.querySelector('h1')!;
    const text = h1.querySelector<HTMLElement>('.title-text')!;
    const line = parseFloat(getComputedStyle(text).lineHeight);
    expect(text.getBoundingClientRect().height).to.be.at.most(line * 2 + 1);
    // The heading keeps every word, with the tab label first.
    expect(h1.textContent!.trim()).to.equal(LONG);
    expect(h1.getAttribute('title')).to.equal(LONG);
    const toggle = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="case-title-toggle"]'
    )!;
    expect(toggle.textContent!.trim()).to.equal('Show full title');
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    expect(toggle.getAttribute('aria-controls')).to.equal('case-title');
  });

  it('shows the full title on request and folds it again', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case kind="session" .heading=${LONG}></work-case>`
    );
    await new Promise((r) => requestAnimationFrame(r));
    await el.updateComplete;
    const toggle = () =>
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        '[data-testid="case-title-toggle"]'
      )!;
    const text = el.shadowRoot!.querySelector<HTMLElement>('.title-text')!;
    const clamped = text.getBoundingClientRect().height;
    toggle().focus();
    toggle().click();
    await el.updateComplete;
    expect(text.getBoundingClientRect().height).to.be.above(clamped);
    expect(toggle().getAttribute('aria-expanded')).to.equal('true');
    expect(toggle().textContent!.trim()).to.equal('Show less');
    expect(el.shadowRoot!.activeElement).to.equal(toggle());
    toggle().click();
    await el.updateComplete;
    expect(text.getBoundingClientRect().height).to.equal(clamped);
  });

  it('offers no toggle when a short title fits', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case kind="session" heading="Fix the flaky test"></work-case>`
    );
    await new Promise((r) => requestAnimationFrame(r));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="case-title-toggle"]')
    ).to.equal(null);
    expect(el.shadowRoot!.querySelector('h1')!.hasAttribute('title')).to.equal(
      false
    );
  });

  it('folds a phone header to one line and asks for the rest on Details', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="session"
        crumb="Sessions"
        crumbHref="/console/sessions"
        heading="Fix the invoice rounding and get it reviewed by the billing team"
        chip="Live"
        .facts=${['Billing coder', 'Started 2m ago', '14 turns']}
        .tabs=${[{ id: 'live', label: 'Live' }]}
        tab="live"
      ></work-case>`
    );
    const head = el.shadowRoot!.querySelector<HTMLElement>('.page-head')!;
    const whole = head.getBoundingClientRect().height;
    el.condensed = true;
    await el.updateComplete;
    expect(head.getBoundingClientRect().height).to.be.at.most(48);
    expect(whole).to.be.above(80);
    expect(
      el.shadowRoot!.querySelector('[data-testid=case-chip]')!.checkVisibility()
    ).to.equal(true);
    const details = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid=case-expand]'
    )!;
    expect(details.getBoundingClientRect().height).to.be.at.least(44);
    el.addEventListener('case-expand', () => (el.condensed = false));
    details.click();
    await new Promise((resolve) => setTimeout(resolve));
    expect(head.getBoundingClientRect().height).to.equal(whole);
    expect(el.shadowRoot!.activeElement!.id).to.equal('case-title');
  });
});
