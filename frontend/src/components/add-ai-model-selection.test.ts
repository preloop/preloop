import { expect } from '@open-wc/testing';
import { render } from 'lit';
import { AddModel } from './add-model';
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

describe('Additional model choices', () => {
  function draft(guided = false, provider = 'bedrock'): AddAIModelModal {
    const modal = guided ? new AddModel() : new AddAIModelModal();
    modal.attachShadow({ mode: 'open' });
    modal['_currentModel'] = {
      provider_name: provider,
      model_identifier: 'a',
    };
    modal['_modelSuggestions'] = ['a', 'b', 'c'];
    modal['_additionalModelIds'] = ['b'];
    return modal;
  }

  function draw(modal: AddAIModelModal): ShadowRoot {
    const root = modal.shadowRoot!;
    render(modal['modelFields'](), root, { host: modal });
    return root;
  }

  function change(value: string | string[]): Event {
    return { target: { value } } as unknown as Event;
  }

  describe('Classic manual fallback', () => {
    function fallback(): AddAIModelModal {
      const modal = new AddAIModelModal();
      modal.attachShadow({ mode: 'open' });
      modal['_currentModel'] = { provider_name: 'custom' };
      expect(input(modal)).to.equal(null);
      modal['_modelsFetchError'] = 'Listing unavailable';
      expect(input(modal)?.value).to.equal('');
      modal['_handleCustomModelInput'](change('manual'));
      expect(input(modal)?.value).to.equal('manual');
      modal['_isFetchingModels'] = true;
      modal['_modelsFetchError'] = null;
      return modal;
    }

    function input(modal: AddAIModelModal): HTMLInputElement | null {
      return draw(modal).querySelector('[data-field="model_identifier"]');
    }

    it('keeps the ID editable through a stalled refresh', () => {
      const modal = fallback();
      expect(input(modal)?.value).to.equal('manual');
      expect(input(modal)?.hasAttribute('disabled')).to.equal(false);
      modal['_handleCustomModelInput'](change(''));
      expect(input(modal)?.value).to.equal('');
      modal['_handleCustomModelInput'](change('corrected'));
      expect(input(modal)?.value).to.equal('corrected');
      expect(draw(modal).querySelector('[multiple]')).to.equal(null);
      expect(modal['_reviewModels']().extras).to.deep.equal([]);
    });

    it('keeps the ID after Save cancels discovery and fails', () => {
      const modal = fallback();
      const finish = modal['_beginSave']();
      expect(modal['_isFetchingModels']).to.equal(false);
      expect(input(modal)?.hasAttribute('disabled')).to.equal(true);
      modal['_formError'] = 'Save failed';
      finish();
      expect(input(modal)?.value).to.equal('manual');
      expect(input(modal)?.hasAttribute('disabled')).to.equal(false);
      modal['_handleCustomModelInput'](change('corrected'));
      expect(input(modal)?.value).to.equal('corrected');
      const plan = modal['_reviewModels']();
      expect(plan.primary).to.equal('corrected');
      expect(plan.extras).to.deep.equal([]);
    });

    it('returns to the picker without selecting hidden extras', () => {
      const modal = fallback();
      modal['_isFetchingModels'] = false;
      modal['_setModelSuggestions'](['manual', 'b', 'c']);
      expect(input(modal)).to.equal(null);
      const picker = draw(modal).querySelector<HTMLSelectElement>(
        '[data-field="model_selection"]'
      );
      expect(picker?.value).to.equal('manual');
      expect(modal['_reviewModels']().extras).to.deep.equal([]);
      modal['_handleModelNameChange'](change('b'));
      modal['_handleAdditionalModelsChange'](change(['c']));
      draw(modal);
      expect(picker?.value).to.equal('b');
      expect(modal['_reviewModels']().extras).to.deep.equal(['c']);
    });
  });

  describe('Classic Save during model discovery', () => {
    function listed(): AddAIModelModal {
      const modal = draft(false, 'custom');
      modal['_currentModel'].api_endpoint = 'https://example.com';
      modal['_currentModel'].model_kind = 'stt';
      modal['_currentModel'].name = 'a';
      modal['_handleAdditionalModelsChange'](change(['b', 'c']));
      draw(modal);
      return modal;
    }

    // Let the listing settle at a chosen point, even when aborted.
    function refresh(
      modal: AddAIModelModal
    ): (result: string[] | Error) => Promise<void> {
      let settle!: (result: string[] | Error) => void;
      const pending = new Promise<string[] | Error>((resolve) => {
        settle = resolve;
      });
      modal['_fetchModelSuggestionsForProvider'] = async () => {
        const result = await pending;
        if (result instanceof Error) throw result;
        return { models: result, source: 'live' };
      };
      const done = modal['_fetchModelsForCurrentProvider']();
      return (result) => {
        settle(result);
        return done;
      };
    }

    const outcomes: [string, string[] | Error][] = [
      ['reduced list', ['a', 'c']],
      ['empty list', []],
      ['error', new Error('Listing unavailable')],
    ];
    for (const [label, result] of outcomes) {
      it(`keeps both extras after a late refresh (${label})`, async () => {
        const modal = listed();
        const complete = refresh(modal);
        const signal = modal['_discoveryController']!.signal;
        draw(modal);
        modal['_syncFormFromDom']();
        const finish = modal['_beginSave']();
        const plan = modal['_reviewModels']();
        await complete(result);
        expect(modal['_ownsSelection'](plan)).to.equal(true);
        expect(plan.extras).to.deep.equal(['b', 'c']);
        expect(signal.aborted).to.equal(true);
        expect(modal['_isFetchingModels']).to.equal(false);
        expect(modal['_modelsFetchError']).to.equal(null);
        expect(draw(modal).textContent).not.to.contain('Removed from Also add');
        finish();
      });
    }

    it('keeps the remaining choice when refresh finishes between extras', async () => {
      const modal = listed();
      const complete = refresh(modal);
      const finish = modal['_beginSave']();
      const plan = modal['_reviewModels']();
      const choices = [];
      for (const id of plan.extras) {
        if (!modal['_ownsSelection'](plan)) break;
        choices.push(id);
        if (id === 'b') await complete(['a', 'c']);
      }
      expect(choices).to.deep.equal(['b', 'c']);
      finish();
    });

    it('rejects a queued refresh before it can start or clear the picker', async () => {
      const modal = listed();
      const finish = modal['_beginSave']();
      const plan = modal['_reviewModels']();
      const complete = refresh(modal);
      expect(modal['_isFetchingModels']).to.equal(false);
      await complete([]);
      expect(modal['_ownsSelection'](plan)).to.equal(true);
      finish();
    });

    it('ignores queued automatic listings while saving', async () => {
      const modal = listed();
      const finish = modal['_beginSave']();
      const plan = modal['_reviewModels']();
      modal['_fetchModelSuggestionsForProvider'] = async () => ({
        models: [],
        source: 'live',
      });
      modal['_handleServiceKindChange'](change('stt'));
      await modal['_handleProviderChange'](change('custom'));
      expect(modal['_ownsSelection'](plan)).to.equal(true);
      finish();
    });

    it('allows a fresh listing after failure and ignores the old completion', async () => {
      const modal = listed();
      const old = refresh(modal);
      const late = refresh(modal);
      const finish = modal['_beginSave']();
      finish();
      await late([]);
      expect(modal['_additionalModelIds']).to.deep.equal(['b', 'c']);
      const current = refresh(modal);
      await old(new Error('Late error'));
      expect(modal['_isFetchingModels']).to.equal(true);
      expect(modal['_modelsFetchError']).to.equal(null);
      await current(['a', 'c']);
      expect(modal['_additionalModelIds']).to.deep.equal(['c']);
      expect(modal['_isFetchingModels']).to.equal(false);
      expect(draw(modal).textContent).to.contain('Removed from Also add · b');
    });

    it('keeps a manual ID available while a refresh is pending', async () => {
      const modal = listed();
      modal['_handleModelNameChange'](change('other'));
      modal['_handleCustomModelInput'](change('manual'));
      const complete = refresh(modal);
      draw(modal);
      modal['_syncFormFromDom']();
      const finish = modal['_beginSave']();
      const plan = modal['_reviewModels']();
      await complete(['a', 'c']);
      expect(plan.primary).to.equal('manual');
      expect(plan.extras).to.deep.equal([]);
      expect(modal['_ownsSelection'](plan)).to.equal(true);
      finish();
    });

    it('does not unlock a later save when a previous dialog finishes', async () => {
      const modal = listed();
      const previous = modal['_beginSave']();
      const original = modal['_reviewModels']();
      modal['_isSubmitting'] = false;
      modal['_additionalModelIds'] = ['b', 'c'];
      const finish = modal['_beginSave']();
      const plan = modal['_reviewModels']();
      previous();
      await refresh(modal)([]);
      expect(modal['_ownsSelection'](original)).to.equal(false);
      expect(modal['_ownsSelection'](plan)).to.equal(true);
      finish();
    });
  });

  for (const guided of [false, true]) {
    describe(guided ? 'Guided' : 'Classic', () => {
      it('disarms extras on Other even if the manual ID matches a choice', () => {
        for (const id of [' b ', 'custom']) {
          const modal = draft(guided);
          modal['_handleModelNameChange'](change('other'));
          modal['_handleCustomModelInput'](change(id));
          const root = draw(modal);
          expect(root.querySelector('[multiple]')).to.equal(null);
          expect(root.textContent).to.contain('Removed from Also add');
          modal['_syncFormFromDom']();
          expect(modal['_reviewModels']().extras).to.deep.equal([]);
          modal['_handleModelNameChange'](change('a'));
          expect(modal['_additionalModelIds']).to.deep.equal([]);
        }
      });

      it('keeps visible choices across unchanged sync and refresh', () => {
        for (const provider of ['bedrock', 'custom']) {
          const modal = draft(guided, provider);
          const selection = modal['_additionalModelIds'];
          modal['_setModelSuggestions'](['c', 'a', 'b']);
          draw(modal);
          modal['_syncFormFromDom']();
          const plan = modal['_reviewModels']();
          expect(plan.extras).to.deep.equal(['b']);
          expect(plan.selection).to.equal(selection);
          expect(modal['_ownsSelection'](plan)).to.equal(true);
        }
      });

      it('drops vanished extras and keeps a vanished primary editable', () => {
        const modal = draft(guided, 'custom');
        modal['_additionalModelIds'] = ['b', 'c'];
        modal['_setModelSuggestions'](['a', 'c']);
        expect(modal['_additionalModelIds']).to.deep.equal(['c']);
        modal['_setModelSuggestions'](['b', 'c']);
        expect(modal['_additionalModelIds']).to.deep.equal([]);
        const manual = draw(modal).querySelector<HTMLInputElement>(
          '[data-field="model_identifier"]'
        );
        expect(manual?.value).to.equal('a');
      });

      it('disarms an empty or failed listing and never restores old IDs', () => {
        const modal = draft(guided);
        modal['_setModelSuggestions']([]);
        expect(modal['_additionalModelIds']).to.deep.equal([]);
        modal['_setModelSuggestions'](['a', 'b']);
        expect(modal['_additionalModelIds']).to.deep.equal([]);
      });

      it('reconciles a missed primary change and a cleared choice', () => {
        const modal = draft(guided);
        modal['_additionalModelIds'] = ['b', 'c'];
        const picker = draw(modal).querySelector<HTMLSelectElement>(
          'sl-select:not([multiple])'
        )!;
        picker.value = 'b';
        modal['_syncFormFromDom']();
        expect(modal['_currentModel'].model_identifier).to.equal('b');
        expect(modal['_additionalModelIds']).to.deep.equal(['c']);
        picker.value = '';
        modal['_syncFormFromDom']();
        expect(modal['_additionalModelIds']).to.deep.equal([]);
      });

      it('does not rearm a stale picker after a manual or provider change', () => {
        for (const field of ['model_identifier', 'provider_name']) {
          const modal = draft(guided);
          const root = draw(modal);
          const input = document.createElement('input');
          input.dataset.field = field;
          input.value = field === 'model_identifier' ? 'c' : 'custom';
          root.append(input);
          modal['_syncFormFromDom']();
          expect(modal['_reviewModels']().extras).to.deep.equal([]);
        }
      });

      it('uses the visible extras and excludes a trimmed primary and duplicates', () => {
        const modal = draft(guided);
        modal['_currentModel'].model_identifier = ' a ';
        modal['_additionalModelIds'] = ['c', 'a', 'b', 'c', 'gone', ' a '];
        const control = draw(modal).querySelector('[multiple]')!;
        expect(modal['_reviewModels']().extras).to.deep.equal(['c', 'b']);
        Object.assign(control, { value: ['b'] });
        modal['_syncFormFromDom']();
        expect(modal['_reviewModels']().extras).to.deep.equal(['b']);
        control.remove();
        expect(modal['_reviewModels']().extras).to.deep.equal([]);
      });

      it('rejects a replaced selection and never substitutes an edited batch', () => {
        const modal = draft(guided);
        draw(modal);
        const plan = modal['_reviewModels']();
        modal['_currentModel'].model_identifier = 'c';
        expect(modal['_ownsSelection'](plan)).to.equal(false);
        modal['_currentModel'].model_identifier = 'a';
        modal['_additionalModelIds'][0] = 'c';
        expect(plan.extras).to.deep.equal(['b']);
        expect(modal['_ownsSelection'](plan)).to.equal(false);
        modal['_additionalModelIds'] = ['b'];
        expect(modal['_ownsSelection'](plan)).to.equal(false);
      });
    });
  }

  it('disarms a missed manual change or a missed endpoint change', () => {
    for (const field of ['model_identifier', 'api_endpoint']) {
      const modal = draft(false, 'custom');
      const input = document.createElement('input');
      input.dataset.field = field;
      input.value = field === 'model_identifier' ? 'b' : 'https://example.com';
      modal.shadowRoot!.append(input);
      modal['_syncFormFromDom']();
      expect(modal['_additionalModelIds']).to.deep.equal([]);
    }
  });

  it('shows only the reviewed extras after Back and a new choice', () => {
    const modal = draft(true) as AddModel;
    const review = (): string => {
      modal['step'] = 1;
      draw(modal);
      modal['_syncFormFromDom']();
      modal['_reviewedModels'] = modal['_reviewModels']();
      modal['step'] = 2;
      render(modal['body'](), modal.shadowRoot!, { host: modal });
      return modal.shadowRoot!.textContent || '';
    };
    expect(review()).to.contain('Also sharing this sign-in · b');
    const original = modal['_reviewedModels']!;
    modal['_handleModelNameChange'](change('b'));
    modal['_handleAdditionalModelsChange'](change(['c', 'b', 'c']));
    expect(modal['_ownsSelection'](original)).to.equal(false);
    expect(review()).to.contain('Also sharing this sign-in · c');
    expect(modal['_reviewedModels']!.extras).to.deep.equal(['c']);
    modal['_handleModelNameChange'](change('other'));
    modal['_handleCustomModelInput'](change('c'));
    expect(review()).not.to.contain('Also sharing');
  });

  it('names unattempted extras when the sign-in cannot be reused', () => {
    const modal = draft();
    const warning = modal['_additionalModelsWarning'](
      ['a'],
      ['b', 'c'],
      'skipped'
    );
    expect(warning).to.contain('Added a.');
    expect(warning).to.contain('Did not attempt b, c');
    expect(modal['_formError']).to.equal(warning);
  });

  it('distinguishes confirmed successes from uncertain results', () => {
    const modal = draft(true);
    const warning = modal['_additionalModelsWarning'](
      ['a', 'b'],
      ['c'],
      'unconfirmed'
    );
    expect(warning).to.equal(
      'Added a, b. Could not confirm c. Check Models before adding again.'
    );
    expect(modal['_formError']).to.equal(warning);
  });
});
