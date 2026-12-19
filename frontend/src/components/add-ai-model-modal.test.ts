import { html, fixture, expect } from '@open-wc/testing';
import sinon, { SinonSandbox, SinonStub } from 'sinon';
import './add-ai-model-modal.ts';
import { AddAIModelModal } from './add-ai-model-modal';
import type { AIModel } from '../types';

const SECRET_ID = '11111111-1111-1111-1111-111111111111';

/** Payloads POSTed to the model-create endpoint, in call order. */
function createdModelPayloads(fetchStub: SinonStub): any[] {
  return fetchStub
    .getCalls()
    .filter(
      (call) =>
        String(call.args[0]).includes('/api/v1/ai-models') &&
        (call.args[1]?.method ?? 'GET') === 'POST'
    )
    .map((call) => JSON.parse(String(call.args[1].body)));
}

describe('AddAIModelModal multi-model per key', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();

    fetchStub = sandbox.stub(window, 'fetch');
    // Every create returns the same secret id, mimicking the server minting one
    // secret for the primary model and reusing it for the rest.
    fetchStub.callsFake(async (url: any, init: any) => {
      const target = String(url);
      if (target.includes('available-models')) {
        return new Response(
          JSON.stringify(['claude-sonnet-4-5', 'claude-haiku-4-5'])
        );
      }
      if (target.includes('/api/v1/ai-models') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        return new Response(
          JSON.stringify({
            id: `id-${body.model_identifier}`,
            ...body,
            credentials_secret_id: SECRET_ID,
          }),
          { status: 201 }
        );
      }
      return new Response(JSON.stringify([]));
    });

    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  /** Put the form into a submittable create-mode state. */
  const primeForm = async (additional: string[]) => {
    element.open = true;
    await element.updateComplete;
    (element as any)._currentModel = {
      name: 'Claude Sonnet',
      provider_name: 'anthropic',
      model_identifier: 'claude-sonnet-4-5',
      model_kind: 'llm',
      api_endpoint: 'https://api.anthropic.com',
      api_key: 'one-anthropic-key',
    };
    (element as any)._modelSuggestions = [
      'claude-sonnet-4-5',
      'claude-haiku-4-5',
    ];
    (element as any)._additionalModelIds = additional;
    (element as any)._syncFormFromDom = () => {};
    await element.updateComplete;
  };

  it('creates only the primary model when no extras are selected', async () => {
    await primeForm([]);

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payloads = createdModelPayloads(fetchStub);
    expect(payloads).to.have.lengthOf(1);
    expect(payloads[0].model_identifier).to.equal('claude-sonnet-4-5');
  });

  it('creates extra models that reuse the primary key secret', async () => {
    await primeForm(['claude-haiku-4-5']);

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payloads = createdModelPayloads(fetchStub);
    expect(payloads).to.have.lengthOf(2);

    // The primary mints the secret: it sends the raw key, not a secret id.
    expect(payloads[0].model_identifier).to.equal('claude-sonnet-4-5');
    expect(payloads[0].api_key).to.equal('one-anthropic-key');
    expect(payloads[0].credentials_secret_id).to.be.undefined;

    // The extra reuses that secret and never re-sends the key.
    expect(payloads[1].model_identifier).to.equal('claude-haiku-4-5');
    expect(payloads[1].credentials_secret_id).to.equal(SECRET_ID);
    expect(payloads[1].api_key).to.be.undefined;
    expect(payloads[1].is_default).to.equal(false);
  });

  it('gives each extra model its own gateway alias', async () => {
    await primeForm(['claude-haiku-4-5']);

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payloads = createdModelPayloads(fetchStub);
    // A shared alias would make the models indistinguishable to the resolver.
    expect(payloads[0].meta_data.gateway.model_alias).to.equal(
      'anthropic/claude-sonnet-4-5'
    );
    expect(payloads[1].meta_data.gateway.model_alias).to.equal(
      'anthropic/claude-haiku-4-5'
    );
  });

  it('offers a free API alias for a model already routed through a subscription', async () => {
    const base = 'anthropic/claude-sonnet-4-5';
    element.takenGatewayAliases = new Set([base, `${base}-api`]);
    await primeForm([]);
    const input = element.shadowRoot!.querySelector<HTMLInputElement>(
      '[data-field="model_alias"]'
    )!;
    expect(input.value).to.equal(`${base}-api-2`);
    await element['_handleFormSubmit'](new Event('submit'));
    const [payload] = createdModelPayloads(fetchStub);
    expect(payload.model_identifier).to.equal('claude-sonnet-4-5');
    expect(payload.meta_data.gateway.model_alias).to.equal(input.value);
  });

  it('uses the edited alias for the primary route only', async () => {
    await primeForm(['claude-haiku-4-5']);
    const input = element.shadowRoot!.querySelector<HTMLInputElement>(
      '[data-field="model_alias"]'
    )!;
    input.value = '  anthropic/team-api  ';
    input.dispatchEvent(new CustomEvent('sl-input'));
    await element['_handleFormSubmit'](new Event('submit'));
    const [primary, extra] = createdModelPayloads(fetchStub);
    expect(primary.meta_data.gateway.model_alias).to.equal(
      'anthropic/team-api'
    );
    expect(primary.model_identifier).to.equal('claude-sonnet-4-5');
    expect(extra.meta_data.gateway.model_alias).to.equal(
      'anthropic/claude-haiku-4-5'
    );
  });

  it('never offers the primary model as an extra', async () => {
    await primeForm([]);

    expect((element as any)._additionalModelChoices).to.deep.equal([
      'claude-haiku-4-5',
    ]);
  });

  it('drops the newly chosen primary from an existing extras selection', async () => {
    await primeForm(['claude-haiku-4-5']);

    (element as any)._handleModelNameChange({
      target: { value: 'claude-haiku-4-5' },
    });

    expect((element as any)._additionalModelIds).to.deep.equal([]);
  });

  it('reports partial success when an extra model fails to create', async () => {
    await primeForm(['claude-haiku-4-5']);
    fetchStub.callsFake(async (url: any, init: any) => {
      const target = String(url);
      if (target.includes('/api/v1/ai-models') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        if (body.model_identifier === 'claude-haiku-4-5') {
          return new Response(JSON.stringify({ detail: 'nope' }), {
            status: 400,
          });
        }
        return new Response(
          JSON.stringify({
            id: 'id-primary',
            ...body,
            credentials_secret_id: SECRET_ID,
          }),
          { status: 201 }
        );
      }
      return new Response(JSON.stringify([]));
    });

    await (element as any)._handleFormSubmit(new Event('submit'));

    // The primary succeeded, so this must not read as a total failure.
    expect((element as any)._formError).to.contain('claude-haiku-4-5');
    expect((element as any)._formError).to.contain('claude-sonnet-4-5');
  });
});

/**
 * Issue #171 (empty model list for OpenRouter) and the key-in-URL leak found
 * alongside it. The picker sends the endpoint so openai-compatible providers
 * can be listed at all, and the key must never reach the query string.
 */
describe('AddAIModelModal model discovery', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const discoveryCalls = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('available-models'));

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify([
            'deepseek/deepseek-v4-flash-0731',
            'openrouter/auto-beta',
          ])
        );
      }
      return new Response(JSON.stringify([]));
    });
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('lists OpenRouter models for an openai-compatible endpoint', async () => {
    (element as any)._currentModel = {
      provider_name: 'openai-compatible',
      api_endpoint: 'https://openrouter.ai/api/v1',
      api_key: 'sk-or-v1-secret-value',
    };

    await (element as any)._fetchModelsForCurrentProvider();

    expect((element as any)._modelSuggestions).to.deep.equal([
      'deepseek/deepseek-v4-flash-0731',
      'openrouter/auto-beta',
    ]);
    expect((element as any)._modelsFetchError).to.equal(null);

    const [url, init] = discoveryCalls()[0].args;
    const body = JSON.parse(String(init.body));
    expect(init.method).to.equal('POST');
    expect(body.api_endpoint).to.equal('https://openrouter.ai/api/v1');
    expect(body.api_key).to.equal('sk-or-v1-secret-value');
    // The leak that put live keys in access logs.
    expect(String(url)).to.not.contain('api_key');
    expect(String(url)).to.not.contain('sk-or-v1-secret-value');
  });

  it('asks for an endpoint before fetching openai-compatible models', async () => {
    (element as any)._currentModel = {
      provider_name: 'openai-compatible',
      api_key: 'sk-or-v1-secret-value',
    };

    await (element as any)._fetchModelsForCurrentProvider();

    expect((element as any)._modelsFetchError).to.contain('API endpoint');
    expect(discoveryCalls()).to.have.lengthOf(0);
  });

  it('still fetches catalog providers without an endpoint', async () => {
    (element as any)._currentModel = {
      provider_name: 'anthropic',
      api_key: 'sk-ant-secret',
    };

    await (element as any)._fetchModelsForCurrentProvider();

    expect(discoveryCalls()).to.have.lengthOf(1);
    expect(String(discoveryCalls()[0].args[0])).to.not.contain('sk-ant-secret');
  });

  it('edit refresh sends the stored model id, not an empty api_key', async () => {
    const model = {
      id: 'b3af897d-3841-4d2a-8097-1e63d8367bc1',
      name: 'Z.ai GLM',
      provider_name: 'zai',
      model_identifier: 'glm-5.3',
      model_kind: 'llm',
      has_api_key: true,
    };
    const el: AddAIModelModal = await fixture(
      html`<add-ai-model-modal
        .model=${model as any}
        ?open=${true}
      ></add-ai-model-modal>`
    );
    await el.updateComplete;

    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: ['glm-5.3', 'glm-5.3-flash'],
            source: 'live',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });

    await (el as any)._fetchModelsForCurrentProvider();

    const [, init] = fetchStub
      .getCalls()
      .filter((call) =>
        String(call.args[0]).includes('available-models')
      )[0].args;
    const body = JSON.parse(String(init.body));
    expect(body.ai_model_id).to.equal(model.id);
    expect(body.api_key).to.be.undefined;
    expect((el as any)._modelSuggestions).to.deep.equal([
      'glm-5.3',
      'glm-5.3-flash',
    ]);
  });
});

