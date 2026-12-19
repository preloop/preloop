import { expect } from '@open-wc/testing';
import { AddAIModelModal } from './add-ai-model-modal';

describe('Bedrock selections during form sync', () => {
  function sync(region: string): AddAIModelModal {
    const modal = new AddAIModelModal();
    const input = document.createElement('input');
    input.dataset.field = 'bedrock_region';
    input.value = region;
    modal.attachShadow({ mode: 'open' }).append(input);
    modal['_currentModel'] = {
      provider_name: 'bedrock',
      model_identifier: 'primary',
    };
    modal['_bedrockRegion'] = 'region-a';
    modal['_modelSuggestions'] = ['primary', 'extra-a', 'extra-b'];
    modal['_additionalModelIds'] = ['extra-a', 'extra-b'];
    // Keep only the discovery effect of a changed input.
    modal['_syncBedrockApiKey'] = () => modal['_clearModelDiscovery']();
    modal['_syncFormFromDom']();
    return modal;
  }

  it('keeps the listing and extras when the inputs are unchanged', () => {
    const modal = sync('region-a');
    expect(modal['_additionalModelIds']).to.deep.equal(['extra-a', 'extra-b']);
    expect(modal['_additionalModelChoices']).to.deep.equal([
      'extra-a',
      'extra-b',
    ]);
    expect(modal['_bedrockDiscoveryRevision']).to.equal(0);
  });

  it('invalidates stale choices on a region change missed by input handlers', () => {
    const modal = sync('region-b');
    expect(modal['_additionalModelIds']).to.deep.equal([]);
    expect(modal['_modelSuggestions']).to.deep.equal([]);
    expect(modal['_bedrockDiscoveryRevision']).to.equal(1);
    expect(modal['_currentModel'].model_identifier).to.equal('primary');
  });

  it('keeps the selection and suggested alias linked across guided review', () => {
    const modal = sync('region-a');
    const selection = modal['_additionalModelIds'];
    const alias = document.createElement('input');
    alias.dataset.field = 'model_alias';
    alias.placeholder = alias.value = 'bedrock/primary';
    modal.shadowRoot!.replaceChildren(alias);
    modal['_syncFormFromDom']();
    expect(modal['_gatewayAlias']).to.equal(null);
    alias.value = 'bedrock/custom';
    modal['_syncFormFromDom']();
    expect(modal['_gatewayAlias']).to.equal('bedrock/custom');
    expect(modal['_additionalModelIds']).to.equal(selection);
    expect(selection).to.deep.equal(['extra-a', 'extra-b']);
  });
});
