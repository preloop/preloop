import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './policy-generate-dialog';
import type { PolicyGenerateDialog } from './policy-generate-dialog';

describe('PolicyGenerateDialog', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  // ---------------------------------------------------------------------------
  // Helpers
  // ---------------------------------------------------------------------------

  function stubGenerate(
    yaml: string,
    warnings: string[] = [],
    currentYaml = 'version: "1.0"\nmetadata:\n  name: current'
  ) {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/policies/generate')) {
        return new Response(JSON.stringify({ yaml, warnings }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/v1/policies/generate-from-audit')) {
        return new Response(JSON.stringify({ yaml, warnings }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/v1/policies/export')) {
        return new Response(currentYaml, {
          status: 200,
          headers: { 'Content-Type': 'application/x-yaml' },
        });
      }
      if (url.endsWith('/api/v1/policies/diff')) {
        return new Response(
          JSON.stringify({
            summary: '1 added',
            has_changes: yaml !== currentYaml,
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  }

  function stubGenerateError(status: number, detail: string) {
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify({ detail }), {
          status,
          headers: { 'Content-Type': 'application/json' },
        })
    );
  }

  // ---------------------------------------------------------------------------
  // Rendering
  // ---------------------------------------------------------------------------

  it('renders the dialog when open', async () => {
    stubGenerate('');
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    const dialog = el.shadowRoot!.querySelector('sl-dialog');
    expect(dialog).to.exist;
    expect(dialog!.getAttribute('label')).to.equal('Describe a change');
  });

  it('has prompt and audit tabs', async () => {
    stubGenerate('');
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    const tabs = el.shadowRoot!.querySelectorAll('sl-tab');
    const panels = Array.from(tabs).map((t) => t.getAttribute('panel'));
    expect(panels).to.include('prompt');
    expect(panels).to.include('audit');
  });

  it('generate button is disabled when prompt is empty', async () => {
    stubGenerate('');
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    expect(generateBtn).to.exist;
    expect(generateBtn!.hasAttribute('disabled')).to.be.true;
  });

  // ---------------------------------------------------------------------------
  // Prompt generation flow
  // ---------------------------------------------------------------------------

  it('generates policy from prompt successfully', async () => {
    const yamlContent = 'version: "1.0"\nmetadata:\n  name: test';
    stubGenerate(yamlContent, ['minor warning']);

    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    // Set prompt text
    (el as any)._prompt = 'require approval for bash';
    el.requestUpdate();
    await el.updateComplete;

    // Click Generate
    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    generateBtn!.click();

    await waitUntil(
      () =>
        el.shadowRoot
          ?.querySelector('.yaml-diff pre')
          ?.textContent?.includes('--- a/policies.yaml'),
      'Policy diff was not rendered'
    );

    expect((el as any)._generatedYaml).to.equal(yamlContent);
    expect((el as any)._warnings).to.deep.equal(['minor warning']);

    const diff = el.shadowRoot!.querySelector('.yaml-diff pre');
    expect(diff).to.exist;
    expect(diff!.textContent).to.contain('--- a/policies.yaml');
    // The whole document is still one click away: copy and download.
    expect(
      (el.shadowRoot!.querySelector('sl-copy-button') as any).value
    ).to.equal(yamlContent);

    // Verify fetch was called with correct body
    const generateCall = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/api/v1/policies/generate'));
    expect(generateCall).to.exist;
    const body = JSON.parse(
      (generateCall!.args[1] as RequestInit).body as string
    );
    expect(body.prompt).to.equal('require approval for bash');
    expect(body.include_current_config).to.be.true;
  });

  // ---------------------------------------------------------------------------
  // Error handling
  // ---------------------------------------------------------------------------

  it('shows error alert when generation fails', async () => {
    stubGenerateError(400, 'No AI model configured');

    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    (el as any)._prompt = 'deny all';
    el.requestUpdate();
    await el.updateComplete;

    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    generateBtn!.click();

    await waitUntil(() => (el as any)._error !== '', 'Error was not set');
    await el.updateComplete;

    expect((el as any)._error).to.include('No AI model configured');

    const errorAlert = el.shadowRoot!.querySelector(
      'sl-alert[variant="danger"]'
    );
    expect(errorAlert).to.exist;
  });

  // ---------------------------------------------------------------------------
  // Audit tab generation
  // ---------------------------------------------------------------------------

  it('generates policy from audit logs with date range', async () => {
    const yamlContent = 'version: "1.0"\nmetadata:\n  name: audit-based';
    stubGenerate(yamlContent);

    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    // Switch to audit tab
    (el as any)._activeTab = 'audit';
    (el as any)._startDate = '2026-01-01';
    (el as any)._endDate = '2026-02-01';
    el.requestUpdate();
    await el.updateComplete;

    // Click Generate
    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    generateBtn!.click();

    await waitUntil(
      () => (el as any)._generatedYaml !== '',
      'YAML was not generated'
    );

    // Verify the audit endpoint was called
    const auditCall = fetchStub
      .getCalls()
      .find((c) =>
        String(c.args[0]).endsWith('/api/v1/policies/generate-from-audit')
      );
    expect(auditCall).to.exist;
    const body = JSON.parse((auditCall!.args[1] as RequestInit).body as string);
    expect(body.start_date).to.equal('2026-01-01');
    expect(body.end_date).to.equal('2026-02-01');
  });

  // ---------------------------------------------------------------------------
  // Apply policy event
  // ---------------------------------------------------------------------------

  it('requires explicit scope confirmation before applying a generated unconditional model decision', async () => {
    stubGenerate(
      JSON.stringify({
        version: '1.0',
        metadata: { name: 'example' },
        model_io: [
          {
            id: 'review',
            target: 'model.request',
            conditions: [{ action: 'redact', expression: 'true' }],
          },
        ],
      })
    );
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    );
    (el as any)._prompt = 'Redact requests';
    await (el as any)._generate();
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector('.scope-review')?.textContent).to.include(
      'Redact every model request. Redact stored copies only.'
    );
    const save = root.querySelector<any>(
      '.footer-actions sl-button[variant=primary]'
    )!;
    expect(save.disabled).to.be.true;
    const checkbox = root.querySelector<any>('[data-testid=confirm-every]')!;
    checkbox.checked = true;
    checkbox.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    expect(save.disabled).to.be.false;
  });

  it('requires confirmation for a new workflow without explicit conditions', async () => {
    const draft = {
      tools: [{ name: 'pay', source: 'Billing', approval_workflow: 'Finance' }],
    };
    stubGenerate(JSON.stringify(draft));
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    );
    (el as any)._prompt = 'Require approval for payments';
    await (el as any)._generate();
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid=generated-scope]')?.textContent
    ).to.include(
      'Require approval for every call to pay on Billing using Finance'
    );
    const save = root.querySelector<any>(
      '.footer-actions sl-button[variant=primary]'
    )!;
    expect(save.disabled).to.be.true;
    const checkbox = root.querySelector<any>('[data-testid=confirm-every]')!;
    checkbox.checked = true;
    checkbox.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    expect(save.disabled).to.be.false;

    el.currentYaml = JSON.stringify({ ...draft, metadata: { name: 'older' } });
    await (el as any)._generate();
    await el.updateComplete;
    expect(root.querySelector('[data-testid=confirm-every]')).not.to.exist;
  });

  it('Save applies the proposal in one step and reports policy-saved', async () => {
    const yamlContent = 'version: "1.0"';
    let uploaded = '';
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/policies/upload')) {
          const file = (init?.body as FormData).get('file') as File;
          uploaded = await file.text();
          return new Response(JSON.stringify({ success: true }), {
            status: 200,
          });
        }
        return new Response('{}', { status: 200 });
      }
    );

    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._generatedYaml = yamlContent;
    el.requestUpdate();
    await el.updateComplete;

    let saved: any = null;
    el.addEventListener('policy-saved', ((e: CustomEvent) => {
      saved = e.detail;
    }) as EventListener);

    const saveBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim() === 'Save');
    saveBtn!.click();
    await waitUntil(() => saved !== null, 'policy-saved never fired');

    expect(uploaded).to.equal(yamlContent);
    expect(saved.yaml).to.equal(yamlContent);
    expect(el.open).to.be.false;
  });

  it('lists exact matches and flags risky allows before saving', async () => {
    const matches = [
      { server: 'Support', tool: 'list_cases', action: 'allow' },
      {
        server: 'Support',
        tool: 'sync_cases',
        enabled: false,
        action: 'allow',
        write_warning: 'Server marks this tool as writable',
      },
      { server: 'Support', tool: 'archive_case', action: 'require_approval' },
      {
        server: 'Support',
        tool: 'get_case',
        action: 'unmatched',
        shadowed: true,
      },
      {
        server: 'Support',
        tool: 'sync_cases',
        action: 'deny',
        conditional: true,
      },
    ];
    fetchStub.callsFake(async (url: string) =>
      Response.json(
        String(url).endsWith('/generate')
          ? { yaml: 'tools: []', tool_matches: matches }
          : { summary: '3 tools' }
      )
    );
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog
        .open=${true}
        currentYaml="tools: null"
      ></policy-generate-dialog>`
    );
    await (el as any)._generate();
    await el.updateComplete;
    const list = el.shadowRoot!.querySelector('[data-testid="tool-matches"]')!;
    expect(
      [...list.querySelectorAll('code')].map((e) => e.textContent)
    ).to.have.members([...new Set(matches.map((m) => m.tool))]);
    const rows = [...list.querySelectorAll('li')];
    expect(rows).to.have.length(4);
    expect(rows[0].textContent).to.contain('sync_cases');
    expect(rows[0].textContent).to.contain('Disabled');
    expect(rows[0].textContent).to.contain('Allow / Block (conditional)');
    expect(rows[1].textContent).not.to.contain('Disabled');
    expect(rows[3].textContent).to.contain('No matching rule');
    expect(rows[3].textContent).to.contain('Name conflict');
    expect(list.querySelectorAll('[role=alert]')).to.have.length(1);
    expect(list.querySelector('[role=alert]')!.textContent).to.contain(
      'writable'
    );
  });

  it('shows the proposal in plain words before the exact rule and YAML', async () => {
    const yamlContent = 'version: "1.0"\nmetadata:\n  name: edited';
    const changes = [
      {
        server: 'stripe',
        server_label: 'Stripe',
        tool: 'stripe_api_write',
        sentences: [
          'When any agent calls Stripe stripe_api_write for a refund: ask for approval using Default Approval Workflow.',
        ],
        rules: [
          {
            expression: 'args.stripe_api_operation_id in ["PostRefunds"]',
            action: 'require_approval',
            approval_workflow: 'Default Approval Workflow',
            new: true,
            summary: '',
          },
        ],
      },
    ];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/policies/generate')) {
        return new Response(
          JSON.stringify({
            yaml: yamlContent,
            warnings: [],
            changes,
            unchanged_elsewhere: true,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/policies/diff')) {
        return new Response(JSON.stringify({ summary: '1 modification(s)' }), {
          status: 200,
        });
      }
      return new Response('version: "1.0"\nmetadata:\n  name: current', {
        status: 200,
      });
    });

    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'any refunds on stripe should require human approval';
    await (el as any)._generate();
    await el.updateComplete;

    const root = el.shadowRoot!;
    const plain = root.querySelector('[data-testid="generate-plain"]')!;
    expect(
      root.querySelector('[data-testid=generated-scope]')?.textContent
    ).to.include(
      'Require approval for matching calls to stripe_api_write on Stripe'
    );
    expect(plain.textContent).to.contain(
      'When any agent calls Stripe stripe_api_write for a refund'
    );
    expect(root.querySelector('.unchanged')!.textContent).to.contain(
      'Everything else: unchanged.'
    );
    expect(
      root.querySelector('[data-testid="generate-rules"]')!.textContent
    ).to.contain('stripe_api_operation_id');
    // Plain words come before the YAML, which starts collapsed.
    const result = root.querySelector('[data-testid="generate-result"]')!;
    const details = root.querySelector('sl-details.yaml-changes') as any;
    expect(
      result.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    expect(details.open).to.be.false;
    // The exact rule sits with the YAML, out of the way of the two sentences.
    expect(details.querySelector('[data-testid="generate-rules"]')).to.exist;
    expect(details.textContent).to.contain('Exact rule and YAML');
    const primary = Array.from(
      root.querySelectorAll('sl-button[variant="primary"]')
    );
    expect(primary.map((b) => b.textContent?.trim())).to.deep.equal(['Save']);
  });

  function stubResult(body: Record<string, unknown>) {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/policies/generate')) {
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url.endsWith('/api/v1/policies/diff')) {
        return new Response(JSON.stringify({ summary: '' }), { status: 200 });
      }
      return new Response('version: "1.0"\nmetadata:\n  name: current', {
        status: 200,
      });
    });
  }

  const mismatch = {
    yaml: 'tools: []',
    deviations: ['You asked to allow pay. This draft has no matching rule.'],
    tool_matches: [{ server: 'Demo', tool: 'pay', action: 'unmatched' }],
    checks: [{ label: 'Original example', outcome: 'deny' }],
    requested_draft: {
      yaml: 'tools: [{name: pay, source: Demo, conditions: [{expression: "true", action: allow}]}]',
      tool_matches: [
        {
          server: 'Demo',
          tool: 'pay',
          action: 'allow',
          write_warning: 'Writable',
        },
      ],
      changes: [
        {
          server: 'Demo',
          server_label: 'Demo',
          tool: 'pay',
          sentences: ['Allow pay.'],
          rules: [{ expression: 'true', action: 'allow', new: true }],
        },
      ],
    },
  };

  it('offers the requested decision above the preview and reviews it before Save', async () => {
    stubResult(mismatch);
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog open></policy-generate-dialog>`
    );
    await (el as any)._generate();
    const root = el.shadowRoot!;
    const notice = root.querySelector('[data-testid="draft-deviations"]')!;
    const preview = root.querySelector('.tool-matches')!;
    expect(notice.textContent).to.contain(mismatch.deviations[0]);
    expect(
      notice.compareDocumentPosition(preview) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.ok;
    (el as any)._confirmEvery = true;
    await el.updateComplete;
    notice.querySelector<HTMLElement>('[data-testid="use-request"]')!.click();
    await waitUntil(() =>
      root.querySelector('.tool-matches')?.textContent?.includes('Writable')
    );
    expect(root.querySelector('[data-testid="draft-deviations"]')).not.to.exist;
    expect(root.querySelector('[data-testid="generate-checks"]')).not.to.exist;
    expect(root.querySelector('.plain')!.textContent).to.contain('Allow pay.');
    expect(root.querySelector('.yaml-diff')!.textContent).to.contain(
      'action: allow'
    );
    expect((el as any)._generatedYaml).to.equal(mismatch.requested_draft.yaml);
    expect(
      root
        .querySelector('sl-button[variant="primary"]')!
        .hasAttribute('disabled')
    ).to.be.true;
    expect(
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/generate'))
    ).to.have.length(1);
    expect(
      fetchStub.getCalls().some((c) => String(c.args[0]).endsWith('/upload'))
    ).to.be.false;
  });

  it('can keep the original draft and its example checks', async () => {
    stubResult(mismatch);
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog open></policy-generate-dialog>`
    );
    await (el as any)._generate();
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[data-testid="keep-draft"]')!.click();
    await el.updateComplete;
    expect(root.querySelector('[data-testid="draft-deviations"]')).not.to.exist;
    expect(root.querySelector('.tool-matches')!.textContent).to.contain(
      'No matching rule'
    );
    expect(root.textContent).to.contain('Original example');
    expect((el as any)._generatedYaml).to.equal(mismatch.yaml);
  });

  const NARROWED = {
    yaml: 'version: "1.0"\nmetadata:\n  name: edited',
    warnings: [],
    changes: [
      {
        server: 'stripe',
        server_label: 'Stripe',
        tool: 'stripe_api_write',
        sentences: [
          'Changes: refunds up to 50.00 no longer need approval.',
          "When any agent calls Stripe stripe_api_write for a refund when the amount is over 50.00 in the payment's currency (5000 cents): ask for approval using Default Approval Workflow.",
        ],
        rules: [],
      },
    ],
    checks: [
      {
        label: 'a $5.00 refund',
        before: 'require_approval',
        outcome: 'allow',
        outcome_text: 'runs',
        expected: 'allow',
        ok: true,
      },
      {
        label: 'an $80.00 refund',
        before: 'require_approval',
        outcome: 'require_approval',
        outcome_text: 'waits for approval',
        expected: 'require_approval',
        ok: true,
      },
      {
        label: 'a live-mode write',
        before: 'require_approval',
        outcome: 'require_approval',
        outcome_text: 'waits for approval',
        expected: 'require_approval',
        ok: true,
      },
      {
        label: 'a read',
        before: 'allow',
        outcome: 'allow',
        outcome_text: 'runs',
        expected: 'allow',
        ok: true,
      },
    ],
    unchanged_elsewhere: true,
  };

  it('shows the change and the example calls it was checked against', async () => {
    stubResult(NARROWED);
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt =
      'refunds over 50 dollars need approval, smaller ones are fine';
    await (el as any)._generate();
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="generate-plain"]')!.textContent
    ).to.contain('Changes: refunds up to 50.00 no longer need approval.');
    const checks = root.querySelector('[data-testid="generate-checks"]')!;
    expect(checks.textContent).to.contain('Checked against');
    const rows = Array.from(checks.querySelectorAll('li')).map((li) =>
      li.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(rows).to.deep.equal([
      'a $5.00 refund runs',
      'an $80.00 refund waits for approval',
      'a live-mode write waits for approval',
      'a read runs',
    ]);
    expect(root.querySelector('[data-testid="generate-unchanged"]')).to.exist;
  });

  it('says who approves a new approval rule and offers to add Slack', async () => {
    stubResult({
      ...NARROWED,
      changes: [
        {
          ...NARROWED.changes[0],
          rules: [
            {
              expression: 'args.parameters.amount > 5000',
              action: 'require_approval',
              approval_workflow: 'Default Approval Workflow',
              new: true,
              summary: '',
            },
          ],
        },
      ],
    });
    const el = (await fixture(
      html`<policy-generate-dialog
        .open=${true}
        scopeServer="Stripe"
        .workflows=${[
          {
            id: 'wf-1',
            name: 'Default Approval Workflow',
            approval_type: 'standard',
            is_default: true,
            notification_channels: ['email'],
          },
        ]}
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'refunds over 50 dollars need approval';
    await (el as any)._generate();
    await el.updateComplete;
    const line = el.shadowRoot!.querySelector(
      '[data-testid="generate-destination"]'
    )!;
    expect(line.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Approvals go to Default Approval Workflow: the console and email.'
    );
    const link = line.querySelector('a')!;
    expect(link.textContent!.trim()).to.equal('Add Slack');
    expect(link.getAttribute('href')).to.equal(
      '/console/tools?edit_workflow=wf-1'
    );
    expect(
      el.shadowRoot!.querySelector('sl-switch')!.textContent!.trim()
    ).to.equal('Draft with my current Stripe rules in view');
  });

  it('names no destination when the draft asks for no approval', async () => {
    stubResult(NARROWED);
    const el = (await fixture(
      html`<policy-generate-dialog
        .open=${true}
        .workflows=${[{ id: 'wf-1', name: 'Default', is_default: true }]}
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'reads are fine';
    await (el as any)._generate();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="generate-destination"]'))
      .to.not.exist;
  });

  it('says "Everything else: unchanged" only when the server confirmed it', async () => {
    stubResult({ ...NARROWED, unchanged_elsewhere: false });
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'refunds over 50 dollars need approval';
    await (el as any)._generate();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.not.contain(
      'Everything else: unchanged'
    );
  });

  it('offers no Save when the rule already exists', async () => {
    stubResult({
      yaml: 'version: "1.0"',
      warnings: [],
      changes: [],
      already: [
        'When any agent calls Stripe stripe_api_write for a refund: ask for approval using Default Approval Workflow.',
      ],
      unchanged_elsewhere: true,
    });
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'any refunds on stripe should require human approval';
    await (el as any)._generate();
    await el.updateComplete;
    const root = el.shadowRoot!;
    const already = root.querySelector('[data-testid="generate-already"]')!;
    expect(already.textContent).to.contain('This is already the case');
    expect(already.textContent).to.contain('for a refund');
    const labels = Array.from(root.querySelectorAll('sl-button')).map((b) =>
      b.textContent?.trim()
    );
    expect(labels).to.not.include('Save');
    expect(root.textContent).to.not.contain('modification');
  });

  it('shows the steps while the model works and can be cancelled', async () => {
    let seenSignal: AbortSignal | undefined;
    fetchStub.callsFake(
      (_input: RequestInfo | URL, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          seenSignal = init?.signal ?? undefined;
          init?.signal?.addEventListener('abort', () =>
            reject(new DOMException('aborted', 'AbortError'))
          );
        })
    );
    const el = (await fixture(
      html`<policy-generate-dialog
        .open=${true}
        scopeServer="Stripe"
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'nobody may cancel subscriptions';
    const pending = (el as any)._generate();
    await el.updateComplete;
    const progress = el.shadowRoot!.querySelector(
      '[data-testid="generate-progress"]'
    )!;
    expect(progress.textContent).to.contain(
      "Reading Stripe's tools and current rules"
    );
    expect(progress.textContent).to.contain('Writing the rule');
    (el as any)._elapsed = 2;
    await el.updateComplete;
    expect(progress.querySelector('li.now')!.textContent).to.contain(
      'Writing the rule'
    );
    (el as any)._cancelGenerate();
    await pending;
    await el.updateComplete;
    expect(seenSignal?.aborted).to.be.true;
    expect((el as any)._loading).to.be.false;
    expect((el as any)._error).to.equal('');
  });

  it('never offers Save for a proposal naming tools the account lacks', async () => {
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({
            detail: {
              code: 'unknown_references',
              message:
                'The suggestion named tools or arguments your account does not have, so it was not shown.',
              problems: [
                {
                  kind: 'unknown_tool',
                  message: 'There is no tool "create_refund" on "stripe".',
                  server: 'stripe',
                  tool: 'create_refund',
                },
              ],
            },
          }),
          { status: 422 }
        )
    );
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (el as any)._prompt = 'any refunds on stripe should require human approval';
    await (el as any)._generate();
    await el.updateComplete;

    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="generate-problems"]')!.textContent
    ).to.contain('There is no tool "create_refund"');
    expect(root.querySelector('.yaml-diff')).to.not.exist;
    const labels = Array.from(root.querySelectorAll('sl-button')).map((b) =>
      b.textContent?.trim()
    );
    expect(labels).to.not.include('Save');
  });

  it('sends the server and tool it was opened from', async () => {
    let body: any = null;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/policies/generate')) {
          body = JSON.parse(String(init?.body));
          return new Response(
            JSON.stringify({ yaml: 'version: "1.0"', warnings: [] }),
            {
              status: 200,
            }
          );
        }
        return new Response('version: "1.0"', { status: 200 });
      }
    );
    const el = (await fixture(
      html`<policy-generate-dialog
        .open=${true}
        scopeServer="stripe"
        scopeTool="stripe_api_write"
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    expect(
      el.shadowRoot!.querySelector('[data-testid="generate-scope"]')!
        .textContent
    ).to.contain('stripe_api_write');
    (el as any)._prompt = 'refunds need approval';
    await (el as any)._generate();
    expect(body.scope_mcp_server_name).to.equal('stripe');
    expect(body.scope_tool_name).to.equal('stripe_api_write');
  });

  // ---------------------------------------------------------------------------
  it('only offers scoped prompts on one tool and rejects a conditional code draft', async () => {
    const currentYaml = 'version: "1.0"';
    const yaml = 'version: "1.0"\ntools: []';
    let expression = 'args.code.contains("write")';
    fetchStub.callsFake(async (url: string, init: RequestInit) => {
      if (url.endsWith('/policies/generate')) {
        const request = JSON.parse(String(init.body));
        expect(request.include_current_config).to.equal(true);
        expect(request.prompt).to.contain('Do not draft argument conditions');
        return Response.json({
          yaml,
          changes: [
            {
              tool: 'execute',
              sentences: [],
              rules: [{ new: true, expression, action: 'require_approval' }],
            },
          ],
        });
      }
      return Response.json({ summary: 'Updated tool rule' });
    });
    const el = await fixture<PolicyGenerateDialog>(
      html`<policy-generate-dialog
        .open=${true}
        scopeServer="Code workspace"
        scopeTool="execute"
        .currentYaml=${currentYaml}
        .freeFormCode=${true}
      ></policy-generate-dialog>`
    );
    expect(el.shadowRoot!.querySelector('sl-tab[panel=audit]')).not.to.exist;
    expect(el.shadowRoot!.querySelector('sl-switch')).not.to.exist;
    expect(
      el.shadowRoot!.querySelector('.code-guidance')!.textContent
    ).to.include('free-form code');
    const dialog = el as any;
    dialog._prompt = 'Reads are fine, writes need approval.';
    await dialog._generate();
    expect(dialog._error).to.include('tried to match the contents of the code');
    expect(dialog._generatedYaml).to.equal('');
    expression = 'true';
    dialog._prompt = 'Require approval for every call';
    await dialog._generate();
    expect(dialog._error).to.equal('');
    expect(dialog._generatedYaml).to.equal(yaml);
  });

  // Close resets state
  // ---------------------------------------------------------------------------

  it('resets state when dialog is closed', async () => {
    stubGenerate('');
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    // Set some state
    (el as any)._prompt = 'something';
    (el as any)._generatedYaml = 'version: "1.0"';
    (el as any)._error = 'some error';
    (el as any)._warnings = ['warn'];
    el.requestUpdate();
    await el.updateComplete;

    // Close the dialog
    (el as any)._handleClose();
    await el.updateComplete;

    expect((el as any)._prompt).to.equal('');
    expect((el as any)._generatedYaml).to.equal('');
    expect((el as any)._error).to.equal('');
    expect((el as any)._warnings).to.deep.equal([]);
    expect(el.open).to.be.false;
  });

  it('resets state when the dialog itself hides, not nested details', async () => {
    stubGenerate('');
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    (el as any)._generatedYaml = 'version: "1.0"';
    el.requestUpdate();
    await el.updateComplete;

    const nested = document.createElement('div');
    el.shadowRoot!.querySelector('sl-dialog')!.appendChild(nested);
    nested.dispatchEvent(
      new Event('sl-after-hide', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    expect((el as any)._generatedYaml).to.equal('version: "1.0"');

    const dialog = el.shadowRoot!.querySelector('sl-dialog') as HTMLElement;
    dialog.dispatchEvent(new Event('sl-after-hide', { bubbles: true }));
    await el.updateComplete;
    expect((el as any)._generatedYaml).to.equal('');
    expect(el.open).to.be.false;
  });

  it('shows a unified YAML diff before Save and does not apply on Discard', async () => {
    const current = 'version: "1.0"\nmetadata:\n  name: current';
    const yamlContent = 'version: "1.0"\nmetadata:\n  name: edited';
    stubGenerate(yamlContent, [], current);

    const el = (await fixture(
      html`<policy-generate-dialog
        .open=${true}
        .currentYaml=${current}
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;

    let applied = false;
    el.addEventListener('policy-saved', () => {
      applied = true;
    });

    (el as any)._prompt = 'add a PII deny rule';
    el.requestUpdate();
    await el.updateComplete;
    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    generateBtn!.click();
    await waitUntil(
      () => (el as any)._unifiedDiff !== '',
      'diff was not computed'
    );
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('.yaml-diff pre')?.textContent
    ).to.contain('+  name: edited');
    const saveBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim() === 'Save');
    expect(saveBtn).to.exist;

    const discardBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim() === 'Discard');
    discardBtn!.click();
    await el.updateComplete;

    expect(applied).to.be.false;
    expect((el as any)._generatedYaml).to.equal('');
    expect(el.shadowRoot!.querySelector('.yaml-diff')).to.not.exist;
  });

  it('links to Models settings when no default model is configured', async () => {
    stubGenerateError(
      400,
      'No AI models configured. Add a default model at /console/ai-models'
    );
    const el = (await fixture(
      html`<policy-generate-dialog .open=${true}></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    await el.updateComplete;
    (el as any)._prompt = 'deny pii';
    el.requestUpdate();
    await el.updateComplete;
    const generateBtn = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.trim()?.includes('Suggest a rule'));
    generateBtn!.click();
    await waitUntil(() => (el as any)._error !== '', 'Error was not set');
    await el.updateComplete;
    const link = el.shadowRoot!.querySelector('a.models-link');
    expect(link?.getAttribute('href')).to.equal('/console/ai-models');
  });
});
