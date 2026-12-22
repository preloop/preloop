import { expect } from '@open-wc/testing';
import { LitElement, html } from 'lit';
import sinon from 'sinon';
import { HomeVisibility } from './home-visibility';

class HomeProbe extends LitElement {
  starts = 0;
  visibility = new HomeVisibility(this, () => this.starts++);
  protected shouldUpdate(): boolean {
    return !this.visibility.waiting;
  }
  render() {
    return html`<span>ready</span>`;
  }
}
customElements.define('home-visibility-probe', HomeProbe);

describe('Home visibility', () => {
  it('defers child mounts, starts once per connection and cancels on detach', async () => {
    const hidden = sinon.stub(document, 'hidden').get(() => true);
    const el = new HomeProbe();
    try {
      document.body.append(el);
      await el.updateComplete;
      expect(el.starts).to.equal(0);
      expect(el.shadowRoot?.querySelector('span')).to.equal(null);
      el.remove();
      hidden.get(() => false);
      document.dispatchEvent(new Event('visibilitychange'));
      expect(el.starts).to.equal(0);
      hidden.get(() => true);
      document.body.append(el);
      hidden.get(() => false);
      document.dispatchEvent(new Event('visibilitychange'));
      document.dispatchEvent(new Event('visibilitychange'));
      await el.updateComplete;
      expect(el.starts).to.equal(1);
      expect(el.shadowRoot?.textContent).to.contain('ready');
      el.remove();
      document.body.append(el);
      expect(el.starts).to.equal(2);
    } finally {
      el.remove();
      hidden.restore();
    }
  });
});