/**
 * OpenRouter as a first-class provider. The backend has supported it since
 * #176; the picker just never offered it, so users had to know to pick
 * "OpenAI-compatible" and type the base URL by hand.
 */
describe('AddAIModelModal OpenRouter provider', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const discoveryCalls = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('available-models'));

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify(['openrouter/auto-beta', 'z-ai/glm-4.6'])
        );
      }
      return new Response(JSON.stringify([]));
    });
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('offers OpenRouter as an LLM provider', () => {
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.contain('openrouter');
  });

  it('does not offer OpenRouter for stt or tts', async () => {
    (element as any)._currentModel = { model_kind: 'stt' };
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.not.contain('openrouter');
  });

  it('prefills the OpenRouter base URL when the provider is chosen', async () => {
    await (element as any)._handleProviderChange({
      target: { value: 'openrouter' },
    } as unknown as Event);

    expect((element as any)._currentModel.api_endpoint).to.equal(
      'https://openrouter.ai/api/v1'
    );
  });

  it('fetches models without the user typing an endpoint', async () => {
    await (element as any)._handleProviderChange({
      target: { value: 'openrouter' },
    } as unknown as Event);
    (element as any)._currentModel.api_key = 'sk-or-v1-secret-value';

    await (element as any)._fetchModelsForCurrentProvider();

    expect((element as any)._modelsFetchError).to.equal(null);
    expect((element as any)._modelSuggestions).to.deep.equal([
      'openrouter/auto-beta',
      'z-ai/glm-4.6',
    ]);
    // The provider travels in the URL, the endpoint in the body.
    expect(String(discoveryCalls()[0].args[0])).to.contain(
      '/providers/openrouter/available-models'
    );
    const body = JSON.parse(String(discoveryCalls()[0].args[1].body));
    expect(body.api_endpoint).to.equal('https://openrouter.ai/api/v1');
  });

  it('falls back to the default endpoint if the field was cleared', async () => {
    (element as any)._currentModel = {
      provider_name: 'openrouter',
      api_endpoint: '   ',
      api_key: 'sk-or-v1-secret-value',
    };

    await (element as any)._fetchModelsForCurrentProvider();

    expect((element as any)._modelsFetchError).to.equal(null);
    const body = JSON.parse(String(discoveryCalls()[0].args[1].body));
    expect(body.api_endpoint).to.equal('https://openrouter.ai/api/v1');
  });

  it('keeps the Other... escape hatch for Auto Router ids', async () => {
    (element as any)._modelSuggestions = ['z-ai/glm-4.6'];
    (element as any)._handleModelNameChange({
      target: { value: 'other' },
    } as unknown as Event);
    expect((element as any)._isOtherModel).to.be.true;

    (element as any)._handleCustomModelInput({
      target: { value: 'openrouter/auto-beta' },
    } as unknown as Event);

    expect((element as any)._currentModel.model_identifier).to.equal(
      'openrouter/auto-beta'
    );
  });

  it('renders an existing openrouter model in edit mode', async () => {
    const model = {
      id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
      name: 'OpenRouter Auto',
      provider_name: 'openrouter',
      model_identifier: 'openrouter/auto-beta',
      api_endpoint: 'https://openrouter.ai/api/v1',
      model_kind: 'llm',
      has_api_key: true,
    };
    const el: AddAIModelModal = await fixture(
      html`<add-ai-model-modal
        .model=${model as any}
        ?open=${true}
      ></add-ai-model-modal>`
    );
    await el.updateComplete;

    const providerSelect = el.shadowRoot?.querySelector(
      'sl-select[label="Provider"]'
    ) as any;
    expect(providerSelect?.value).to.equal('openrouter');
    const urlInput = el.shadowRoot?.querySelector(
      'sl-input[data-field="api_endpoint"]'
    ) as any;
    expect(urlInput?.value).to.equal('https://openrouter.ai/api/v1');
    // Editing must not wipe the stored id just because it is not in the
    // (unfetched) suggestion list.
    expect((el as any)._currentModel.model_identifier).to.equal(
      'openrouter/auto-beta'
    );
  });

  it('renders a full OpenRouter-sized catalog without dropping entries', async () => {
    const many = Array.from({ length: 338 }, (_, i) => `vendor/model-${i}`);
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(JSON.stringify(many));
      }
      return new Response(JSON.stringify([]));
    });
    // Open first: opening repopulates the form and would clear these fields.
    element.open = true;
    await element.updateComplete;
    (element as any)._currentModel = {
      provider_name: 'openrouter',
      api_endpoint: 'https://openrouter.ai/api/v1',
      api_key: 'sk-or-v1-secret-value',
    };

    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;

    expect((element as any)._modelSuggestions).to.have.lengthOf(338);
    const modelSelect = element.shadowRoot?.querySelector(
      'sl-select[label="Model Name / ID"]'
    );
    const options = modelSelect?.querySelectorAll('sl-option') ?? [];
    // Every model plus the "Other..." entry.
    expect(options.length).to.equal(339);
  });
});

/**
 * Provenance of the model list. The server now says whether the list came
 * from the provider's live catalog or from a static fallback, with a short
 * safe reason code. The picker must tell the user when the list may be
 * incomplete, and must never render raw upstream text.
 */
