import { html, fixture, expect } from '@open-wc/testing';
import sinon from 'sinon';
import './add-tracker-modal';
import type { AddTrackerModal } from './add-tracker-modal';

describe('Linear tracker', () => {
  afterEach(() => sinon.restore());
  for (const guided of [true, false]) {
    it(
      'uses a separate API key and a fixed origin in ' +
        (guided ? 'New' : 'Classic'),
      async () => {
        sinon.stub(window, 'fetch').resolves(new Response('{}'));
        const el = await fixture<AddTrackerModal>(
          html`<add-tracker-modal .guided=${guided}></add-tracker-modal>`
        );
        const root = el.shadowRoot!;
        expect(root.querySelector('sl-option[value=linear]')).to.exist;
        const picker = root.querySelector<HTMLInputElement>(
          'sl-select[name=type]'
        )!;
        picker.value = 'linear';
        picker.dispatchEvent(new Event('sl-change'));
        await el.updateComplete;
        expect(root.querySelector('sl-input[name=url]')).to.be.null;
        expect(root.querySelector('sl-input[name=api_key]')).to.exist;
        expect(root.textContent).to.contain('read-only');
      }
    );
  }
});
