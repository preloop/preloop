import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import {
  EffectiveAccessPreview,
  outcomeSentence,
  sampleArguments,
  type EffectiveAccess,
} from './effective-access-preview';
import { ConnectedMcpClients } from './connected-mcp-clients';
import './connected-mcp-clients';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

const held: EffectiveAccess = {
  outcome: 'approval_required',
  scope: 'proposed',
  controlling: {
    key: 'policy',
    label: 'Policy',
    outcome: 'approval',
    detail: 'Large GBP refunds need approval',
  },
  stages: [
    {
      key: 'membership',
      label: 'Client',
      outcome: 'pass',
      detail: 'Signed in',
    },
    {
      key: 'policy',
      label: 'Policy',
      outcome: 'approval',
      detail: 'Large GBP refunds need approval',
    },
  ],
  assignments: [
    {
      source: 'member',
      label: 'janedoe',
      tool_set_id: 'set-1',
      tool_set_name: 'Payments',
      inherited: true,
      proposed: false,
    },
  ],
  credential: {
    preloop: 'Client sign-in (OAuth)',
    upstream: { mode: 'member', auth_type: 'oauth' },
  },
  approval_route: { workflow_id: 'wf-1', workflow_name: 'Finance review' },
  unknowns: ['The upstream service applies its own permissions.'],
};

const allowed: EffectiveAccess = {
  ...held,
  outcome: 'allowed',
  scope: 'saved',
  controlling: null,
  approval_route: null,
};

const choices = {
  subjects: [
    { kind: 'member', id: 'user-1', name: 'Jane Doe', detail: '' },
    { kind: 'client', id: 'user-1:desk', name: 'Desk client', detail: '' },
  ],
  tools: [
    { kind: 'tool', id: 'server-1/refund', name: 'refund', detail: 'Payments' },
  ],
};

function text(el: Element): string {
  return (el.shadowRoot!.textContent ?? '').replace(/\s+/g, ' ');
}

function deferred(): {
  promise: Promise<Response>;
  resolve: (r: Response) => void;
} {
  let resolve!: (r: Response) => void;
  const promise = new Promise<Response>((r) => (resolve = r));
  return { promise, resolve };
}

async function pick(el: EffectiveAccessPreview, label: string, value: string) {
  const select = el.shadowRoot!.querySelector<HTMLSelectElement>(
    `select[aria-label="${label}"]`
  )!;
  select.value = value;
  select.dispatchEvent(new Event('change'));
  await el.updateComplete;
}

function testButton(el: EffectiveAccessPreview): HTMLElement {
  return [...el.shadowRoot!.querySelectorAll('sl-button')].find(
    (b) => b.textContent?.trim() === 'Test a call'
  ) as HTMLElement;
}