describe('AddAIModelModal model list provenance', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const noticeText = () => {
    const notice = element.shadowRoot?.querySelector(
      '.models-provenance-notice'
    );
    return notice?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  };

  const fetchAsProvider = async (provider: string) => {
    element.open = true;
    await element.updateComplete;
    (element as any)._currentModel = {
      provider_name: provider,
      api_key: 'sk-secret-key-material',
    };
    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;
  };

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('shows a non-blocking notice when the list is a fallback', async () => {
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: ['kimi-k3', 'kimi-k2'],
            source: 'fallback',
            error: 'timeout',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });

    await fetchAsProvider('moonshot');

    // Non-blocking: the suggestions are still usable.
    expect((element as any)._modelSuggestions).to.deep.equal([
      'kimi-k3',
      'kimi-k2',
    ]);
    const text = noticeText();
    expect(text).to.contain('Could not fetch the live model list');
    expect(text).to.contain('timed out');
    expect(text).to.contain('Other...');
    // No endpoint URLs or key material may appear in the notice.
    expect(text).to.not.contain('http://');
    expect(text).to.not.contain('https://');
    expect(text).to.not.contain('sk-secret-key-material');
  });

  /**
   * A keyless fetch is a clean fallback, not a failure: the server sends
   * source=fallback with error=null because no live attempt was possible.
   * Blaming the provider ("could not fetch") for a key the user has not typed
   * yet is a false accusation, and it trains people to ignore the notice.
   */
  it('does not blame the provider when no key was supplied', async () => {
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: [],
            source: 'fallback',
            error: 'missing_key',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });

    await fetchAsProvider('moonshot');

    const text = noticeText();
    expect(text).to.not.contain('Could not fetch');
    expect(text).to.not.contain('provider unavailable');
    expect(text).to.contain('API key');
    expect(text).to.contain('stored key');
    expect((element as any)._modelSuggestions).to.deep.equal([]);
  });

  it('does not treat subscription OAuth as a fetch failure', async () => {
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: ['vendor-opus-4', 'vendor-sonnet-4'],
            source: 'fallback',
            error: 'subscription_oauth',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });

    await fetchAsProvider('anthropic');

    expect((element as any)._modelsFetchError).to.equal(null);
    expect((element as any)._modelsFallbackReason).to.equal(
      'subscription_oauth'
    );
    const text = noticeText();
    expect(text).to.not.contain('Could not fetch');
    expect(text).to.not.contain('No LLM models available');
    expect(text).to.contain('subscription-billed');
    expect(text).to.contain("account's catalog");
    expect((element as any)._modelSuggestions).to.deep.equal([
      'vendor-opus-4',
      'vendor-sonnet-4',
    ]);
  });

  it('shows no fallback notice for a live listing', async () => {
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: ['kimi-k3', 'kimi-k2', 'kimi-k1.5'],
            source: 'live',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });

    await fetchAsProvider('moonshot');

    const text = noticeText();
    expect(text).to.not.contain('Could not fetch');
    // A subtle count is allowed for live listings.
    expect(text).to.contain('Fetched 3 models');
    expect(text).to.not.contain('https://');
    expect(text).to.not.contain('sk-secret-key-material');
  });

  it('tolerates a bare string[] response from an old server', async () => {
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(JSON.stringify(['kimi-k3']));
      }
      return new Response(JSON.stringify([]));
    });

    await fetchAsProvider('moonshot');

    expect((element as any)._modelSuggestions).to.deep.equal(['kimi-k3']);
    expect(noticeText()).to.not.contain('Could not fetch');
  });

  /**
   * Contract guard. The server emits a fixed reason vocabulary defined in
   * preloop/services/ai_model_provider.py; every code must have human wording
   * here. This test caught a real drift: the picker had a label for "auth",
   * which the server never sends (bad keys raise a 400 instead of returning a
   * fallback list), and had NO label for missing_endpoint / sdk_missing /
   * unknown, which it does send.
   */
  it('renders human wording for every server fallback reason', async () => {
    const serverReasons = [
      'timeout',
      'network',
      'empty_response',
      'unsupported',
      'missing_endpoint',
      'sdk_missing',
      'unknown',
    ];

    for (const reason of serverReasons) {
      fetchStub.callsFake(async (url: any) => {
        if (String(url).includes('available-models')) {
          return new Response(
            JSON.stringify({
              models: ['kimi-k3'],
              source: 'fallback',
              error: reason,
            })
          );
        }
        return new Response(JSON.stringify([]));
      });

      await fetchAsProvider('moonshot');

      const text = noticeText();
      expect(text, `reason ${reason}`).to.contain(
        'Could not fetch the live model list'
      );
      // The machine code must be translated, never echoed. Checking for the
      // snake_case form catches the "no label, render the code" failure mode
      // without false-positives on words that legitimately appear in prose
      // (the label for "network" is "network error").
      if (reason.includes('_')) {
        expect(text, `reason ${reason} leaked its raw code`).to.not.contain(
          reason
        );
      }
      expect(text, `reason ${reason} produced empty wording`).to.match(
        /list \([A-Za-z][A-Za-z ]+\)\./
      );
      // Every code the server can send must have its OWN wording. Landing on
      // the generic catch-all means a label is missing, which is the silent
      // half of the drift this test exists to prevent. Only "unknown" is
      // allowed to be generic, because that is what it means.
      if (reason !== 'unknown') {
        expect(
          text,
          `reason ${reason} has no label and fell through to the generic phrase`
        ).to.not.contain('provider unavailable');
      }
    }
  });
});

/**
 * Three new first-class BYOK providers: Moonshot (Kimi), Z.ai (GLM), Mistral.
 * Fixed catalogs and known base URLs, so fetching works with just a key.
 */
describe('AddAIModelModal new BYOK providers', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').resolves(new Response(JSON.stringify([])));
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('offers moonshot, zai, and mistral as LLM providers', () => {
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.contain('moonshot');
    expect(values).to.contain('zai');
    expect(values).to.contain('mistral');
  });

  it('does not offer them for stt or tts', () => {
    (element as any)._currentModel = { model_kind: 'stt' };
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.not.contain('moonshot');
    expect(values).to.not.contain('zai');
    expect(values).to.not.contain('mistral');
  });

  it('prefills the default base URL for each new provider', async () => {
    const expected: Record<string, string> = {
      moonshot: 'https://api.moonshot.ai/v1',
      zai: 'https://api.z.ai/api/paas/v4',
      mistral: 'https://api.mistral.ai/v1',
    };
    for (const [provider, endpoint] of Object.entries(expected)) {
      await (element as any)._handleProviderChange({
        target: { value: provider },
      } as unknown as Event);
      expect((element as any)._currentModel.api_endpoint).to.equal(endpoint);
    }
  });

  it('links to each provider key console', () => {
    expect((element as any)._getProviderKeyUrl('moonshot')).to.equal(
      'https://platform.moonshot.ai/console/api-keys'
    );
    expect((element as any)._getProviderKeyUrl('zai')).to.equal(
      'https://z.ai/manage-apikey/apikey-list'
    );
    expect((element as any)._getProviderKeyUrl('mistral')).to.equal(
      'https://console.mistral.ai/api-keys'
    );
  });
});

describe('AddAIModelModal Qwen regional endpoints', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').resolves(new Response(JSON.stringify([])));
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('prefills the China DashScope URL and does not rename it', async () => {
    await (element as any)._handleProviderChange({
      target: { value: 'qwen' },
    } as unknown as Event);
    expect((element as any)._currentModel.api_endpoint).to.equal(
      'https://dashscope.aliyuncs.com/compatible-mode/v1'
    );
  });

  it('mentions the international and US hosts in the API URL help', async () => {
    element.open = true;
    await element.updateComplete;
    await (element as any)._handleProviderChange({
      target: { value: 'qwen' },
    } as unknown as Event);
    await element.updateComplete;
    const help =
      element.shadowRoot?.querySelector(
        'sl-input[data-field="api_endpoint"] [slot="help-text"]'
      )?.textContent || '';
    expect(help).to.contain('dashscope.aliyuncs.com');
    expect(help).to.contain('dashscope-intl.aliyuncs.com');
    expect(help).to.contain('dashscope-us.aliyuncs.com');
    expect(help).to.contain('.maas.aliyuncs.com/compatible-mode/v1');
  });

  it('labels Model Studio while preserving the saved qwen provider value', async () => {
    element.open = true;
    await element.updateComplete;
    const option = element.shadowRoot?.querySelector('sl-option[value="qwen"]');
    expect(option?.textContent).to.contain('Alibaba Cloud Model Studio (Qwen)');
  });

  it('links Singapore workspace keys to the international console', () => {
    (element as any)._currentModel.api_endpoint =
      'https://example.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=globalset#/efm/api_key'
    );
  });

  it('links the Singapore International host to the international console', () => {
    (element as any)._currentModel.api_endpoint =
      'https://dashscope-intl.aliyuncs.com/compatible-mode/v1';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=globalset#/efm/api_key'
    );
  });

  it('links Beijing and omitted endpoints to the China DashScope console', () => {
    (element as any)._currentModel.api_endpoint =
      'https://dashscope.aliyuncs.com/compatible-mode/v1';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://dashscope.console.aliyun.com/apiKey'
    );
    (element as any)._currentModel.api_endpoint = '';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://dashscope.console.aliyun.com/apiKey'
    );
  });

  it('links the US host to the help page, which has no dedicated console', () => {
    (element as any)._currentModel.api_endpoint =
      'https://dashscope-us.aliyuncs.com/compatible-mode/v1';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://www.alibabacloud.com/help/en/model-studio/get-api-key'
    );
  });

  it('does not treat a substring in the path or a lookalike host as Singapore', () => {
    (element as any)._currentModel.api_endpoint =
      'https://evil.example/dashscope-intl.aliyuncs.com';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://dashscope.console.aliyun.com/apiKey'
    );
    (element as any)._currentModel.api_endpoint =
      'https://dashscope-intl.aliyuncs.com.evil.test/v1';
    expect((element as any)._getProviderKeyUrl('qwen')).to.equal(
      'https://dashscope.console.aliyun.com/apiKey'
    );
  });
});

/**
 * Editing a model must never echo stored credential bookkeeping back to the
 * server. The API returns credential_type / credentials_* fields on reads;
 * putting them into AIModelUpdate trips its inline-vs-external validator and
 * makes every edit fail even when the user changed nothing about credentials.
 */
