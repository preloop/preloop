import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './legal-hold-control';
import type { LegalHoldControl } from './legal-hold-control';
import { invalidateApiCaches } from '../api';
import { resetConfirmDialogForTests } from './confirm-dialog';

const RESOURCE = '11111111-1111-4111-8111-111111111111';

const HOLD = {
  id: 'hold-9',
  resource_type: 'approval',
  resource_id: RESOURCE,
  reason: 'incident review in progress',
  placed_by_user_id: 'user-1',
  placed_at: '2026-09-20T00:00:00Z',
  released_by_user_id: null,
  released_at: null,
  release_reason: null,
  active: true,
};

describe('LegalHoldControl', () => {
  let fetchStub: sinon.SinonStub;
  const calls: { url: string; method: string }[] = [];
  // The shared test runner may run this file after many others; a loaded
  // browser can push a Lit render past waitUntil's 1s default.
  const WAIT = { timeout: 5000 };

  function install(holds: unknown[]) {
    calls.length = 0;
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'token');
    localStorage.setItem('refreshToken', 'refresh');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      const method = String(init?.method || 'GET').toUpperCase();
      calls.push({ url, method });
      const json = (data: unknown, status = 200) =>
        new Response(JSON.stringify(data), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.includes('/auth/users/me')) {
        return json({
          username: 'operator',
          email: 'operator@example.com',
          email_verified: true,
          permissions: null,
        });
      }
      if (url.includes('/release')) {
        return json({ ...HOLD, active: false });
      }
      if (method === 'POST') {
        return json(HOLD, 201);
      }
      if (url.includes('/retention/holds')) {
        return json(holds);
      }
      return json({});
    });
  }

  afterEach(() => {
    fetchStub.restore();
    resetConfirmDialogForTests();
    localStorage.clear();
  });

  it('places a hold and shows the badge from the response', async () => {
    install([]);
    const el = await fixture<LegalHoldControl>(html`
      <legal-hold-control
        resource-type="approval"
        resource-id=${RESOURCE}
      ></legal-hold-control>
    `);
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="place-hold"]'),
      'place was not offered',
      WAIT
    );
    (
      el.shadowRoot!.querySelector('[data-testid="place-hold"]') as HTMLElement
    ).click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('sl-dialog p')?.textContent?.trim()
    ).to.match(
      /^Use a legal hold to keep this record past its retention period for a dispute or audit\./
    );
    const reason = el.shadowRoot!.querySelector(
      '[data-testid="hold-reason"]'
    ) as HTMLInputElement;
    reason.value = 'incident review in progress';
    reason.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    (
      el.shadowRoot!.querySelector(
        '[data-testid="hold-confirm"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="hold-badge"]'),
      'badge did not appear',
      WAIT
    );
    expect(calls.some((call) => call.method === 'POST')).to.equal(true);
  });

  it('keeps the placed hold when the initial lookup returns late', async () => {
    // The place button shows as soon as the profile loads, while the first
    // hold lookup can still be in flight. A slow lookup that answers "no
    // hold" after the place succeeded must not clear the new badge.
    install([]);
    let releaseLookup!: () => void;
    const lookupGate = new Promise<void>((resolve) => {
      releaseLookup = resolve;
    });
    fetchStub.restore();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      const method = String(init?.method || 'GET').toUpperCase();
      calls.push({ url, method });
      const json = (data: unknown, status = 200) =>
        new Response(JSON.stringify(data), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.includes('/auth/users/me')) {
        return json({ username: 'operator', permissions: null });
      }
      if (method === 'POST') {
        return json(HOLD, 201);
      }
      if (url.includes('/retention/holds')) {
        await lookupGate;
        return json([]);
      }
      return json({});
    });
    const el = await fixture<LegalHoldControl>(html`
      <legal-hold-control
        resource-type="approval"
        resource-id=${RESOURCE}
      ></legal-hold-control>
    `);
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="place-hold"]'),
      'place was not offered',
      WAIT
    );
    (
      el.shadowRoot!.querySelector('[data-testid="place-hold"]') as HTMLElement
    ).click();
    await el.updateComplete;
    const reason = el.shadowRoot!.querySelector(
      '[data-testid="hold-reason"]'
    ) as HTMLInputElement;
    reason.value = 'incident review in progress';
    reason.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    (
      el.shadowRoot!.querySelector(
        '[data-testid="hold-confirm"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="hold-badge"]'),
      'badge did not appear',
      WAIT
    );
    releaseLookup();
    await waitUntil(
      () => calls.some((call) => call.url.includes('/retention/holds')),
      'lookup never ran',
      WAIT
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="hold-badge"]')
    ).to.not.equal(null);
  });

  it('drops a stale lookup that returns the old hold after a release', async () => {
    // Release bumps holdVersion. A lookup that started earlier and then
    // answers with the still-active hold must not put the badge back.
    install([HOLD]);
    const el = await fixture<LegalHoldControl>(html`
      <legal-hold-control
        resource-type="approval"
        resource-id=${RESOURCE}
      ></legal-hold-control>
    `);
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="release-hold"]'),
      'release was not offered',
      WAIT
    );
    let releaseLookup!: () => void;
    const lookupGate = new Promise<void>((resolve) => {
      releaseLookup = resolve;
    });
    const holdsBefore = calls.filter((call) =>
      call.url.includes('/retention/holds')
    ).length;
    fetchStub.restore();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      const method = String(init?.method || 'GET').toUpperCase();
      calls.push({ url, method });
      const json = (data: unknown, status = 200) =>
        new Response(JSON.stringify(data), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.includes('/auth/users/me')) {
        return json({ username: 'operator', permissions: null });
      }
      if (url.includes('/release')) {
        return json({ ...HOLD, active: false });
      }
      if (url.includes('/retention/holds')) {
        await lookupGate;
        return json([HOLD]);
      }
      return json({});
    });
    const parent = el.parentElement!;
    el.remove();
    parent.appendChild(el);
    await waitUntil(
      () =>
        calls.filter((call) => call.url.includes('/retention/holds')).length >
        holdsBefore,
      'second lookup never started',
      WAIT
    );
    (
      el.shadowRoot!.querySelector(
        '[data-testid="release-hold"]'
      ) as HTMLElement
    ).click();
    await el.updateComplete;
    const reason = el.shadowRoot!.querySelector(
      '[data-testid="hold-reason"]'
    ) as HTMLInputElement;
    reason.value = 'review closed today';
    reason.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    (
      el.shadowRoot!.querySelector(
        '[data-testid="hold-confirm"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="place-hold"]'),
      'release did not clear the badge',
      WAIT
    );
    releaseLookup();
    await new Promise((resolve) => setTimeout(resolve, 50));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="hold-badge"]')).to.equal(
      null
    );
  });

  it('releases the hold that is already on the resource', async () => {
    install([HOLD]);
    const el = await fixture<LegalHoldControl>(html`
      <legal-hold-control
        resource-type="approval"
        resource-id=${RESOURCE}
      ></legal-hold-control>
    `);
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="release-hold"]'),
      'release was not offered',
      WAIT
    );
    expect(el.shadowRoot!.textContent).to.contain('Legal hold');
    (
      el.shadowRoot!.querySelector(
        '[data-testid="release-hold"]'
      ) as HTMLElement
    ).click();
    await el.updateComplete;
    const reason = el.shadowRoot!.querySelector(
      '[data-testid="hold-reason"]'
    ) as HTMLInputElement;
    reason.value = 'review closed today';
    reason.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    (
      el.shadowRoot!.querySelector(
        '[data-testid="hold-confirm"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => calls.some((call) => call.url.includes('/release')),
      'hold was not released',
      WAIT
    );
  });
});