describe('effective-access-preview', () => {
  afterEach(() => {
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('reads sample values without JSON', () => {
    expect(
      sampleArguments([
        { name: 'amount_minor', value: '24000' },
        { name: 'currency', value: 'GBP' },
        { name: 'urgent', value: 'true' },
        { name: 'tags', value: '["a"]' },
        { name: 'note', value: '{not json' },
        { name: ' ', value: 'ignored' },
      ])
    ).to.deep.equal({
      amount_minor: 24000,
      currency: 'GBP',
      urgent: true,
      tags: ['a'],
      note: '{not json',
    });
  });

  it('says each outcome in one sentence and never invents a reviewer', () => {
    expect(outcomeSentence(held)).to.equal(
      'Large GBP refunds need approval. It uses the caller’s own sign-in. ' +
        'Finance review would be asked.'
    );
    expect(outcomeSentence({ ...held, approval_route: null })).to.contain(
      'default approval route would be asked'
    );
    expect(outcomeSentence(allowed)).to.contain('No one would be asked.');
    expect(
      outcomeSentence({ ...held, outcome: 'indeterminate', controlling: null })
    ).to.equal('The upstream service applies its own permissions.');
  });

  it('previews composed properties and labels a proposal as unsaved', async () => {
    localStorage.setItem('accessToken', 'test');
    const bodies: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      bodies.push(JSON.parse(init!.body as string));
      return new Response(JSON.stringify(held));
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'client', id: 'user-1:desk' }}
        .toolId=${'server-1/refund'}
        .toolName=${'Refund on Payments'}
        .toolSetId=${'set-1'}
        .arguments=${{ amount_minor: 10000, currency: 'GBP' }}
        .proposed=${{
          name: 'Payments',
          slug: 'payments',
          description: '',
          enabled: true,
          include_builtins: false,
          members: [],
        }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    expect(bodies[0]).to.deep.include({
      subject: { kind: 'client', id: 'user-1:desk' },
      tool_id: 'server-1/refund',
      tool_set_id: 'set-1',
      assign: false,
    });
    const headline = root.querySelector('.headline')!.textContent!;
    expect(headline.trim().startsWith('Held')).to.equal(true);
    expect(headline).to.contain('Refund on Payments');
    expect(headline).to.contain('Finance review would be asked.');
    expect(text(el)).to.contain('Proposed change, not saved');
    expect(text(el)).not.to.contain('Saved access');
    expect(text(el)).not.to.contain('Passes');
    const details = root.querySelector('details')!;
    expect(details.open).to.equal(false);
    expect(details.textContent).to.contain('from member janedoe');
    expect(root.querySelector('form')).to.equal(null);
  });

  it('keeps Refused and Cannot tell yet neutral', async () => {
    localStorage.setItem('accessToken', 'test');
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(
      new Response(
        JSON.stringify({
          ...held,
          outcome: 'indeterminate',
          scope: 'saved',
          approval_route: null,
        })
      )
    );
    stub
      .onSecondCall()
      .resolves(new Response(JSON.stringify({ ...held, outcome: 'blocked' })));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'builtin/ask_user'}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    let badge = root.querySelector('[data-outcome]')!;
    expect(badge.textContent).to.equal('Cannot tell yet');
    expect(badge.getAttribute('variant')).to.equal('neutral');
    expect(text(el)).to.contain('Saved access');
    el.toolId = 'builtin/other';
    await waitUntil(() => root.querySelector('[data-outcome="blocked"]'));
    badge = root.querySelector('[data-outcome]')!;
    expect(badge.textContent).to.equal('Refused');
    expect(badge.getAttribute('variant')).to.equal('neutral');
  });

  it('drops a late answer for an earlier draft', async () => {
    localStorage.setItem('accessToken', 'test');
    const first = deferred();
    const second = deferred();
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().returns(first.promise);
    stub.onSecondCall().returns(second.promise);
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'server-1/refund'}
      ></effective-access-preview>`
    );
    el.arguments = { amount_minor: 1 };
    await el.updateComplete;
    first.resolve(new Response(JSON.stringify(allowed)));
    await new Promise((r) => setTimeout(r, 20));
    expect(el.shadowRoot!.querySelector('[data-outcome]')).to.equal(null);
    expect(text(el)).to.contain('Checking this call');
    second.resolve(new Response(JSON.stringify(held)));
    await waitUntil(() => el.shadowRoot!.querySelector('[data-outcome]'));
    expect(
      el.shadowRoot!.querySelector('[data-outcome]')!.textContent
    ).to.equal('Held');
  });

  it('clears the result on any edit and ignores the reply in flight', async () => {
    localStorage.setItem('accessToken', 'test');
    const pending = deferred();
    let previews = 0;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/choices'))
        return new Response(JSON.stringify(choices));
      previews++;
      return previews === 1
        ? new Response(JSON.stringify(allowed))
        : pending.promise;
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        collapsed
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('select')).to.equal(null);
    expect(testButton(el).getAttribute('variant')).not.to.equal('primary');
    testButton(el).click();
    await waitUntil(() => root.querySelector('select[aria-label="Tool"]'));
    // A known subject needs no Who picker.
    expect(root.querySelector('select[aria-label="Who"]')).to.equal(null);
    await pick(el, 'Tool', 'server-1/refund');
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => root.querySelector('[data-outcome="allowed"]'));
    expect(root.querySelector('.headline')!.textContent).to.contain(
      'Refund on Payments'
    );

    // Adding a sample value makes the answer out of date at once.
    const add = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Add a sample value'
    ) as HTMLElement;
    add.click();
    await el.updateComplete;
    expect(root.querySelector('[data-outcome]')).to.equal(null);
    const [name, value] =
      root.querySelectorAll<HTMLInputElement>('.value-row input');
    name.value = 'amount_minor';
    name.dispatchEvent(new Event('input'));
    value.value = '24000';
    value.dispatchEvent(new Event('input'));
    root.querySelector('form')!.requestSubmit();
    await el.updateComplete;
    // Edit again while the second test is still in flight.
    value.value = '100';
    value.dispatchEvent(new Event('input'));
    await el.updateComplete;
    pending.resolve(new Response(JSON.stringify(held)));
    await new Promise((r) => setTimeout(r, 20));
    expect(root.querySelector('[data-outcome]')).to.equal(null);
    expect(text(el)).not.to.contain('Checking this call');
  });

  it('tells a person without the right that they cannot test here', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').resolves(new Response('{}', { status: 403 }));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview></effective-access-preview>`
    );
    await waitUntil(() => text(el).includes('You cannot test a call here'));
    expect(el.shadowRoot!.querySelector('form')).to.equal(null);
  });

  it('offers Try again after a failed check and keeps the draft', async () => {
    localStorage.setItem('accessToken', 'test');
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(new Response('{}', { status: 500 }));
    stub.onSecondCall().resolves(new Response(JSON.stringify(allowed)));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'server-1/refund'}
      ></effective-access-preview>`
    );
    await waitUntil(() =>
      text(el).includes('Could not load a reliable preview')
    );
    const retry = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Try again'
    ) as HTMLElement;
    retry.click();
    await waitUntil(() => el.shadowRoot!.querySelector('[data-outcome]'));
    expect(stub.callCount).to.equal(2);
  });

  it('sits in Connections as a secondary action, only in the new console and for admins', async () => {
    localStorage.setItem('accessToken', 'test');
    let choiceCalls = 0;
    let admin = true;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      const path = String(url);
      if (path.endsWith('/connected-mcp-clients'))
        return new Response(
          JSON.stringify([
            {
              client_id: 'desk',
              client_name: 'Desk client',
              user_id: 'user-1',
              user_name: 'janedoe',
              first_use: null,
              last_use: null,
              tool_calls: 0,
              tool_set_id: null,
              inherited_tool_sets: [
                { source: 'team', label: 'Support', name: 'Payments' },
              ],
            },
          ])
        );
      if (path.endsWith('/effective-access/choices')) {
        choiceCalls++;
        return new Response(JSON.stringify(choices));
      }
      if (path.includes('/tool-sets') && !admin)
        return new Response('{}', { status: 403 });
      return new Response(JSON.stringify([]));
    });
    const el = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('table'));
    const expectPreviousFrame = () => {
      expect(root.querySelector('effective-access-preview')).to.equal(null);
      expect(root.textContent).not.to.contain('Inherits');
      expect(root.textContent).not.to.contain('Test a call');
    };
    expectPreviousFrame();
    expect(choiceCalls).to.equal(0);
    setNewConsoleForTest(true);
    await waitUntil(() => root.querySelector('effective-access-preview'));
    expect(root.textContent?.replace(/\s+/g, ' ')).to.contain(
      'Inherits Payments from team Support'
    );
    const preview = root.querySelector('effective-access-preview')!;
    await preview.updateComplete;
    // Above the list, closed, and no extra primary on the page.
    expect(
      preview.compareDocumentPosition(root.querySelector('table')!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    expect(preview.hasAttribute('collapsed')).to.equal(true);
    expect(choiceCalls).to.equal(0);
    expect(
      [
        ...root.querySelectorAll('sl-button'),
        ...preview.shadowRoot!.querySelectorAll('sl-button'),
      ].some((b) => b.getAttribute('variant') === 'primary')
    ).to.equal(false);
    const rowButton = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Test a call'
    )!;
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth, String(width)).to.be.at.most(el.clientWidth);
      if (width < 768) {
        expect(rowButton.getBoundingClientRect().height).to.be.at.least(44);
      }
    }
    (rowButton as HTMLElement).click();
    await waitUntil(() =>
      preview.shadowRoot?.querySelector(
        'select[aria-label="Who"] option[value="client|user-1:desk"]'
      )
    );
    await preview.updateComplete;
    expect(
      preview.shadowRoot!.querySelector<HTMLSelectElement>(
        'select[aria-label="Who"]'
      )!.value
    ).to.equal('client|user-1:desk');
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth, `open ${width}`).to.be.at.most(el.clientWidth);
      if (width < 768) {
        const picker = preview.shadowRoot!.querySelector('select')!;
        expect(picker.getBoundingClientRect().height).to.be.at.least(44);
      }
    }
    setNewConsoleForTest(false);
    await el.updateComplete;
    expectPreviousFrame();
    expect(choiceCalls).to.equal(1);

    // A member without tool set rights sees no preview in either frame.
    admin = false;
    setNewConsoleForTest(true);
    const member = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    await waitUntil(() => member.shadowRoot!.querySelector('table'));
    expect(
      member.shadowRoot!.querySelector('effective-access-preview')
    ).to.equal(null);
    expect(member.shadowRoot!.textContent).not.to.contain('Test a call');
  });
});