describe('AddAIModelModal edit payload', () => {
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const storedModel = {
    id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
    name: 'Kimi K3',
    provider_name: 'moonshot',
    model_identifier: 'kimi-k3',
    model_kind: 'llm',
    api_endpoint: 'https://api.moonshot.ai/v1',
    has_api_key: true,
    credential_type: 'api_key',
    credentials_secret_id: SECRET_ID,
    credentials_backend_type: 'kubernetes',
    credentials_external_ref: 'secret/ai-model-key',
    credentials_meta_data: { namespace: 'preloop' },
    is_default: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-02T00:00:00Z',
  };

  const updatePayloads = () =>
    fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes('/api/v1/ai-models/') &&
          call.args[1]?.method === 'PUT'
      )
      .map((call) => JSON.parse(String(call.args[1].body)));

  const editFixture = async (): Promise<AddAIModelModal> => {
    const el: AddAIModelModal = await fixture(
      html`<add-ai-model-modal
        .model=${storedModel as any}
        ?open=${true}
      ></add-ai-model-modal>`
    );
    await el.updateComplete;
    (el as any)._syncFormFromDom = () => {};
    return el;
  };

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any, init: any) => {
      if (
        String(url).includes('/api/v1/ai-models/') &&
        init?.method === 'PUT'
      ) {
        const body = JSON.parse(String(init.body));
        return new Response(JSON.stringify({ ...storedModel, ...body }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify([]));
    });
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('sends no credential fields when the key is left blank', async () => {
    const el = await editFixture();
    (el as any)._currentModel.name = 'Kimi K3 renamed';

    await (el as any)._handleFormSubmit(new Event('submit'));

    const payloads = updatePayloads();
    expect(payloads).to.have.lengthOf(1);
    const payload = payloads[0];
    expect(payload.name).to.equal('Kimi K3 renamed');
    expect(payload).to.not.have.property('api_key');
    expect(payload).to.not.have.property('credential_type');
    expect(payload).to.not.have.property('credentials_secret_id');
    expect(payload).to.not.have.property('credentials_backend_type');
    expect(payload).to.not.have.property('credentials_external_ref');
    expect(payload).to.not.have.property('credentials_meta_data');
    // The edit succeeded: no form error left behind.
    expect((el as any)._formError).to.equal(null);
  });

  it('keeps a custom gateway alias and URL when the edit is saved', async () => {
    // `preloop agents onboard` stamps the URL the runtime can reach. Saving
    // an unrelated edit in the console used to rebuild meta_data.gateway from
    // three fields and drop the URL with it, silently re-routing the model.
    const el: AddAIModelModal = await fixture(
      html`<add-ai-model-modal
        .model=${
          {
            ...storedModel,
            meta_data: {
              gateway: {
                enabled: true,
                url: 'https://gateway.example/openai/v1',
                model_alias: 'moonshot/kimi-k3-api',
              },
            },
          } as any
        }
        ?open=${true}
      ></add-ai-model-modal>`
    );
    await el.updateComplete;
    (el as any)._syncFormFromDom = () => {};
    (el as any)._currentModel.name = 'Kimi K3 renamed';

    await (el as any)._handleFormSubmit(new Event('submit'));

    const payload = updatePayloads()[0];
    expect(payload.meta_data.gateway.url).to.equal(
      'https://gateway.example/openai/v1'
    );
    expect(payload.meta_data.gateway.provider_adapter).to.equal('preloop');
    expect(payload.meta_data.gateway.model_alias).to.equal(
      'moonshot/kimi-k3-api'
    );
  });

  it('invents no gateway URL for a model that has none', async () => {
    const el = await editFixture();
    (el as any)._currentModel.name = 'Kimi K3 renamed';

    await (el as any)._handleFormSubmit(new Event('submit'));

    // Absent means "let the server resolve the right gateway for this
    // deployment", which is not the same as a guessed host.
    expect(updatePayloads()[0].meta_data.gateway).to.not.have.property('url');
  });

  it('sends only api_key when the user typed a new key', async () => {
    const el = await editFixture();
    (el as any)._currentModel.api_key = 'sk-new-moonshot-key';

    await (el as any)._handleFormSubmit(new Event('submit'));

    const payload = updatePayloads()[0];
    expect(payload.api_key).to.equal('sk-new-moonshot-key');
    expect(payload).to.not.have.property('credential_type');
    expect(payload).to.not.have.property('credentials_secret_id');
    expect(payload).to.not.have.property('credentials_backend_type');
    expect(payload).to.not.have.property('credentials_external_ref');
    expect(payload).to.not.have.property('credentials_meta_data');
  });
});

/**

/**
 * AWS Bedrock as a first-class provider: IAM credentials instead of an API
 * key/endpoint pair, live model listing through the Bedrock control plane,
 * and a stored credential JSON blob the gateway already understands.
 */
describe('AddAIModelModal Bedrock provider', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const discoveryCalls = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('available-models'));

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any) => {
      if (String(url).includes('available-models')) {
        return new Response(
          JSON.stringify({
            models: ['anthropic.claude-sonnet-4-5', 'amazon.nova-lite-v1:0'],
            source: 'live',
          })
        );
      }
      return new Response(JSON.stringify([]));
    });
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('offers Bedrock as an LLM provider', () => {
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.contain('bedrock');
  });

  it('does not offer Bedrock for stt or tts', async () => {
    (element as any)._currentModel = { model_kind: 'stt' };
    const values = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(values).to.not.contain('bedrock');
  });

  it('resets AWS fields and clears endpoint/key when Bedrock is chosen', async () => {
    await (element as any)._handleProviderChange({
      target: { value: 'bedrock' },
    } as unknown as Event);

    expect((element as any)._bedrockRegion).to.equal('us-east-1');
    expect((element as any)._currentModel.api_endpoint).to.equal('');
    expect((element as any)._currentModel.api_key).to.be.undefined;
  });

  it('refuses to fetch before the AWS credentials are complete', async () => {
    (element as any)._currentModel = { provider_name: 'bedrock' };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    // Secret key and region still missing.

    await (element as any)._fetchModelsForCurrentProvider();

    expect(discoveryCalls()).to.have.lengthOf(0);
    expect((element as any)._modelsFetchError).to.contain('AWS');
  });

  it('sends AWS credential fields in the discovery POST body', async () => {
    (element as any)._currentModel = { provider_name: 'bedrock' };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    (element as any)._bedrockSecretAccessKey = 'shhh';
    (element as any)._bedrockSessionToken = 'tok';
    (element as any)._bedrockRegion = 'eu-west-1';

    await (element as any)._fetchModelsForCurrentProvider();

    expect((element as any)._modelSuggestions).to.deep.equal([
      'anthropic.claude-sonnet-4-5',
      'amazon.nova-lite-v1:0',
    ]);
    const [, init] = discoveryCalls()[0].args;
    const body = JSON.parse(String(init.body));
    expect(body.aws_access_key_id).to.equal('AKIAIOSFODNN7EXAMPLE');
    expect(body.aws_secret_access_key).to.equal('shhh');
    expect(body.aws_session_token).to.equal('tok');
    expect(body.aws_region_name).to.equal('eu-west-1');
    expect(body.model_kind).to.equal('llm');
  });

  it('submits the gateway credential blob and routing region', async () => {
    (element as any)._currentModel = {
      name: 'Claude on Bedrock',
      provider_name: 'bedrock',
      model_identifier: 'anthropic.claude-sonnet-4-5',
      model_kind: 'llm',
    };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    (element as any)._bedrockSecretAccessKey = 'shhh';
    (element as any)._bedrockSessionToken = 'tok';
    (element as any)._bedrockRegion = 'eu-west-1';
    (element as any)._syncBedrockApiKey();
    (element as any)._modelSuggestions = ['anthropic.claude-sonnet-4-5'];
    (element as any)._syncFormFromDom = () => {};
    await element.updateComplete;

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payloads = createdModelPayloads(fetchStub);
    expect(payloads).to.have.lengthOf(1);
    const payload = payloads[0];

    // The stored secret IS this JSON blob; the gateway parses it back into
    // litellm's aws_* kwargs.
    const blob = JSON.parse(payload.api_key);
    expect(blob).to.deep.equal({
      aws_access_key_id: 'AKIAIOSFODNN7EXAMPLE',
      aws_secret_access_key: 'shhh',
      aws_session_token: 'tok',
    });
    // No HTTP endpoint exists for Bedrock; region travels in metadata.
    expect(payload.api_endpoint).to.be.null;
    expect(payload.meta_data.provider_runtime.region).to.equal('eu-west-1');
    expect(payload.meta_data.gateway.model_alias).to.equal(
      'bedrock/anthropic.claude-sonnet-4-5'
    );
  });

  it('blocks submit until the AWS credentials are complete', async () => {
    (element as any)._currentModel = {
      name: 'Claude on Bedrock',
      provider_name: 'bedrock',
      model_identifier: 'anthropic.claude-sonnet-4-5',
      model_kind: 'llm',
    };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    // Secret key missing.
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.contain('AWS');
    expect(createdModelPayloads(fetchStub)).to.have.lengthOf(0);
  });

  it('keeps the existing key when editing without retyping credentials', async () => {
    element.model = {
      id: 'existing-id',
      name: 'Claude on Bedrock',
      provider_name: 'bedrock',
      model_identifier: 'anthropic.claude-sonnet-4-5',
      model_kind: 'llm',
      has_api_key: true,
      meta_data: {},
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.equal(null);
    const putCalls = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes('/api/v1/ai-models/existing-id') &&
          call.args[1]?.method === 'PUT'
      );
    expect(putCalls).to.have.lengthOf(1);
    const body = JSON.parse(String(putCalls[0].args[1].body));
    expect(body.api_key).to.be.undefined;
  });

  it('preserves a stored non-default region when editing', async () => {
    element.model = {
      id: 'existing-id',
      name: 'Claude on Bedrock',
      provider_name: 'bedrock',
      model_identifier: 'anthropic.claude-sonnet-4-5',
      model_kind: 'llm',
      has_api_key: true,
      meta_data: {
        provider_runtime: { region: 'eu-west-1' },
      },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;

    // The form must show the persisted region, not the default.
    expect((element as any)._bedrockRegion).to.equal('eu-west-1');

    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));

    const putCalls = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('existing-id'));
    const body = JSON.parse(String(putCalls[0].args[1].body));
    // Saving the edit must not silently re-route to us-east-1.
    expect(body.meta_data.provider_runtime.region).to.equal('eu-west-1');
  });

  it('requires name and model id before submitting a Bedrock model', async () => {
    (element as any)._currentModel = { provider_name: 'bedrock' };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    (element as any)._bedrockSecretAccessKey = 'shhh';
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    // Credentials alone are not enough: missing name/model id must produce
    // the friendly required-fields error, not a raw backend 422.
    expect((element as any)._formError).to.contain('required fields');
    expect(createdModelPayloads(fetchStub)).to.have.lengthOf(0);
  });

  it('does not duplicate credentials as api_key in discovery requests', async () => {
    (element as any)._currentModel = { provider_name: 'bedrock' };
    (element as any)._bedrockAccessKeyId = 'AKIAIOSFODNN7EXAMPLE';
    (element as any)._bedrockSecretAccessKey = 'shhh';
    (element as any)._bedrockSessionToken = 'tok';
    (element as any)._bedrockRegion = 'us-east-1';
    // The blob mirrors the inputs into api_key for submit/gateway gating.
    (element as any)._syncBedrockApiKey();
    expect((element as any)._currentModel.api_key).to.be.a('string');

    await (element as any)._fetchModelsForCurrentProvider();

    const [, init] = discoveryCalls()[0].args;
    const body = JSON.parse(String(init.body));
    // Credential material travels once, via the dedicated aws_* fields only.
    expect(body.api_key).to.be.undefined;
    expect(body.aws_secret_access_key).to.equal('shhh');
  });
});

