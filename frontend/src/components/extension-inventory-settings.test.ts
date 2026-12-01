import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './extension-inventory-settings';
import type { ExtensionInventorySettings } from './extension-inventory-settings';

describe('extension inventory settings', () => {
  it('lets an account manager turn collection off and shows what is retained', async () => {
    const changes: boolean[] = [];
    const element = await fixture<ExtensionInventorySettings>(html`
      <extension-inventory-settings
        .loader=${async () => ({ collect_enabled: true })}
        .permissionLoader=${async () => true}
        .updater=${async (enabled: boolean) => {
          changes.push(enabled);
          return { collect_enabled: enabled };
        }}
      ></extension-inventory-settings>
    `);
    await waitUntil(() => !!element.shadowRoot?.querySelector('sl-switch'));
    const toggle = element.shadowRoot!.querySelector('sl-switch')!;
    expect(toggle.checked).to.equal(true);
    expect(toggle.disabled).to.equal(false);
    expect(element.shadowRoot!.textContent).to.contain('normal retention');
    toggle.click();
    await waitUntil(() => changes.length === 1 && !toggle.disabled);
    expect(changes).to.deep.equal([false]);
    expect(toggle.checked).to.equal(false);
  });

  it('shows the saved value to someone who cannot manage the account', async () => {
    const element = await fixture<ExtensionInventorySettings>(html`
      <extension-inventory-settings
        .loader=${async () => ({ collect_enabled: false })}
        .permissionLoader=${async () => false}
      ></extension-inventory-settings>
    `);
    await waitUntil(() => !!element.shadowRoot?.querySelector('sl-switch'));
    const toggle = element.shadowRoot!.querySelector('sl-switch')!;
    expect(toggle.checked).to.equal(false);
    expect(toggle.disabled).to.equal(true);
  });

  it('restores the original switch position when a save fails', async () => {
    const element = await fixture<ExtensionInventorySettings>(html`
      <extension-inventory-settings
        .loader=${async () => ({ collect_enabled: true })}
        .permissionLoader=${async () => true}
        .updater=${async () => {
          throw new Error('fixture request failed');
        }}
      ></extension-inventory-settings>
    `);
    await waitUntil(() => !!element.shadowRoot?.querySelector('sl-switch'));
    const toggle = element.shadowRoot!.querySelector('sl-switch')!;
    toggle.click();
    await waitUntil(() => !!element.shadowRoot?.querySelector('sl-alert'));
    expect(toggle.checked).to.equal(true);
    expect(toggle.disabled).to.equal(false);
  });
});
