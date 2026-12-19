import sinon from 'sinon';
import '../../components/support-assistant';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './support-view';
import { OPEN_SUPPORT_EVENT, type SupportView } from './support-view';

describe('support-view', () => {
  afterEach(() => sinon.restore());

  it('keeps the action disabled when support configuration fails', async () => {
    const request = sinon
      .stub(window, 'fetch')
      .resolves(new Response(null, { status: 503 }));
    const el = await fixture<HTMLDivElement>(
      html`<div>
        <support-assistant></support-assistant><support-view></support-view>
      </div>`
    );
    await el.querySelector('support-assistant')!.ready;
    expect(
      el.querySelector('support-view')!.shadowRoot!.querySelector('sl-button')!
        .disabled
    ).to.equal(true);
    expect(request.calledOnce).to.equal(true);
  });

  it('opens the assistant on arrival and from its primary action', async () => {
    const request = sinon.stub(window, 'fetch').resolves(
      Response.json({
        proactive: false,
        retention_days: 30,
        operator_name: 'Support',
      })
    );
    const assistant = await fixture(
      html`<support-assistant></support-assistant>`
    );
    let opened = 0;
    const count = () => opened++;
    window.addEventListener(OPEN_SUPPORT_EVENT, count);
    try {
      const el = await fixture<SupportView>(
        html`<support-view></support-view>`
      );
      await waitUntil(() => opened === 1);
      expect(assistant.shadowRoot!.querySelector('sl-drawer')!.open).to.equal(
        true
      );
      const buttons = el.shadowRoot!.querySelectorAll('sl-button');
      expect(buttons.length).to.equal(1);
      const primary = buttons[0];
      expect(primary.getAttribute('variant')).to.equal('primary');
      expect(primary.textContent!.trim()).to.equal('Ask Preloop support');
      primary.click();
      expect(opened).to.equal(2);
      const reads = request.getCalls();
      expect(
        reads.every(({ args }) => (args[1]?.method ?? 'GET') === 'GET')
      ).to.equal(true);
      expect(
        reads
          .filter(({ args }) => String(args[0]).includes('/support/'))
          .map(({ args }) => String(args[0]).split('/').pop())
      ).to.eql(['config']);
    } finally {
      window.removeEventListener(OPEN_SUPPORT_EVENT, count);
    }
  });
});