/**
 * Issue #186: form state was synced from the shadow DOM by matching the
 * human-readable `label` attribute against hardcoded strings. Renaming or
 * translating a label silently stopped that field from syncing, and typed
 * values were dropped on submit. Fields are now bound by a stable
 * `data-field` attribute instead.
 */
describe('AddAIModelModal stable field bindings (#186)', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  const field = (name: string): any =>
    element.shadowRoot?.querySelector(`[data-field="${name}"]`);

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any, init: any) => {
      if (
        String(url).includes('/api/v1/ai-models') &&
        init?.method === 'POST'
      ) {
        const body = JSON.parse(String(init.body));
        return new Response(JSON.stringify({ id: 'id-1', ...body }), {
          status: 201,
        });
      }
      return new Response(JSON.stringify([]));
    });

    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
    element.open = true;
    await element.updateComplete;
    // A fully valid base model so submit passes validation; the tests then
    // change individual fields through their DOM elements only.
    (element as any)._currentModel = {
      name: 'Base Model',
      provider_name: 'openai',
      model_identifier: 'gpt-base',
      model_kind: 'llm',
      api_endpoint: 'https://api.example.com/v1',
      api_key: '',
    };
    (element as any)._modelSuggestions = ['gpt-base', 'gpt-other'];
    // Render the custom model id input for every test in this block.
    (element as any)._isOtherModel = true;
    await element.updateComplete;
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  const createPayloads = (): any[] =>
    fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes('/api/v1/ai-models') &&
          call.args[1]?.method === 'POST'
      )
      .map((call) => JSON.parse(String(call.args[1].body)));

  // Set a value on the element without firing events: only the submit-time
  // DOM sync may pick it up, mirroring a mutation the handlers missed.
  const typeInto = async (el: any, value: string) => {
    el.value = value;
    await element.updateComplete;
  };

  it('binds every editable field with a data-field attribute', async () => {
    for (const name of [
      'name',
      'api_endpoint',
      'api_key',
      'model_identifier',
      'model_kind',
    ]) {
      expect(field(name), `missing data-field="${name}"`).to.exist;
    }
  });

  it('syncs values typed into each bound field into the submitted model', async () => {
    await typeInto(field('name'), 'Renamed From Dom');
    await typeInto(field('api_endpoint'), 'https://dom.example.com/v1');
    await typeInto(field('api_key'), 'sk-dom-typed-key');
    await typeInto(field('model_identifier'), 'custom-id-from-dom');

    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.equal(null);
    const payload = createPayloads()[0];
    expect(payload.name).to.equal('Renamed From Dom');
    expect(payload.api_endpoint).to.equal('https://dom.example.com/v1');
    expect(payload.api_key).to.equal('sk-dom-typed-key');
    expect(payload.model_identifier).to.equal('custom-id-from-dom');
  });

  it('syncs the service kind select by data-field', async () => {
    const select = field('model_kind');
    select.value = 'tts';
    await element.updateComplete;

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payload = createPayloads()[0];
    expect(payload.model_kind).to.equal('tts');
  });

  it('still syncs every field after its label text is changed', async () => {
    // Simulate renaming/translating the UI: labels no longer match the
    // English strings the old code matched on.
    field('name').setAttribute('label', 'Anzeigename');
    field('api_endpoint').setAttribute('label', 'API-URL');
    field('api_key').setAttribute('label', 'Schlüssel');
    field('model_kind').setAttribute('label', 'Diensttyp');

    await element.updateComplete;
    field('model_identifier').setAttribute('label', 'Modell-ID');

    await typeInto(field('name'), 'Translated Sync');
    await typeInto(field('api_endpoint'), 'https://translated.example.com/v1');
    await typeInto(field('api_key'), 'sk-translated-key');

    (element as any)._syncFormFromDom();

    expect((element as any)._currentModel.name).to.equal('Translated Sync');
    expect((element as any)._currentModel.api_endpoint).to.equal(
      'https://translated.example.com/v1'
    );
    expect((element as any)._currentModel.api_key).to.equal(
      'sk-translated-key'
    );

    field('model_kind').value = 'stt';
    (element as any)._syncFormFromDom();
    expect((element as any)._currentModel.model_kind).to.equal('stt');
  });
});

describe('AddAIModelModal dialog copy and state (D7)', () => {
  let sandbox: SinonSandbox;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify([])));
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('shows no API key warning on a freshly opened Add dialog', async () => {
    const element: AddAIModelModal = await fixture(
      html`<add-ai-model-modal ?open=${true}></add-ai-model-modal>`
    );
    await element.updateComplete;

    // The gateway checkbox defaults to on, so the warning used to fire before
    // anything was typed.
    expect((element as any)._preloopGatewayEnabled).to.be.true;
    expect(element.shadowRoot?.querySelector('sl-alert[variant="warning"]')).to
      .not.exist;
    const text = element.shadowRoot?.textContent || '';
    expect(text).to.not.contain('Add an API key');
    expect(text).to.not.contain('Save provider and model id');

    // It appears once the operator has left the API key field empty.
    const apiKeyField = element.shadowRoot?.querySelector(
      '[data-field="api_key"]'
    ) as HTMLElement;
    apiKeyField.dispatchEvent(new CustomEvent('sl-blur', { bubbles: true }));
    await element.updateComplete;
    expect(element.shadowRoot?.querySelector('sl-alert[variant="warning"]')).to
      .exist;
  });

  it('preselects the stored provider when editing an openai-codex model', async () => {
    const codexModel = {
      id: 'cccccccc-cccc-cccc-cccc-cccccccccccc',
      name: 'Codex CLI openai/gpt-5.4',
      provider_name: 'openai-codex',
      model_identifier: 'gpt-5.4',
      model_kind: 'llm',
      api_endpoint: 'https://chatgpt.com/backend-api/codex',
      has_api_key: true,
      is_default: false,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-02T00:00:00Z',
    };

    const element: AddAIModelModal = await fixture(
      html`<add-ai-model-modal
        .model=${codexModel as any}
        ?open=${true}
      ></add-ai-model-modal>`
    );
    await element.updateComplete;

    const providerValues = (element as any)._availableProviders.map(
      (provider: { value: string }) => provider.value
    );
    expect(providerValues).to.include('openai-codex');

    const providerSelect = Array.from(
      element.shadowRoot?.querySelectorAll('sl-select') || []
    ).find((select) => select.getAttribute('label') === 'Provider');
    expect(providerSelect, 'provider select is rendered').to.exist;
    expect((providerSelect as any).value).to.equal('openai-codex');
    const optionValues = Array.from(
      providerSelect?.querySelectorAll('sl-option') || []
    ).map((option) => option.getAttribute('value'));
    expect(optionValues).to.include('openai-codex');
  });

  it('labels the first fields Name and Type and the fetch button by what it does', async () => {
    const element: AddAIModelModal = await fixture(
      html`<add-ai-model-modal ?open=${true}></add-ai-model-modal>`
    );
    await element.updateComplete;

    expect(
      element.shadowRoot
        ?.querySelector('[data-field="name"]')
        ?.getAttribute('label')
    ).to.equal('Name');
    expect(
      element.shadowRoot
        ?.querySelector('[data-field="model_kind"]')
        ?.getAttribute('label')
    ).to.equal('Type');

    const fetchButton = Array.from(
      element.shadowRoot?.querySelectorAll('sl-button') || []
    ).find((button) =>
      button.textContent?.includes('Fetch models from provider')
    );
    expect(fetchButton, 'fetch button is rendered').to.exist;
    expect(fetchButton?.getAttribute('style') || '').to.not.contain('width');
  });
});

