import { expect, fixture, html } from '@open-wc/testing';
import { renderExecutionModel } from './execution-presentation';

describe('a run model read aloud or copied (#3357)', () => {
  it('keeps the model, provider and the more count apart', async () => {
    const el = await fixture(
      html`<div>
        ${renderExecutionModel({
          models_used: [
            { model_alias: 'example-model', provider_name: 'example-provider' },
            { model_alias: 'second-model', provider_name: 'example-provider' },
          ],
        } as never)}
      </div>`
    );
    expect(el.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'example-model, example-provider +1'
    );
  });
});
