import { expect } from '@open-wc/testing';
import { render } from 'lit';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { AddAIModelModal } from './add-ai-model-modal';
import { AddModel } from './add-model';

describe('Gateway aliases in guided model setup', () => {
  let draft: AddModel;
  let root: ShadowRoot;
  const base = 'custom/small';
  const draw = (step: number): void => {
    draft['step'] = step;
    render(draft.render(), root, { host: draft });
  };
  const input = (field: string): HTMLInputElement =>
    root.querySelector<HTMLInputElement>(`[data-field="${field}"]`)!;
  const type = (field: string, value: string): void => {
    const control = input(field);
    control.value = value;
    control.dispatchEvent(new CustomEvent('sl-input'));
  };

  beforeEach(() => {
    setConsoleSession({
      enabled: true,
      permissions: ['view_ai_models', 'create_ai_models'],
      cache: new ConsoleReadCache({
        person: 'reader',
        effectivePerson: 'reader',
        account: 'example',
        scope: 'example',
        accessRevision: 'one',
      }),
    });
    // Render only the draft. Connecting would start the live directory reads.
    draft = new AddModel();
    root = draft.attachShadow({ mode: 'open' });
    draft.open = true;
    draft.takenGatewayAliases = new Set([base, base + '-api']);
    draft['connectionId'] = 'saved';
    draft['_currentModel'] = {
      name: 'Example',
      model_kind: 'llm',
      provider_name: 'custom',
      model_identifier: 'small',
    };
    draw(1);
  });

  afterEach(() => setConsoleSession(null));

  it('uses the suggested alias in Review and advice and follows a new ID after Back', () => {
    const suggested = base + '-api-2';
    expect(input('model_alias').value).to.equal(suggested);
    draft['_syncFormFromDom']();
    draw(2);
    expect(root.textContent).to.include('· ' + suggested);
    expect(root.textContent).to.include('A call to ' + suggested + ' ');
    expect(draft['_buildMetaDataForSubmit']().gateway).to.include({
      model_alias: suggested,
    });
    draw(1);
    type('model_identifier', 'large');
    draw(1);
    expect(input('model_alias').value).to.equal('custom/large');
  });

  it('keeps a trimmed choice separate from the provider ID and extra aliases', () => {
    type('model_alias', '  team/blue  ');
    draft['_syncFormFromDom']();
    draw(2);
    expect(root.textContent).to.include('Model ID · small');
    expect(root.textContent).to.include('· team/blue');
    expect(root.textContent).to.include('A call to team/blue ');
    expect(draft['_currentModel'].model_identifier).to.equal('small');
    expect(draft['_buildMetaDataForSubmit']().gateway).to.include({
      model_alias: 'team/blue',
    });
    expect(
      draft['_buildMetaDataForSubmit']('large', new Set(['custom/large']))
        .gateway
    ).to.include({
      model_alias: 'custom/large-api',
    });
    draw(1);
    type('model_alias', '  ');
    draw(2);
    expect(root.textContent).to.include('A call to custom/small-api-2 ');
  });

  it('uses one deployment ID for the Azure suggestion and draft metadata', () => {
    draft['_currentModel'] = { provider_name: 'azure', model_kind: 'llm' };
    draw(1);
    expect(
      root.querySelectorAll('[data-field="model_identifier"]')
    ).to.have.length(1);
    type('model_identifier', 'deployment');
    draw(1);
    draft['_syncFormFromDom']();
    expect(input('model_alias').value).to.equal('azure/deployment');
    expect(draft['_buildMetaDataForSubmit']().gateway).to.include({
      model_alias: 'azure/deployment',
    });
  });

  it('reads later account routes without replacing a manual choice', async () => {
    draft.takenGatewayAliases = new Set();
    draft.aliasSource = {
      page: async (cursor) => ({
        items:
          cursor === null
            ? [
                { ownership: 'Account', alias: base },
                { ownership: 'Account', alias: null },
              ]
            : [
                { ownership: 'Account', alias: base + '-api' },
                { ownership: 'Shared', alias: base + '-api-2' },
                { ownership: 'Built-in', alias: base + '-api-3' },
              ],
        nextCursor: cursor === null ? 'more' : null,
      }),
    };
    const read = draft['loadAliases']();
    type('model_alias', 'team/green');
    await read;
    draw(1);
    expect([...draft.takenGatewayAliases]).to.deep.equal([base, base + '-api']);
    expect(input('model_alias').value).to.equal('team/green');
    type('model_alias', '  custom/small  ');
    await draft['advance'](new Event('click'));
    expect(draft['step']).to.equal(1);
    expect(draft['_formError']).to.include('gateway alias');
    expect(draft['_currentModel'].model_identifier).to.equal('small');
  });

  it('ignores a late alias page after the draft closes', async () => {
    draft.aliasSource = {
      page: async () => ({ items: [], nextCursor: null }),
    };
    const read = draft['loadAliases']();
    draft['lifetime'].abort();
    await read;
    expect([...draft.takenGatewayAliases]).to.deep.equal([base, base + '-api']);
  });

  it('keeps manual entry on an unavailable page and drops a refused scope', async () => {
    draft.aliasSource = {
      page: async () => {
        throw new Error('Unavailable');
      },
    };
    await draft['loadAliases']();
    draw(1);
    expect(root.textContent).to.include('Could not check all gateway aliases');
    expect(input('model_alias').disabled).to.be.false;
    draft.aliasSource = {
      page: async () => {
        throw Object.assign(new Error('Refused'), { status: 403 });
      },
    };
    await draft['loadAliases']();
    draw(1);
    expect(input('model_alias')).to.be.null;
  });

  it('uses the saved custom route for model-only advice and keeps its URL', () => {
    const modal = new AddAIModelModal();
    modal.modelOnly = true;
    modal.open = true;
    modal.model = {
      id: 'example',
      name: 'Example',
      provider_name: 'custom',
      model_identifier: 'small',
      created_at: '',
      updated_at: '',
      meta_data: {
        gateway: {
          enabled: true,
          model_alias: 'team/blue',
          url: 'https://example.com/v1',
        },
      },
    };
    modal['_populateForm']();
    render(modal.render(), root, { host: modal });
    expect(root.textContent).to.include('A call to team/blue ');
    expect(modal['_buildMetaDataForSubmit']().gateway).to.include({
      model_alias: 'team/blue',
      url: 'https://example.com/v1',
    });
  });
});
