/**
 * Sensitive data tab: the Classifiers section and the classifier test box
 * (#2760 §12).
 *
 * protects=editing a classifier writes back through the sensitive_data
 * block, the model picker offers only local models, status shows latency and
 * reachability, and the Test it box calls the classifier test endpoint and
 * shows verdict, category and confidence; fails_when=an untouched stored
 * classifier changes on save, a hosted model is offered, or the test box
 * calls the detector endpoint for a classifier; no_claim=server validation
 * and the classifier call itself (backend tests).
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { parse } from 'yaml';
import './sensitive-data-panel.ts';
import type { SensitiveDataPanel } from './sensitive-data-panel';
import { noteEdition, resetRunLocation } from '../utils/run-location';

const POLICY = `version: "1.0"
sensitive_data:
  detectors:
    classifiers:
      - name: program_secrets
        model: local-classifier
        policy: Flag internal program names.
        timeout_ms: 20000
        categories:
          - name: program_name
            description: An internal program
        examples:
          - text: the Tidewater rework slips to March
            verdict: sensitive
            category: program_name
          - text: gain falls off with distance
            verdict: clean
`;

const STATUS = {
  enabled: true,
  local_models: ['local-classifier', 'runner-small'],
  classifiers: [
    {
      name: 'program_secrets',
      model: 'local-classifier',
      local: true,
      problem: null,
      last_latency_ms: 840,
      last_seen_at: '2026-12-04T10:00:00Z',
      blocked_unavailable_last_hour: 0,
    },
  ],
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('sensitive-data-panel classifiers', () => {
  let sandbox: sinon.SinonSandbox;
  let calls: Array<{ url: string; body: any }>;

  beforeEach(() => {
    sandbox = sinon.createSandbox();
    calls = [];
    localStorage.setItem('accessToken', 'test-access-token');
    sandbox
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({
          url,
          body: init?.body ? JSON.parse(String(init.body)) : null,
        });
        if (url.includes('/sensitive-data/types')) {
          return json({ types: [], default_types: [] });
        }
        if (url.includes('/classifiers/status')) return json(STATUS);
        if (url.includes('/classifiers/program_secrets/test')) {
          return json({
            classifier: 'program_secrets',
            model: 'local-classifier',
            threshold: 0.7,
            max_chunk_chars: 8000,
            verdict: 'sensitive',
            category: 'program_name',
            confidence: 0.93,
            flagged: true,
            unavailable: null,
            latency_ms: 812.4,
            calls: 1,
          });
        }
        return json({}, 404);
      });
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.removeItem('accessToken');
  });

  async function mount(policyYaml = POLICY) {
    const el = await fixture<SensitiveDataPanel>(
      html`<sensitive-data-panel
        .policyYaml=${policyYaml}
      ></sensitive-data-panel>`
    );
    await waitUntil(
      () => (el as any)._classifierStatus,
      'classifier status not loaded'
    );
    await el.updateComplete;
    return el;
  }

  const $ = <T extends Element>(el: SensitiveDataPanel, selector: string) =>
    el.shadowRoot!.querySelector<T>(selector)!;

  it('starts one new classifier, goes to its name and reuses an empty one', async () => {
    const el = await mount();
    await el.addClassifier();
    await el.addClassifier();
    const names = el.shadowRoot!.querySelectorAll<HTMLInputElement>(
      '[data-testid="classifier-name"]'
    );
    expect([...names].map((input) => input.value)).to.deep.equal([
      'program_secrets',
      '',
    ]);
    expect(el.shadowRoot!.activeElement).to.equal(names[1]);
    // It is a draft on this page. Nothing was sent.
    expect(calls.every((call) => call.body === null)).to.equal(true);
  });

  it('names the setting only where the reader can change it', async () => {
    const { enabled } = STATUS;
    STATUS.enabled = false;
    try {
      const text = async () =>
        $(await mount(), '#sd-classifiers + .hint').textContent!.replace(
          /\s+/g,
          ' '
        );
      noteEdition('cloud');
      expect(await text()).to.contain('off on this server');
      expect(await text()).not.to.contain('PRELOOP_CLASSIFIER_DETECTOR');
      noteEdition('oss');
      expect(await text()).to.contain('PRELOOP_CLASSIFIER_DETECTOR');
    } finally {
      STATUS.enabled = enabled;
      resetRunLocation();
    }
  });

  const generated = (el: SensitiveDataPanel) =>
    parse($(el, '[data-testid="sensitive-yaml"]').textContent || '');

  it('renders a stored classifier with status and writes it back unchanged', async () => {
    const el = await mount();
    await waitUntil(() =>
      $(el, '[data-testid="classifier-status"]').textContent!.includes('840')
    );
    expect(
      $<HTMLInputElement>(el, '[data-testid="classifier-name"]').value
    ).to.equal('program_secrets');
    const status = $(el, '[data-testid="classifier-status"]').textContent!;
    expect(status).to.contain('Local model reachable');
    expect(status).to.contain('last latency 840 ms');
    expect(generated(el)).to.deep.equal({
      sensitive_data: parse(POLICY).sensitive_data,
    });
    expect(
      el.shadowRoot!.querySelector('[data-testid="sensitive-diff"]')
    ).to.equal(null);
  });

  it('offers only local models in the picker', async () => {
    const el = await mount();
    const options = Array.from(
      $(el, 'select[data-testid="classifier-model"]').querySelectorAll('option')
    ).map((option) => option.value);
    expect(options).to.deep.equal(['', 'local-classifier', 'runner-small']);
  });

  it('writes an edited threshold and policy into the block', async () => {
    const el = await mount();
    const threshold = $<HTMLInputElement>(
      el,
      '[data-testid="classifier-threshold"]'
    );
    threshold.value = '0.85';
    threshold.dispatchEvent(new Event('input'));
    const policy = $<HTMLTextAreaElement>(
      el,
      '[data-testid="classifier-policy"]'
    );
    policy.value = 'Flag internal program names and network layouts.';
    policy.dispatchEvent(new Event('input'));
    await el.updateComplete;
    const [classifier] = generated(el).sensitive_data.detectors.classifiers;
    expect(classifier.threshold).to.equal(0.85);
    expect(classifier.policy).to.equal(
      'Flag internal program names and network layouts.'
    );
    expect(classifier.timeout_ms).to.equal(20000);
  });

  it('adds a classifier and blocks save until it is complete', async () => {
    const el = await mount('version: "1.0"\n');
    const spy = sinon.spy();
    el.addEventListener('sensitive-data-save', spy);
    $<HTMLButtonElement>(el, '[data-testid="classifier-add"]').click();
    await el.updateComplete;
    $<HTMLButtonElement>(el, '[data-testid="sensitive-save"]').click();
    await el.updateComplete;
    expect(spy.called).to.equal(false);
    expect(el.shadowRoot!.textContent).to.contain('Pick a local model.');
  });

  it('tests the selected classifier and shows its verdict', async () => {
    const el = await mount();
    const select = $<HTMLSelectElement>(
      el,
      '[data-testid="sensitive-test-with"]'
    );
    select.value = 'program_secrets';
    select.dispatchEvent(new Event('change'));
    const textarea = $<HTMLTextAreaElement>(el, '#sd-test-text');
    textarea.value = 'the Example Co rework slips';
    textarea.dispatchEvent(new Event('input'));
    await el.updateComplete;
    $<HTMLButtonElement>(el, '[data-testid="sensitive-test"]').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="classifier-test-result"]')
    );
    const call = calls.find((c) => c.url.endsWith('/test'))!;
    expect(call.url).to.contain('/policies/classifiers/program_secrets/test');
    expect(call.body).to.deep.equal({ text: 'the Example Co rework slips' });
    expect(calls.some((c) => c.url.includes('/sensitive-data/test'))).to.equal(
      false
    );
    const text = $(el, '[data-testid="classifier-test-result"]').textContent!;
    expect(text).to.contain('sensitive');
    expect(text).to.contain('program_name');
    expect(text).to.contain('0.93');
    expect(text).to.contain('812 ms');
  });
});
