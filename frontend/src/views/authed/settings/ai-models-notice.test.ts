import { expect } from '@open-wc/testing';
import { html, render } from 'lit';
import { AIModelsView } from './ai-models-view';

describe('Models registration notice', () => {
  const warning = 'Added primary, extra-a. Could not add extra-b, extra-c.';

  function page(): {
    view: {
      isModalOpen: boolean;
      refreshes: number;
      openAddModelModal(): void;
    };
    saved: (warning?: string) => Promise<void>;
    notice: () => Element | null;
  } {
    const view = {
      models: [],
      isModalOpen: false,
      isConnected: true,
      refreshes: 0,
      editPermissions: { allows: () => true },
      openAddModelModal: AIModelsView.prototype.openAddModelModal,
      closeModal: AIModelsView.prototype.closeModal,
      clearSpend: () => {},
      activity: { reset: () => {} },
      fetchGeneration: 0,
      async fetchModels(): Promise<void> {
        this.refreshes++;
      },
      renderModelsList: () => html`<div>Models</div>`,
      renderDeleteConfirm: () => null,
    };
    view.openAddModelModal();
    return {
      view,
      async saved(additionalModelsWarning?: string): Promise<void> {
        const detail = {
          model: { model_identifier: 'primary' },
          additionalModels: [{ model_identifier: 'extra-a' }],
          additionalModelsWarning,
        };
        await Reflect.apply(AIModelsView.prototype['_handleModelSaved'], view, [
          { detail },
        ]);
      },
      notice(): Element | null {
        const root = document.createElement('div');
        render(Reflect.apply(AIModelsView.prototype.render, view, []), root);
        return root.querySelector('sl-alert[variant="warning"][open]');
      },
    };
  }

  it('shows a dismissible warning after close and refresh without replay', async () => {
    const { view, saved, notice } = page();
    await saved(warning);
    expect(view.isModalOpen).to.equal(false);
    expect(view.refreshes).to.equal(1);
    const alert = notice();
    expect(alert?.textContent?.trim()).to.equal(warning);
    expect(alert?.hasAttribute('closable')).to.equal(true);
    expect(alert?.querySelector('button, sl-button, form')).to.equal(null);
    Reflect.apply(AIModelsView.prototype['resetIdentity'], view, []);
    expect(notice()).to.equal(null);
  });

  it('keeps a full success quiet and ignores a late warning after reset', async () => {
    const { view, saved, notice } = page();
    await saved();
    expect(notice()).to.equal(null);
    Reflect.apply(AIModelsView.prototype['resetIdentity'], view, []);
    await saved(warning);
    expect(notice()).to.equal(null);
  });

  it('clears the previous result as soon as another add starts', async () => {
    const { view, saved, notice } = page();
    await saved(warning);
    expect(notice()?.textContent?.trim()).to.equal(warning);
    view.openAddModelModal();
    expect(notice()).to.equal(null);
    await saved();
    expect(notice()).to.equal(null);
    expect(view.refreshes).to.equal(2);
  });

  it('drops both visible and pending notices when Classic stops', async () => {
    const { view, saved, notice } = page();
    await saved(warning);
    expect(notice()?.textContent?.trim()).to.equal(warning);
    Reflect.apply(AIModelsView.prototype['stopClassic'], view, []);
    expect(notice()).to.equal(null);
    view.openAddModelModal();
    Reflect.apply(AIModelsView.prototype['stopClassic'], view, []);
    await saved(warning);
    expect(notice()).to.equal(null);
  });
});
