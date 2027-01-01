/**
 * The Sensitive data tab: the form drives the generated YAML, a stored
 * policy renders back into the form, the test box shows what the API found
 * and what would be stored, and a bad JSON path stops Save inline.
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { parse } from 'yaml';
import './sensitive-data-panel.ts';
import type { SensitiveDataPanel } from './sensitive-data-panel';

const TYPES = {
  types: [
    {
      id: 'email',
      label: 'Email address',
      description: 'Mailbox addresses.',
      example: 'a@example.com',
      locales: [],
      checksum: false,
      builtin: true,
    },
    {
      id: 'iban',
      label: 'IBANs',
      description: 'International bank account numbers.',
      example: 'DE89 3704 0044 0532 0130 00',
      locales: [],
      checksum: true,
      builtin: true,
    },
  ],
  default_types: ['email', 'iban'],
};

const POLICY = `version: "1.0"
sensitive_data:
  later_option: keep
  rules:
    - id: console-deny
      on: [tool.args]
      types: [iban]
      action: deny
  reference_only:
    - id: patient-tools
      scope: {tools: [get_patient_record]}
      keep_fields: ["$.consent_id"]
      approver_view: redacted
`;

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('sensitive-data-panel', () => {
  let sandbox: sinon.SinonSandbox;
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    sandbox = sinon.createSandbox();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/sensitive-data/types')) return json(TYPES);
      return json({}, 404);
    });
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  async function mount(policyYaml = 'version: "1.0"\n') {
    const el = await fixture<SensitiveDataPanel>(
      html`<sensitive-data-panel
        .policyYaml=${policyYaml}
      ></sensitive-data-panel>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[data-type="email"]'));
    return el;
  }

  const $ = <T extends Element>(el: SensitiveDataPanel, selector: string) =>
    el.shadowRoot!.querySelector<T>(selector)!;

  function generated(el: SensitiveDataPanel) {
    return parse($(el, '[data-testid="sensitive-yaml"]').textContent || '');
  }

  it('keeps reference modes with their entries on removal and revert', async () => {
    const el = await mount(
      POLICY +
        `    - id: second
      scope: {tools: [lookup]}
`
    );
    el.routes = [
      { name: 'add', source: 'mcp', source_name: 'Records' },
      { name: 'lookup', source: 'mcp', source_name: 'Records' },
    ];
    await el.updateComplete;
    const picker = () => $(el, '[data-ref="0"] sensitive-scope').shadowRoot!;
    const radio = (mode: string) =>
      picker().querySelector<HTMLInputElement>(`input[value="${mode}"]`)!;
    radio('except').click();
    await el.updateComplete;
    expect(radio('except').checked).to.be.true;
    $<HTMLButtonElement>(
      el,
      '[aria-label="Remove reference-only scope patient-tools"]'
    ).click();
    await el.updateComplete;
    expect(radio('targets').checked).to.be.true;
    picker()
      .querySelector<HTMLInputElement>('section input[type=checkbox]')!
      .click();
    await el.updateComplete;
    const [remaining] = generated(el).sensitive_data.reference_only;
    expect(remaining.id).to.equal('second');
    expect(remaining.scope).to.deep.equal({ tools: ['lookup', 'add'] });

    radio('except').click();
    await el.updateComplete;
    el.reset();
    await el.updateComplete;
    expect(radio('targets').checked).to.be.true;
    expect(generated(el).sensitive_data.reference_only[0].scope).to.deep.equal({
      tools: ['get_patient_record'],
    });
  });

  it('turns a checked type and action into the YAML block', async () => {
    const el = await mount();
    $<HTMLInputElement>(el, '#type-email').click();
    await el.updateComplete;
    const redact = $<HTMLInputElement>(
      el,
      'input[name="action-email"][value="redact"]'
    );
    redact.click();
    await el.updateComplete;
    expect(generated(el)).to.deep.equal({
      sensitive_data: {
        rules: [
          {
            id: 'console-redact',
            on: ['model.request', 'model.response', 'tool.args', 'tool.result'],
            types: ['email'],
            action: 'redact',
          },
        ],
      },
    });
    expect($(el, '[data-testid="sensitive-summary"]').textContent).to.contain(
      'Email address matches are stored as [REDACTED:email].'
    );
  });

  it('explains why an incomplete destination cannot be saved', async () => {
    const el = await mount();
    for (const selector of [
      '#type-email',
      'input[name="action-email"][value="redact"]',
      'input[name="redaction-reach"][value="live"]',
      'input[name="restore"]',
      '[data-testid="sensitive-save"]',
    ]) {
      $<HTMLInputElement>(el, selector).click();
      await el.updateComplete;
    }
    expect(el.shadowRoot!.textContent).to.contain(
      'Enter a server, tool and argument for each destination.'
    );
  });

  it('offers to hide values in live calls and says what can break', async () => {
    const el = await mount();
    const choice = () =>
      el.shadowRoot!.querySelector('[data-testid="redaction-reach"]');
    const target = (value: string) =>
      $<HTMLInputElement>(el, `input[name="target"][value="${value}"]`);
    $<HTMLInputElement>(el, '#type-email').click();
    await el.updateComplete;
    expect(choice(), 'detect only has nothing to hide').to.equal(null);
    $<HTMLInputElement>(
      el,
      'input[name="action-email"][value="redact"]'
    ).click();
    await el.updateComplete;
    const records = $<HTMLInputElement>(
      el,
      'input[name="redaction-reach"][value="records"]'
    );
    const live = $<HTMLInputElement>(
      el,
      'input[name="redaction-reach"][value="live"]'
    );
    expect(records.checked).to.equal(true);
    const text = () => choice()!.textContent!.replace(/\s+/g, ' ');
    expect(text()).to.contain('the tool (inputs)');
    expect(text()).to.contain('the agent (results)');
    expect(text()).to.contain('A tool that needs the value will break.');
    expect(text()).to.contain('email tool');
    expect(text()).to.contain('Model replies are hidden in records only.');
    expect(live.getAttribute('aria-describedby')).to.be.ok;
    live.click();
    await el.updateComplete;
    expect(generated(el).sensitive_data.rules[0].redact_upstream).to.equal(
      true
    );
    // The text follows the directions in scope.
    target('tool.args').click();
    await el.updateComplete;
    expect(text()).not.to.contain('the tool (inputs)');
    expect(text()).not.to.contain('email tool');
    target('tool.result').click();
    target('model.request').click();
    await el.updateComplete;
    expect(choice(), 'not available for model replies').to.equal(null);
    expect(generated(el).sensitive_data.rules[0]).not.to.have.property(
      'redact_upstream'
    );
  });

  // #2824: a type a hand-written rule covers reads as covered, and the form
  // cannot add a second rule for it.
  const HAND_WRITTEN = `version: "1.0"
sensitive_data:
  rules:
    - id: mask-mail
      on: [tool.result]
      types: [email]
      action: redact
`;

  it('shows a type a hand-written rule covers as ticked and read-only', async () => {
    const el = await mount(HAND_WRITTEN);
    const email = $<HTMLInputElement>(el, '#type-email');
    expect(email.checked).to.equal(true);
    expect(email.disabled).to.equal(true);
    const note = $(el, '#type-email-rule');
    expect(note.textContent).to.contain('mask-mail');
    expect(note.textContent).to.contain('Redact, set');
    expect(email.getAttribute('aria-describedby')).to.equal('type-email-rule');
    // Clicking a disabled box does nothing; the YAML keeps one rule.
    email.click();
    await el.updateComplete;
    expect(generated(el)).to.deep.equal(
      parse(HAND_WRITTEN).sensitive_data && {
        sensitive_data: parse(HAND_WRITTEN).sensitive_data,
      }
    );
  });

  it('keeps a duplicate that was already stored, without adding another', async () => {
    const stored = `version: "1.0"
sensitive_data:
  rules:
    - id: console-notify
      on: [model.request, model.response, tool.args, tool.result]
      types: [email]
      action: notify
    - id: mask-mail
      on: [tool.result]
      types: [email, iban]
      action: redact
`;
    const el = await mount(stored);
    // The console rule owns email, so its row stays editable.
    expect($<HTMLInputElement>(el, '#type-email').disabled).to.equal(false);
    expect($<HTMLInputElement>(el, '#type-iban').disabled).to.equal(true);
    expect(generated(el)).to.deep.equal({
      sensitive_data: parse(stored).sensitive_data,
    });
  });

  it('renders a stored policy and writes it back unchanged', async () => {
    const el = await mount(POLICY);
    expect($<HTMLInputElement>(el, '#type-iban').checked).to.equal(true);
    expect($<HTMLInputElement>(el, '#type-email').checked).to.equal(false);
    expect(
      $<HTMLInputElement>(el, 'input[name="action-iban"][value="deny"]').checked
    ).to.equal(true);
    expect(
      $<HTMLInputElement>(el, 'input[aria-label="Field to keep 1"]').value
    ).to.equal('$.consent_id');
    expect(generated(el)).to.deep.equal(
      parse(POLICY).sensitive_data && {
        sensitive_data: parse(POLICY).sensitive_data,
      }
    );
    expect(
      el.shadowRoot!.querySelector('[data-testid="sensitive-diff"]')
    ).to.equal(null);
  });

  it('saves the full policy with only sensitive_data changed', async () => {
    const el = await mount(POLICY);
    const saved = new Promise<string>((resolve) =>
      el.addEventListener('sensitive-data-save', (e) =>
        resolve((e as CustomEvent).detail.yaml)
      )
    );
    $<HTMLInputElement>(el, '#type-email').click();
    await el.updateComplete;
    $<HTMLButtonElement>(el, '[data-testid="sensitive-save"]').click();
    const doc = parse(await saved);
    expect(doc.version).to.equal('1.0');
    expect(doc.sensitive_data.later_option).to.equal('keep');
    expect(doc.sensitive_data.rules.map((r: any) => r.id)).to.deep.equal([
      'console-deny',
      'console-notify',
    ]);
  });

  it('flags an invalid JSON path inline and does not save', async () => {
    const el = await mount(POLICY);
    const spy = sinon.spy();
    el.addEventListener('sensitive-data-save', spy);
    const input = $<HTMLInputElement>(
      el,
      'input[aria-label="Field to keep 1"]'
    );
    input.value = 'consent id';
    input.dispatchEvent(new Event('input'));
    await el.updateComplete;
    const fresh = $<HTMLInputElement>(
      el,
      'input[aria-label="Field to keep 1"]'
    );
    expect(fresh.getAttribute('aria-invalid')).to.equal('true');
    expect(el.shadowRoot!.textContent).to.contain(
      'Use a path like $.consent_id'
    );
    $<HTMLButtonElement>(el, '[data-testid="sensitive-save"]').click();
    await el.updateComplete;
    expect(spy.called).to.equal(false);
  });

  it('renders the spans the test API returns and the stored form', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/sensitive-data/types')) return json(TYPES);
        if (url.includes('/sensitive-data/test')) {
          expect(JSON.parse(String(init?.body)).types).to.deep.equal(['email']);
          return json({
            matches: [{ type: 'email', start: 5, end: 18, confidence: 1 }],
            types_found: ['email'],
            count: 1,
            redacted_preview: 'mail [REDACTED:email]',
          });
        }
        return json({}, 404);
      }
    );
    const el = await mount();
    $<HTMLInputElement>(el, '#type-email').click();
    await el.updateComplete;
    $<HTMLInputElement>(
      el,
      'input[name="action-email"][value="redact"]'
    ).click();
    const textarea = $<HTMLTextAreaElement>(el, '#sd-test-text');
    textarea.value = 'mail a@example.com';
    textarea.dispatchEvent(new Event('input'));
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="sensitive-test-result"]')
    );
    const mark = $(el, 'mark[data-type="email"]');
    expect(mark.textContent).to.contain('a@example.com');
    expect($(el, '[data-testid="sensitive-stored"]').textContent).to.equal(
      'mail [REDACTED:email]'
    );
  });

  it('applies a hand-written rule in the test preview and the summary', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/sensitive-data/types')) return json(TYPES);
        if (url.includes('/sensitive-data/test')) {
          expect(JSON.parse(String(init?.body)).types).to.deep.equal(['email']);
          return json({
            matches: [{ type: 'email', start: 5, end: 18, confidence: 1 }],
            types_found: ['email'],
            count: 1,
            redacted_preview: 'mail [REDACTED:email]',
          });
        }
        return json({}, 404);
      }
    );
    const el = await mount(HAND_WRITTEN);
    expect($(el, '[data-testid="sensitive-summary"]').textContent).to.contain(
      'Email address matches are handled by the rule mask-mail in the policy file.'
    );
    const textarea = $<HTMLTextAreaElement>(el, '#sd-test-text');
    textarea.value = 'mail a@example.com';
    textarea.dispatchEvent(new Event('input'));
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="sensitive-stored"]')
    );
    expect($(el, '[data-testid="sensitive-stored"]').textContent).to.equal(
      'mail [REDACTED:email]'
    );
  });

  it('shows the empty and error states of the test box', async () => {
    let fail = false;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/sensitive-data/types')) return json(TYPES);
      if (fail) return json({ detail: 'Unknown PII types' }, 422);
      return json({ matches: [], types_found: [], count: 0 });
    });
    const el = await mount();
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await el.updateComplete;
    expect(
      $(el, '[data-testid="sensitive-test-error"]').textContent
    ).to.contain('Paste some sample text first.');
    const textarea = $<HTMLTextAreaElement>(el, '#sd-test-text');
    // Same cap as the test endpoint, so a long paste never earns a 422.
    expect(textarea.maxLength).to.equal(20000);
    textarea.value = 'nothing here';
    textarea.dispatchEvent(new Event('input'));
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="sensitive-test-empty"]')
    );
    fail = true;
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="sensitive-test-error"]')
    );
    expect(
      $(el, '[data-testid="sensitive-test-error"]').textContent
    ).to.contain('Unknown PII types');
  });

  it('moves the action when a selected custom pattern is renamed', async () => {
    const el = await mount();
    const buttons = Array.from(
      el.shadowRoot!.querySelectorAll<HTMLButtonElement>('button')
    );
    buttons.find((b) => b.textContent!.trim() === 'Add pattern')!.click();
    await el.updateComplete;
    const nameInput = () =>
      $<HTMLInputElement>(el, 'input[placeholder="employee_id"]');
    nameInput().value = 'emp';
    nameInput().dispatchEvent(new Event('input'));
    const regex = el.shadowRoot!.querySelectorAll<HTMLInputElement>(
      '.entry input[type="text"]'
    )[1];
    regex.value = 'E\\d+';
    regex.dispatchEvent(new Event('input'));
    await el.updateComplete;
    $<HTMLInputElement>(el, '#type-emp').click();
    await el.updateComplete;
    nameInput().value = 'employee_code';
    nameInput().dispatchEvent(new Event('input'));
    await el.updateComplete;
    const block = generated(el).sensitive_data;
    expect(block.rules[0].types).to.deep.equal(['employee_code']);
    expect(el.shadowRoot!.querySelector('#type-emp')).to.equal(null);
    expect($<HTMLInputElement>(el, '#type-employee_code').checked).to.equal(
      true
    );
  });

  it('labels every form control', async () => {
    const el = await mount(POLICY);
    $<HTMLInputElement>(el, '#type-email').click();
    await el.updateComplete;
    const controls = el.shadowRoot!.querySelectorAll(
      'input, select, textarea, button'
    );
    for (const control of Array.from(controls)) {
      const labelled =
        control.getAttribute('aria-label') ||
        control.closest('label') ||
        (control.id &&
          el.shadowRoot!.querySelector(`label[for="${control.id}"]`)) ||
        (control.tagName === 'BUTTON' && control.textContent!.trim());
      expect(!!labelled, control.outerHTML).to.equal(true);
    }
  });
});