describe('AddAIModelModal Azure OpenAI provider', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    fetchStub = sandbox.stub(window, 'fetch');
    fetchStub.callsFake(async (url: any, init: any) => {
      if (String(url).includes('/api/v1/ai-models') && init?.method) {
        const body = init.body ? JSON.parse(String(init.body)) : {};
        return new Response(JSON.stringify({ id: 'azure-id', ...body }), {
          status: 201,
        });
      }
      return new Response(JSON.stringify([]));
    });
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  it('offers Azure OpenAI for LLMs only', async () => {
    const llm = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(llm).to.contain('azure');
    (element as any)._currentModel = { model_kind: 'stt' };
    const stt = (element as any)._availableProviders.map(
      (p: { value: string }) => p.value
    );
    expect(stt).to.not.contain('azure');
  });

  it('asks for the deployment name instead of fetching models', async () => {
    element.open = true;
    await element.updateComplete;
    await (element as any)._handleProviderChange({
      target: { value: 'azure' },
    } as unknown as Event);
    await element.updateComplete;

    const root = element.shadowRoot!;
    const deployment = root.querySelector(
      'sl-input[data-field="model_identifier"]'
    );
    expect(deployment?.getAttribute('label')).to.equal('Deployment name');
    expect(root.querySelector('sl-input[data-field="azure_api_version"]')).to
      .exist;
    expect(root.querySelector('sl-input[data-field="azure_base_model"]')).to
      .exist;
    const fetchButtonWrapper = Array.from(
      root.querySelectorAll('div.full-width')
    ).find((el) => el.querySelector('sl-button'));
    expect(fetchButtonWrapper?.hasAttribute('hidden')).to.equal(true);
  });

  it('submits api-version and base model in provider_runtime', async () => {
    (element as any)._currentModel = {
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'team-chat-prod',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      api_key: 'azure-key',
    };
    (element as any)._azureApiVersion = ' 2024-10-21 ';
    (element as any)._azureBaseModel = 'gpt-4o-mini';
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.equal(null);
    const payload = createdModelPayloads(fetchStub)[0];
    expect(payload.provider_name).to.equal('azure');
    expect(payload.api_key).to.equal('azure-key');
    expect(payload.api_endpoint).to.equal(
      'https://example-resource.openai.azure.com'
    );
    expect(payload.meta_data.provider_runtime).to.deep.equal({
      api_version: '2024-10-21',
      base_model: 'gpt-4o-mini',
    });
    expect(payload.meta_data.gateway.model_alias).to.equal(
      'azure/team-chat-prod'
    );
  });

  it('omits blank Azure fields so the server defaults apply', async () => {
    (element as any)._currentModel = {
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'gpt-4o-mini',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      api_key: 'azure-key',
    };
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    const payload = createdModelPayloads(fetchStub)[0];
    expect(payload.meta_data.provider_runtime).to.deep.equal({});
  });

  it('submits Entra ID auth without a key', async () => {
    (element as any)._currentModel = {
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'team-chat-prod',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      api_key: 'typed-then-switched',
    };
    (element as any)._azureAuth = 'entra';
    (element as any)._azureClientId = ' 00000000-0000-0000-0000-000000000001 ';
    (element as any)._preloopGatewayEnabled = true;
    (element as any)._syncFormFromDom = () => {};

    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.equal(null);
    const payload = createdModelPayloads(fetchStub)[0];
    expect(payload.api_key).to.be.undefined;
    expect(payload.meta_data.provider_runtime).to.deep.equal({
      azure_auth: 'entra',
      ambient_credentials: true,
      azure_client_id: '00000000-0000-0000-0000-000000000001',
    });
    expect(payload.meta_data.gateway.enabled).to.equal(true);
  });

  it('hides the key input and shows the identity field for Entra ID', async () => {
    element.open = true;
    await element.updateComplete;
    await (element as any)._handleProviderChange({
      target: { value: 'azure' },
    } as unknown as Event);
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.querySelector('sl-radio-group[data-testid="azure-auth"]')).to
      .exist;
    const keyInput = () => root.querySelector('sl-input[data-field="api_key"]');
    expect(keyInput()?.hasAttribute('hidden')).to.equal(false);
    expect(root.querySelector('sl-input[data-field="azure_client_id"]')).to.not
      .exist;

    (element as any)._azureAuth = 'entra';
    await element.updateComplete;
    expect(keyInput()?.hasAttribute('hidden')).to.equal(true);
    expect(root.querySelector('sl-input[data-field="azure_client_id"]')).to
      .exist;
  });

  it('loads Entra ID on edit and clears it when switched back to key', async () => {
    element.model = {
      id: 'azure-id',
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'team-chat-prod',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      has_api_key: true,
      meta_data: {
        provider_runtime: {
          api_version: 'v1',
          azure_auth: 'entra',
          ambient_credentials: true,
          azure_client_id: 'client-1',
        },
      },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    expect((element as any)._azureAuth).to.equal('entra');
    expect((element as any)._azureClientId).to.equal('client-1');

    (element as any)._azureAuth = 'key';
    (element as any)._currentModel.api_key = 'azure-key';
    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));

    const putCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          String(call.args[0]).includes('/api/v1/ai-models/azure-id') &&
          call.args[1]?.method === 'PUT'
      );
    const body = JSON.parse(String(putCall!.args[1].body));
    expect(body.meta_data.provider_runtime).to.deep.equal({
      api_version: 'v1',
    });
    expect(body.api_key).to.equal('azure-key');
  });

  it('keeps the stored api-version and base model when editing', async () => {
    element.model = {
      id: 'azure-id',
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'team-chat-prod',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      has_api_key: true,
      meta_data: {
        provider_runtime: { api_version: 'v1', base_model: 'gpt-4o' },
      },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    expect((element as any)._azureApiVersion).to.equal('v1');
    expect((element as any)._azureBaseModel).to.equal('gpt-4o');

    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));

    const putCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          String(call.args[0]).includes('/api/v1/ai-models/azure-id') &&
          call.args[1]?.method === 'PUT'
      );
    const body = JSON.parse(String(putCall!.args[1].body));
    expect(body.meta_data.provider_runtime).to.deep.equal({
      api_version: 'v1',
      base_model: 'gpt-4o',
    });
    expect(body.api_key).to.be.undefined;
  });

  function lastPutBody(): any {
    const putCall = fetchStub
      .getCalls()
      .filter((call) => call.args[1]?.method === 'PUT')
      .pop();
    return JSON.parse(String(putCall!.args[1].body));
  }

  it('drops the Azure fields when an Azure model switches provider', async () => {
    element.model = {
      id: 'azure-id',
      name: 'Chat on Azure',
      provider_name: 'azure',
      model_identifier: 'team-chat-prod',
      model_kind: 'llm',
      api_endpoint: 'https://example-resource.openai.azure.com',
      has_api_key: true,
      meta_data: {
        provider_runtime: {
          api_version: 'v1',
          base_model: 'gpt-4o',
          other: 'kept',
        },
      },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    (element as any)._currentModel = {
      ...(element as any)._currentModel,
      provider_name: 'openai',
      model_identifier: 'gpt-4o-mini',
      api_endpoint: 'https://api.openai.com/v1',
    };
    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));

    expect((element as any)._formError).to.equal(null);
    // A stale base_model would price the OpenAI model at the old rate.
    expect(lastPutBody().meta_data.provider_runtime).to.deep.equal({
      other: 'kept',
    });
  });

  it('keeps an API-set base model on a non-Azure model when editing', async () => {
    element.model = {
      id: 'openai-id',
      name: 'Pinned',
      provider_name: 'openai',
      model_identifier: 'team-alias',
      model_kind: 'llm',
      api_endpoint: 'https://api.openai.com/v1',
      has_api_key: true,
      meta_data: { provider_runtime: { base_model: 'gpt-4o-mini' } },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));

    expect(lastPutBody().meta_data.provider_runtime).to.deep.equal({
      base_model: 'gpt-4o-mini',
    });
  });
});

