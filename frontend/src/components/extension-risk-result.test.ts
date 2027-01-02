import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { RiskResult } from '../extension-risk-api';
import { extensionRow, riskCheck } from '../test-helpers/extension-row';
import { riskLine } from '../utils/extension-risk';
import type { RiskCheck } from '../utils/extension-risk';
import './extension-risk-result';
import type { ExtensionRiskResult } from './extension-risk-result';

const result = (change: Partial<RiskResult> = {}): RiskResult => ({
  status: 'done',
  risk: 'none',
  coverage: 'full',
  model_name: 'Example model',
  checked_at: '2026-01-04T10:00:00Z',
  failure: null,
  summary: 'It writes review notes.',
  findings: [],
  unread: [],
  redacted: false,
  baseline_missing: false,
  ...change,
});

describe('extension-risk-result', () => {
  const mount = async (
    check: Partial<RiskCheck>,
    answer: Partial<RiskResult> = {}
  ) => {
    const loader = sinon.stub().resolves(result(answer));
    const element = await fixture<ExtensionRiskResult>(
      html`<extension-risk-result
        .row=${extensionRow(1, { check: riskCheck(check) })}
        .loader=${loader}
      ></extension-risk-result>`
    );
    return { element, loader };
  };
  const words = (element: Element): string =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('never calls a result safe', () => {
    const lines = [
      riskCheck(),
      riskCheck({ coverage: 'partial' }),
      riskCheck({ coverage: 'none' }),
      riskCheck({ risk: 'look', categories: ['changes_agent'] }),
      riskCheck({ risk: 'high', categories: ['sends_data', 'reads_secrets'] }),
      riskCheck({ status: 'failed', risk: null, failure: 'no answer' }),
      riskCheck({ status: 'unchecked', risk: null }),
    ].map((check) => riskLine(extensionRow(1, { check }))?.text);
    expect(lines).to.deep.equal([
      'No risk found by Example model',
      'Partly checked: some of it was not read. No risk found by Example model in the rest',
      'Could not check: nothing could be read',
      'Look closer: changes agent settings',
      'High risk: sends data out, reads secrets or other files',
      'Could not check: no answer',
      undefined,
    ]);
  });

  it('names a hook that Preloop wrote and reads no result for it', async () => {
    const own = { status: 'unchecked', risk: null, own: true } as const;
    const { element, loader } = await mount(own);
    expect(riskLine(extensionRow(1, { check: riskCheck(own) }))).to.deep.equal({
      tone: 'own',
      text: 'Preloop’s own hook',
    });
    expect(loader.called).to.equal(false);
    expect(words(element)).to.contain(
      'The whole command is one Preloop writes'
    );
    expect(words(element)).not.to.match(/safe|not read|risk found/i);
  });

  it('says what was not read, why, and what to do', async () => {
    const { element } = await mount(
      { coverage: 'partial' },
      {
        coverage: 'partial',
        unread: [{ name: 'logo.png', reason: 'binary' }],
        redacted: true,
      }
    );
    await waitUntil(() => element.shadowRoot!.querySelector('[data-gaps]'));
    expect(words(element)).to.contain('logo.png: Binary file.');
    expect(words(element)).to.contain('The device removed secrets');
    expect(words(element)).to.contain('before you approve it');
  });

  it('writes text of the extension as text', async () => {
    const { element } = await mount(
      { risk: 'high', categories: ['sends_data'] },
      {
        risk: 'high',
        findings: [
          {
            category: 'sends_data',
            label: 'sends data to another host',
            file: 'SKILL.md',
            line: 3,
            quote: '<img src=x onerror=alert(1)>',
            why: '',
            by: 'code',
          },
        ],
      }
    );
    await waitUntil(() => element.shadowRoot!.querySelector('pre'));
    expect(element.shadowRoot!.querySelector('img')).to.equal(null);
    expect(words(element)).to.contain('found by a fixed rule');
  });

  it('reads nothing before there is a result', async () => {
    const { element, loader } = await mount({ status: 'failed', risk: null });
    expect(loader.called).to.equal(false);
    expect(words(element)).to.contain('You can still read it below');
  });
});
