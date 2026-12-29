import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { RiskSettings } from '../extension-risk-api';
import './extension-risk-setting';
import type { ExtensionRiskSetting } from './extension-risk-setting';

const settings = (change: Partial<RiskSettings> = {}): RiskSettings => ({
  auto_check: false,
  ai_model_id: null,
  model_state: 'default',
  chosen_model_name: null,
  effective_model_name: 'Example model',
  default_model_name: 'Example model',
  can_edit: true,
  can_turn_on: true,
  models: [{ id: 'm2', name: 'Other model', provider_name: 'Example' }],
  ...change,
});

describe('extension-risk-setting', () => {
  const mount = async (
    value: RiskSettings,
    saver: sinon.SinonStub = sinon.stub().resolves(value)
  ) => {
    const element = await fixture<ExtensionRiskSetting>(
      html`<extension-risk-setting
        .loader=${async () => value}
        .saver=${saver}
      ></extension-risk-setting>`
    );
    await waitUntil(() => element.shadowRoot!.querySelector('section'));
    return { element, saver, root: element.shadowRoot! };
  };

  it('is off until somebody turns it on', async () => {
    const { root, saver } = await mount(settings());
    const toggle = root.querySelector('sl-switch')!;
    expect(toggle.checked).to.equal(false);
    expect(root.textContent).to.contain('nothing is sent until');
    toggle.click();
    await waitUntil(() => saver.called);
    expect(saver.firstCall.args[0]).to.deep.equal({ auto_check: true });
  });

  it('says what turning it on needs, and still lets it be turned off', async () => {
    const off = await mount(settings({ can_turn_on: false }));
    expect(off.root.querySelector('sl-switch')!.disabled).to.equal(true);
    expect(off.root.textContent).to.contain(
      'Turning it on also needs permission to manage agents.'
    );
    const on = await mount(settings({ can_turn_on: false, auto_check: true }));
    expect(on.root.querySelector('sl-switch')!.disabled).to.equal(false);
  });

  it('keeps the old state and says why when saving fails', async () => {
    const { root } = await mount(
      settings(),
      sinon.stub().rejects(new Error('Not allowed.'))
    );
    const toggle = root.querySelector('sl-switch')!;
    toggle.click();
    await waitUntil(() => root.querySelector('[role="alert"]'));
    expect(root.querySelector('[role="alert"]')!.textContent).to.equal(
      'Not allowed.'
    );
    expect(toggle.checked).to.equal(false);
  });

  it('chooses a model and says when the chosen one is gone', async () => {
    const { root, saver } = await mount(
      settings({ model_state: 'unavailable', chosen_model_name: 'Old model' })
    );
    expect(root.querySelector('[data-fallback]')!.textContent).to.contain(
      'Old model cannot be used'
    );
    const select = root.querySelector('sl-select')!;
    select.value = 'm2';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() => saver.called);
    expect(saver.firstCall.args[0]).to.deep.equal({ ai_model_id: 'm2' });
  });

  it('is read only for people who may not change it', async () => {
    const { root } = await mount(settings({ can_edit: false }));
    expect(root.querySelector('sl-switch')!.disabled).to.equal(true);
    expect(root.querySelector('sl-select')).to.equal(null);
  });
});