describe('AddAIModelModal secret fields', () => {
  let sandbox: SinonSandbox;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').resolves(new Response(JSON.stringify([])));
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  const secretInputs = (element: AddAIModelModal) =>
    [
      ...element.shadowRoot!.querySelectorAll('sl-input[type="password"]'),
    ] as HTMLElement[];

  it('lets every secret be revealed to check a pasted value', async () => {
    const element = await fixture<AddAIModelModal>(
      html`<add-ai-model-modal></add-ai-model-modal>`
    );
    element.open = true;
    await element.updateComplete;
    const apiKey = secretInputs(element).find(
      (input) => input.getAttribute('label') === 'API key'
    );
    expect(apiKey, 'API key field').to.exist;
    expect(apiKey!.hasAttribute('password-toggle')).to.equal(true);

    (element as any)._currentModel = {
      ...(element as any)._currentModel,
      provider_name: 'bedrock',
    };
    element.requestUpdate();
    await element.updateComplete;
    const labels = secretInputs(element).map((input) =>
      input.getAttribute('label')
    );
    expect(labels).to.include.members([
      'AWS Secret Access Key',
      'AWS Session Token',
    ]);
    for (const input of secretInputs(element)) {
      expect(
        input.hasAttribute('password-toggle'),
        `${input.getAttribute('label')} has a show/hide toggle`
      ).to.equal(true);
    }
  });
});

describe('Bedrock API key authentication', () => {
  let element: AddAIModelModal;
  let fetchStub: SinonStub;
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });
  beforeEach(async () => {
    localStorage.setItem('accessToken', 'synthetic-token');
    fetchStub = sinon
      .stub(window, 'fetch')
      .resolves(
        new Response(
          JSON.stringify({ models: ['amazon.nova-pro-v1:0'], source: 'live' })
        )
      );
    element = await fixture(html`<add-ai-model-modal></add-ai-model-modal>`);
    element.open = true;
    await element.updateComplete;
    (element as any)._currentModel = { provider_name: 'bedrock' };
    (element as any)._bedrockAuth = 'api_key';
    element.requestUpdate();
    await element.updateComplete;
  });

  it('shows a manual profile input and explains AWS profiles before listing', async () => {
    const input = element.shadowRoot!.querySelector(
      '[data-field="model_identifier"]'
    );
    expect(input).to.exist;
    expect(input!.getAttribute('label')).to.equal(
      'Model ID or inference profile ID / ARN'
    );
    expect(element.shadowRoot!.textContent).to.contain(
      'Cross-region inference'
    );
    expect(element.shadowRoot!.textContent).to.contain('same region');
  });

  it('renders actionable partial discovery warnings from the API without raw messages', async () => {
    fetchStub.resolves(
      new Response(
        JSON.stringify({
          models: ['amazon.nova-pro-v1:0'],
          source: 'live',
          warnings: [
            'bedrock_inference_profiles_unavailable',
            'bedrock_inference_profile_required',
            'unsafe upstream text',
          ],
        })
      )
    );
    (element as any)._bedrockApiKey = 'synthetic-key';
    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;
    const text = element.shadowRoot!.textContent!;
    expect(text).to.contain('bedrock:ListInferenceProfiles');
    expect(text).to.contain('hidden');
    expect(text).not.to.contain('unsafe upstream text');
    // Shoelace alerts already announce themselves; keep them outside the
    // polite provenance status to avoid duplicate or mixed announcements.
    const status = element.shadowRoot!.querySelector('[role="status"]')!;
    expect(status.textContent).to.contain('Fetched 1 models');
    expect(status.querySelector('sl-alert')).to.equal(null);
    expect(
      element.shadowRoot!.querySelectorAll('sl-alert').length
    ).to.be.greaterThan(0);
  });

  it('clears regional suggestions on region changes and refreshes with the entered region', async () => {
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({ models: ['amazon.nova-pro-v1:0'], source: 'live' })
        )
    );
    (element as any)._bedrockApiKey = 'synthetic-key';
    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;
    const region = element.shadowRoot!.querySelector(
      '[data-field="bedrock_region"]'
    ) as any;
    region.value = 'eu-west-1';
    region.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await element.updateComplete;
    expect((element as any)._modelSuggestions).to.deep.equal([]);
    await (element as any)._fetchModelsForCurrentProvider();
    const body = JSON.parse(fetchStub.lastCall.args[1].body);
    expect(body.aws_region_name).to.equal('eu-west-1');
  });

  it('discards a listing that completes after credentials change', async () => {
    let finish!: (response: Response) => void;
    fetchStub.callsFake(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
    );
    (element as any)._bedrockApiKey = 'synthetic-key';
    const fetching = (element as any)._fetchModelsForCurrentProvider();
    (element as any)._bedrockApiKey = 'replacement-key';
    (element as any)._syncBedrockApiKey();
    finish(
      new Response(JSON.stringify({ models: ['old-profile'], source: 'live' }))
    );
    await fetching;
    expect((element as any)._modelSuggestions).to.deep.equal([]);
  });

  it('offers manual profile entry when no profiles are discovered', async () => {
    fetchStub.resolves(
      new Response(
        JSON.stringify({
          models: [],
          source: 'live',
          warnings: ['bedrock_inference_profile_required'],
        })
      )
    );
    (element as any)._bedrockApiKey = 'synthetic-key';
    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('[data-field="model_identifier"]'))
      .to.exist;
    expect(element.shadowRoot!.textContent).to.contain(
      'no active matching profile'
    );
  });

  it('keeps an existing application profile editable when discovery does not list it', async () => {
    const profile =
      'arn:aws:bedrock:eu-west-1:123456789012:application-inference-profile/example';
    (element as any)._currentModel.model_identifier = profile;
    (element as any)._bedrockApiKey = 'synthetic-key';
    await (element as any)._fetchModelsForCurrentProvider();
    await element.updateComplete;
    const input = element.shadowRoot!.querySelector(
      '[data-field="model_identifier"]'
    ) as any;
    expect(input).to.exist;
    expect(input.value).to.equal(profile);
    expect((element as any)._currentModel.model_identifier).to.equal(profile);
  });

  it('stores only the bearer credential and enables listing without IAM keys', async () => {
    (element as any)._bedrockApiKey = ' synthetic-bedrock-key ';
    (element as any)._bedrockAccessKeyId = 'stale-iam-key';
    (element as any)._bedrockSecretAccessKey = 'stale-secret';
    (element as any)._syncBedrockApiKey();
    expect(JSON.parse((element as any)._currentModel.api_key)).to.deep.equal({
      aws_bearer_token_bedrock: 'synthetic-bedrock-key',
    });
    expect((element as any)._bedrockCredsComplete).to.equal(true);
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('[data-field="bedrock_api_key"]'))
      .to.exist;
    expect(
      element.shadowRoot!.querySelector('[data-field="bedrock_access_key_id"]')
    ).not.to.exist;
  });
  it('lists with the key only in the POST body and preserves the selected auth on submit', async () => {
    (element as any)._bedrockApiKey = 'synthetic-bedrock-key';
    (element as any)._currentModel.model_identifier = 'amazon.nova-pro-v1:0';
    (element as any)._syncBedrockApiKey();
    await (element as any)._fetchModelsForCurrentProvider();
    const call = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('available-models'))!;
    expect(String(call.args[0])).not.to.contain('synthetic-bedrock-key');
    expect(JSON.parse(call.args[1]!.body as string)).to.deep.equal({
      model_kind: 'llm',
      aws_bearer_token_bedrock: 'synthetic-bedrock-key',
      aws_region_name: 'us-east-1',
    });
    expect(
      (element as any)._buildMetaDataForSubmit().provider_runtime
    ).to.include({ auth_method: 'api_key', region: 'us-east-1' });
  });
  it('requires a replacement credential when switching an existing IAM model to an API key', async () => {
    element.model = {
      id: 'synthetic-model',
      has_api_key: true,
      provider_name: 'bedrock',
      meta_data: { provider_runtime: { region: 'us-east-1' } },
    } as unknown as AIModel;
    expect((element as any)._hasStoredBedrockCredentials).to.equal(false);
    await (element as any)._fetchModelsForCurrentProvider();
    expect((element as any)._modelsFetchError).to.contain('API key');
    expect(
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('available-models'))
    ).to.have.length(0);
  });
  it('restores a saved API key model and retains its encrypted key when saved with blank inputs', async () => {
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({ models: ['amazon.nova-pro-v1:0'], source: 'live' })
        )
    );
    element.open = false;
    await element.updateComplete;
    element.model = {
      id: 'existing-api-key-model',
      name: 'Bedrock Nova',
      model_kind: 'llm',
      provider_name: 'bedrock',
      model_identifier: 'amazon.nova-pro-v1:0',
      has_api_key: true,
      meta_data: {
        provider_runtime: { region: 'eu-west-1', auth_method: 'api_key' },
      },
    } as unknown as AIModel;
    element.open = true;
    await element.updateComplete;
    await element.updateComplete;
    expect((element as any)._bedrockAuth).to.equal('api_key');
    expect((element as any)._bedrockApiKey).to.equal('');
    expect((element as any)._hasStoredBedrockCredentials).to.equal(true);
    expect((element as any)._canEnablePreloopGateway).to.equal(true);
    await (element as any)._fetchModelsForCurrentProvider();
    const discovery = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('available-models'))!;
    expect(JSON.parse(discovery.args[1]!.body as string)).to.deep.equal({
      model_kind: 'llm',
      ai_model_id: 'existing-api-key-model',
      aws_region_name: 'eu-west-1',
    });
    (element as any)._syncFormFromDom = () => {};
    await (element as any)._handleFormSubmit(new Event('submit'));
    expect((element as any)._formError).to.equal(null);
    const update = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'PUT')!;
    const body = JSON.parse(update.args[1]!.body as string);
    expect(body).not.to.have.property('api_key');
    expect(body.meta_data.provider_runtime).to.deep.equal({
      region: 'eu-west-1',
      auth_method: 'api_key',
    });
  });

  it('does not invent auth metadata when preserving a legacy/API-created encrypted secret', () => {
    element.model = {
      id: 'existing-model',
      has_api_key: true,
      meta_data: { provider_runtime: { region: 'us-east-1' } },
    } as unknown as AIModel;
    (element as any)._currentModel.model_identifier = 'amazon.nova-pro-v1:0';
    (element as any)._bedrockAuth = 'iam';
    expect(
      (element as any)._buildMetaDataForSubmit().provider_runtime
    ).not.to.have.property('auth_method');
  });
});

