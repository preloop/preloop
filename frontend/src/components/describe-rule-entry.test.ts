import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './governance-rule-set-editor';
import type { ToolRulePage } from '../views/authed/tool-rule-page';

describe('Scoped rules share the page without changing account rules', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });
  it('opens the current tool in words mode and settles through the scope owner', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response('[]'));
    const el = await fixture<
      HTMLElement & { _openRuleEditor(): Promise<void> }
    >(
      html`<governance-rule-set-editor
        toolName="write_record"
        serverName="Documents"
        serverId="documents"
      ></governance-rule-set-editor>`
    );
    const host = el.shadowRoot!;
    // A failed lazy import rejects the opener but leaves whenDefined pending.
    const openEditor = sinon.spy(el, '_openRuleEditor');
    host
      .querySelector<HTMLElement>('[data-testid=describe-tool-rule]')!
      .click();
    expect(openEditor.calledOnce).to.be.true;
    await openEditor.firstCall.returnValue;
    expect(customElements.get('tool-rule-page')).to.be.a('function');
    const page = () => host.querySelector<ToolRulePage>('tool-rule-page');
    await waitUntil(() => !!page()?.shadowRoot!.querySelector('textarea'));
    const root = page()!.shadowRoot!;
    const click = (label: string): void =>
      [...root.querySelectorAll('button')]
        .find((b) => b.textContent!.trim() === label)!
        .click();
    expect(root.textContent).to.contain('Describe the rule');
    click('Every call');
    await page()!.updateComplete;
    click('Continue');
    await waitUntil(() => !!root.querySelector('button.deny'));
    click('Deny');
    await page()!.updateComplete;
    click('Check rule');
    await waitUntil(() => !!root.querySelector('.summary'));
    let attempts = 0;
    el.addEventListener('save-rule', (event: Event) => {
      const { formData, toolName, reject, resolve } = (event as CustomEvent)
        .detail;
      expect(toolName).to.equal('write_record');
      expect(formData.action).to.equal('deny');
      if (!attempts++) reject('Try again');
      else resolve();
    });
    click('Save rule');
    await waitUntil(() => root.textContent!.includes('Try again'));
    click('Save rule');
    await waitUntil(() => !page());
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/access-rules'))
    ).to.be.false;
  });
  it('keeps global drafting unavailable for built-in tools', async () => {
    const el = await fixture(
      html`<governance-rule-set-editor
        toolName="inspect"
      ></governance-rule-set-editor>`
    );
    expect(el.shadowRoot!.querySelector('[data-testid=describe-tool-rule]')).not
      .to.exist;
  });
});
