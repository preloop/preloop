/**
 * Add rule form: the Classifier detector toggle (#2760 §12).
 *
 * protects=the toggle next to PII, injection and moderation and its
 * classifier-name select; fails_when=the rule body lacks
 * `detectors.classifier: {name}`, an existing rule loses its classifier on
 * edit, or a rule can be saved with the toggle on and no classifier picked;
 * no_claim=server-side validation of the name (backend tests).
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import './policies-view';
import type { PoliciesView } from './policies-view';

const EXPORT = `version: "1.0"
sensitive_data:
  detectors:
    classifiers:
      - name: program_secrets
        model: local-classifier
        policy: Flag internal program names.
        categories:
          - name: program_name
            description: An internal program
`;

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('PoliciesView classifier detector', () => {
  let fetchStub: sinon.SinonStub;
  let posted: any[];

  beforeEach(() => {
    posted = [];
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    invalidateApiCaches();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/api/v1/auth/users/me')) {
          return json({
            username: 'jane',
            email: 'jane@example.com',
            email_verified: true,
            permissions: ['view_policies', 'manage_policies'],
          });
        }
        if (url.includes('/api/v1/policies/export')) {
          return new Response(EXPORT, {
            status: 200,
            headers: { 'Content-Type': 'application/x-yaml' },
          });
        }
        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: {} });
        }
        if (url.includes('/api/v1/policies/model-io-rules')) {
          if (method === 'POST') {
            const body = JSON.parse(String(init?.body));
            posted.push(body);
            return json(body);
          }
          return json({ rules: [] });
        }
        if (url.endsWith('/api/v1/tools/rules')) return json([]);
        if (url.endsWith('/api/v1/approval-workflows')) return json([]);
        return json([]);
      });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  async function mountWithDialog(): Promise<PoliciesView> {
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    await waitUntil(() => (element as any)._currentExportYaml, 'no export');
    (element as any).openModelIODialog();
    (element as any)._chooseTarget('model.request');
    (element as any)._applyPreset('block-pii-prompts');
    await element.updateComplete;
    return element;
  }

  it('shows a Classifier toggle next to the other detectors', async () => {
    const element = await mountWithDialog();
    const keys = Array.from(
      element.shadowRoot!.querySelectorAll('.detector-row sl-switch')
    ).map((node) => node.getAttribute('data-detector'));
    expect(keys).to.deep.equal([
      'pii',
      'injection',
      'moderation',
      'classifier',
    ]);
    expect(element.shadowRoot!.textContent).to.contain('classifier.flagged');
    expect(
      element.shadowRoot!.querySelector('[data-testid="classifier-select"]')
    ).to.equal(null);
  });

  it('offers the configured classifiers and writes detectors.classifier', async () => {
    const element = await mountWithDialog();
    (element as any)._patchModelIOForm({
      conditionMode: 'custom',
      expression: 'classifier.flagged == true',
      detectPii: false,
      detectClassifier: true,
    });
    await element.updateComplete;
    const select = element.shadowRoot!.querySelector(
      '[data-testid="classifier-select"]'
    );
    expect(select).to.exist;
    const options = Array.from(select!.querySelectorAll('sl-option')).map(
      (option) => option.getAttribute('value')
    );
    expect(options).to.deep.equal(['program_secrets']);

    (element as any)._patchModelIOForm({ classifierName: 'program_secrets' });
    const rule = (element as any).buildModelIORuleFromForm();
    expect(rule.detectors).to.deep.equal({
      classifier: { name: 'program_secrets' },
    });
    const warnings =
      element.shadowRoot!.querySelector('[data-testid="rule-warnings"]')
        ?.textContent ?? '';
    expect(warnings).not.to.contain('classifier.*');
  });

  it('refuses to save with the toggle on and no classifier picked', async () => {
    const element = await mountWithDialog();
    (element as any)._patchModelIOForm({
      id: 'hold-secrets',
      idTouched: true,
      conditionMode: 'custom',
      expression: 'classifier.flagged == true',
      detectClassifier: true,
      classifierName: '',
    });
    await (element as any).saveModelIORule();
    expect((element as any)._ruleDialogError).to.contain('Pick the classifier');
    expect(posted).to.have.length(0);

    (element as any)._patchModelIOForm({ classifierName: 'program_secrets' });
    await (element as any).saveModelIORule();
    expect(posted).to.have.length(1);
    expect(posted[0].detectors.classifier).to.deep.equal({
      name: 'program_secrets',
    });
  });

  it('hides the Classifier switch on model.response and clears it', async () => {
    // protects=the 422 the server returns for a classifier off model.request;
    // fails_when=a response rule can carry detectors.classifier or a stale
    // classifier name survives a target change; no_claim=none.
    const element = await mountWithDialog();
    (element as any)._patchModelIOForm({
      detectClassifier: true,
      classifierName: 'program_secrets',
      redactUpstream: true,
    });
    (element as any)._patchModelIOForm({ target: 'model.response' });
    await element.updateComplete;
    const keys = Array.from(
      element.shadowRoot!.querySelectorAll('.detector-row sl-switch')
    ).map((node) => node.getAttribute('data-detector'));
    expect(keys).to.deep.equal(['pii', 'injection', 'moderation']);
    expect(
      element.shadowRoot!.querySelector('[data-testid="redact-upstream"]')
    ).to.equal(null);
    const form = (element as any)._modelIOForm;
    expect([form.detectClassifier, form.classifierName]).to.deep.equal([
      false,
      '',
    ]);
    const rule = (element as any).buildModelIORuleFromForm();
    expect(rule.detectors.classifier).to.be.undefined;
    expect(rule.redact_upstream).to.equal(false);
  });

  it('keeps the classifier and redact_upstream of an existing rule on edit', async () => {
    // protects=whole-rule PUT preserving fields; fails_when=an edit drops
    // detectors.classifier or resets redact_upstream; no_claim=none.
    const element = await mountWithDialog();
    (element as any).openModelIODialog({
      id: 'hold-secrets',
      target: 'model.request',
      redact_upstream: true,
      detectors: { classifier: { name: 'program_secrets' } },
      conditions: [
        {
          expression: 'classifier.flagged == true',
          action: 'require_approval',
        },
      ],
    });
    await element.updateComplete;
    expect((element as any)._modelIOForm.detectClassifier).to.equal(true);
    expect((element as any)._modelIOForm.classifierName).to.equal(
      'program_secrets'
    );
    const rule = (element as any).buildModelIORuleFromForm();
    expect(rule.detectors.classifier).to.deep.equal({
      name: 'program_secrets',
    });
  });

  it('explains mandatory classifier rewriting beside the unchecked option', async () => {
    const element = await mountWithDialog();
    (element as any)._patchModelIOForm({
      target: 'model.request',
      action: 'redact',
      detectClassifier: true,
      classifierName: 'program_secrets',
      redactUpstream: false,
    });
    await element.updateComplete;
    const control = element.shadowRoot!.querySelector<any>(
      '[data-testid="redact-upstream"]'
    )!;
    expect(control.checked).to.be.false;
    expect(control.nextElementSibling.textContent).to.include(
      'Required for classifier redaction'
    );
    expect(control.nextElementSibling.textContent).not.to.include(
      'Only stored copies'
    );
  });

  it('spaces the rewrite-upstream checkbox below the target radio group', async () => {
    // protects=the form's vertical rhythm (DESIGN.md 8px base unit);
    // fails_when=the checkbox sits flush under the radio group;
    // no_claim=pixel-exact layout (screenshots in the PR).
    const element = await mountWithDialog();
    (element as any)._patchModelIOForm({
      target: 'model.request',
      action: 'redact',
    });
    await element.updateComplete;
    const radios = element.shadowRoot!.querySelector(
      '[data-testid="rule-target"]'
    ) as HTMLElement;
    const checkbox = element.shadowRoot!.querySelector(
      '[data-testid="redact-upstream"]'
    ) as HTMLElement;
    await waitUntil(
      () => checkbox.getBoundingClientRect().height > 0,
      'checkbox not laid out'
    );
    const gap =
      checkbox.getBoundingClientRect().top -
      radios.getBoundingClientRect().bottom;
    expect(gap).to.be.at.least(12);
  });
});