describe('model discovery ownership and feedback', () => {
  let element: AddAIModelModal;
  let sandbox: SinonSandbox;
  let fetchStub: SinonStub;
  let pending: { resolve: (response: Response) => void; signal: AbortSignal }[];

  const response = (models: string[]) =>
    new Response(JSON.stringify({ models, source: 'live' }));

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'synthetic-access');
    localStorage.setItem('refreshToken', 'synthetic-refresh');
    sandbox = sinon.createSandbox();
    pending = [];
    // Deliberately ignore abort: ownership must guard every completion anyway.
    fetchStub = sandbox
      .stub(window, 'fetch')
      .callsFake(
        (_url, init) =>
          new Promise<Response>((resolve) =>
            pending.push({ resolve, signal: init.signal })
          )
      );
    element = await fixture(
      html`<add-ai-model-modal open></add-ai-model-modal>`
    );
    (element as any)._currentModel = {
      provider_name: 'openai',
      model_kind: 'llm',
      api_key: 'synthetic-key',
      api_endpoint: 'https://api.openai.com/v1',
    };
    await element.updateComplete;
  });

  afterEach(() => {
    sandbox.restore();
    localStorage.clear();
  });

  function change(field: string, value: string) {
    const input = element.shadowRoot!.querySelector(
      `[data-field="${field}"]`
    ) as any;
    input.value = value;
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
  }

  for (const kind of ['stt', 'tts']) {
    it(`keeps the newer ${kind} catalog when an older chat request completes`, async () => {
      const old = (element as any)._fetchModelsForCurrentProvider();
      (element as any)._handleServiceKindChange({ target: { value: kind } });
      expect(pending[0].signal.aborted).to.equal(true);
      pending[1].resolve(response(['speech-example']));
      await new Promise((resolve) => setTimeout(resolve));
      pending[0].resolve(response(['chat-example']));
      await old;
      expect((element as any)._modelSuggestions).to.deep.equal([
        'speech-example',
      ]);
      expect((element as any)._currentModel.model_kind).to.equal(kind);
    });
  }

  it('keeps newer loading state when an older finally runs', async () => {
    const old = (element as any)._fetchModelsForCurrentProvider();
    const latest = (element as any)._fetchModelsForCurrentProvider();
    pending[0].resolve(response(['old']));
    await old;
    expect((element as any)._isFetchingModels).to.equal(true);
    pending[1].resolve(response(['latest']));
    await latest;
    expect((element as any)._isFetchingModels).to.equal(false);
  });

  it('ignores an older error after a newer success', async () => {
    const old = (element as any)._fetchModelsForCurrentProvider();
    const latest = (element as any)._fetchModelsForCurrentProvider();
    pending[1].resolve(response(['latest']));
    await latest;
    pending[0].resolve(
      new Response(JSON.stringify({ detail: 'Old failure' }), { status: 400 })
    );
    await old;
    expect((element as any)._modelsFetchError).to.equal(null);
    expect((element as any)._modelSuggestions).to.deep.equal(['latest']);
  });

  it('rejects an old provider A response after A to B to A', async () => {
    const old = (element as any)._fetchModelsForCurrentProvider();
    await (element as any)._handleProviderChange({
      target: { value: 'anthropic' },
    });
    await (element as any)._handleProviderChange({
      target: { value: 'openai' },
    });
    pending[0].resolve(response(['old']));
    await old;
    expect(pending[0].signal.aborted).to.equal(true);
    expect((element as any)._modelSuggestions).to.deep.equal([]);
  });

  for (const [field, value] of [
    ['api_key', 'replacement-key'],
    ['api_endpoint', 'https://example.com/v1'],
  ]) {
    it(`invalidates discovery when ${field} changes`, async () => {
      const old = (element as any)._fetchModelsForCurrentProvider();
      change(field, value);
      pending[0].resolve(response(['old']));
      await old;
      expect(pending[0].signal.aborted).to.equal(true);
      expect((element as any)._modelSuggestions).to.deep.equal([]);
      expect((element as any)._isFetchingModels).to.equal(false);
    });
  }

  it('retains manual entry when credentials change', async () => {
    (element as any)._isOtherModel = true;
    (element as any)._currentModel.model_identifier = 'custom-example';
    change('api_key', 'replacement-key');
    await element.updateComplete;
    const manual = element.shadowRoot!.querySelector(
      '[data-field="model_identifier"]'
    ) as any;
    expect(manual.value).to.equal('custom-example');
  });

  for (const close of ['reopen', 'unmount']) {
    it(`invalidates a pending listing on ${close}`, async () => {
      const old = (element as any)._fetchModelsForCurrentProvider();
      if (close === 'unmount') element.remove();
      else {
        element.open = false;
        await element.updateComplete;
        element.open = true;
        await element.updateComplete;
      }
      pending[0].resolve(response(['old']));
      await old;
      expect(pending[0].signal.aborted).to.equal(true);
      expect((element as any)._modelSuggestions).to.deep.equal([]);
    });
  }

  it('announces repeated provider failures and recovery without refreshing the console session', async () => {
    const alert = element.shadowRoot!.querySelector('[role="alert"]')!;
    const status = element.shadowRoot!.querySelector('[role="status"]')!;
    for (let attempt = 0; attempt < 2; attempt++) {
      const fetching = (element as any)._fetchModelsForCurrentProvider();
      await element.updateComplete;
      expect(alert.textContent!.trim()).to.equal('');
      pending[attempt].resolve(
        new Response(
          JSON.stringify({
            detail: 'Invalid provider key. Check the key and try again.',
          }),
          { status: 400 }
        )
      );
      await fetching;
      await element.updateComplete;
      expect(alert.textContent).to.contain('Invalid provider key');
      expect(element.shadowRoot!.querySelector('[role="alert"]')).to.equal(
        alert
      );
      expect((element as any)._currentModel.api_key).to.equal('synthetic-key');
    }
    const recovery = (element as any)._fetchModelsForCurrentProvider();
    pending[2].resolve(response(['recovered']));
    await recovery;
    await element.updateComplete;
    expect(status.textContent).to.contain('Fetched 1 models');
    expect(fetchStub.callCount).to.equal(3);
    expect(
      fetchStub
        .getCalls()
        .every((c) => String(c.args[0]).includes('available-models'))
    ).to.equal(true);
    expect(localStorage.getItem('accessToken')).to.equal('synthetic-access');
  });
});

describe('OpenRouter provider routing', () => {
  it('shows and saves routing controls while preserving advanced settings', async () => {
    const element = await fixture<AddAIModelModal>(
      html`<add-ai-model-modal></add-ai-model-modal>`
    );
    element.model = {
      id: 'model-1',
      name: 'Example model',
      provider_name: 'openrouter',
      model_identifier: 'example/model',
      api_endpoint: 'https://openrouter.ai/api/v1',
      model_kind: 'llm',
      model_parameters: {
        temperature: 0.2,
        provider: {
          only: ['host-a'],
          ignore: ['host-b'],
          zdr: true,
          data_collection: 'deny',
          allow_fallbacks: false,
          sort: 'latency',
        },
      },
    } as AIModel;
    element.open = true;
    await element.updateComplete;
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.textContent).to.contain('Provider routing');
    const only = root.querySelector('[data-routing="only"]') as any;
    expect(only.value).to.equal('host-a');
    only.value = 'host-c, host-d';
    only.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    const params = (element as any)._buildModelParametersForSubmit();
    expect(params.temperature).to.equal(0.2);
    expect(params.provider).to.deep.equal({
      only: ['host-c', 'host-d'],
      ignore: ['host-b'],
      zdr: true,
      data_collection: 'deny',
      allow_fallbacks: false,
      sort: 'latency',
    });
    (element as any)._currentModel = {
      ...(element as any)._currentModel,
      provider_name: 'openai',
      api_endpoint: 'https://api.openai.com/v1',
    };
    await element.updateComplete;
    expect(root.querySelector('[data-routing="only"]')).not.to.exist;
    expect((element as any)._buildModelParametersForSubmit()).to.deep.equal({
      temperature: 0.2,
    });
  });
});
