import { quiet } from '../utils/when-quiet';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { allowance } from './allowance-fixture';
import './allowance-notice';
import type { AllowanceNotice } from './allowance-notice';

const answer = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status });

describe('allowance-notice', () => {
  let fetchStub: sinon.SinonStub;
  beforeEach(() => {
    quiet.ms = 0;
    localStorage.setItem('accessToken', 'test');
    localStorage.removeItem('preloop.allowance_notice.dismissed');
    fetchStub = sinon.stub(window, 'fetch');
  });
  afterEach(() => {
    quiet.ms = 2_500;
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('preloop.allowance_notice.dismissed');
  });

  async function mount(always = false): Promise<AllowanceNotice> {
    const element = await fixture<AllowanceNotice>(
      html`<allowance-notice ?always=${always}></allowance-notice>`
    );
    await waitUntil(() => fetchStub.called);
    await new Promise((done) => setTimeout(done, 20));
    await element.updateComplete;
    return element;
  }
  const box = (element: AllowanceNotice) =>
    element.shadowRoot!.querySelector<HTMLElement>('.notice');

  it('says the line, what happens and both ways to continue', async () => {
    fetchStub.callsFake(async () => answer(allowance()));
    const notice = box(await mount())!;
    expect(notice.textContent).to.contain('75% of your monthly allowance');
    expect(notice.textContent).to.contain('Nothing stops yet.');
    expect(notice.classList.contains('act')).to.equal(false);
    const links = Array.from(notice.querySelectorAll('[href]')).map((link) =>
      link.getAttribute('href')!
    );
    expect(links.some((href) => href.endsWith('#credit'))).to.equal(true);
    expect(links.some((href) => href.endsWith('#own-model'))).to.equal(true);
  });

  it('is amber only when somebody has to act soon', async () => {
    const notice = { ...allowance().notice!, line: 90 };
    fetchStub.callsFake(async () => answer(allowance({ notice })));
    expect(box(await mount())!.classList.contains('act')).to.equal(true);
  });

  it('stays away after a dismissal until the next line', async () => {
    fetchStub.callsFake(async () => answer(allowance()));
    const first = await mount();
    first.shadowRoot!.querySelector<HTMLElement>('button')!.click();
    await waitUntil(() => !box(first));
    expect(box(await mount())).to.equal(null);
    const notice = { ...allowance().notice!, key: 'monthly:2026-12-01:90' };
    fetchStub.callsFake(async () => answer(allowance({ notice })));
    expect(box(await mount())).to.exist;
  });

  it('shows use on Spend before the first line, and only there', async () => {
    fetchStub.callsFake(async () => answer(allowance({ notice: null })));
    expect(box(await mount())).to.equal(null);
    expect(box(await mount(true))!.textContent).to.contain('$7.62 of');
  });

  for (const [name, response] of [
    ['without the billing extension', () => answer({}, 404)],
    ['without an allowance', () => answer({ available: false })],
    ['when it cannot be read', () => answer({}, 500)],
  ] as const)
    it(`renders nothing ${name}`, async () => {
      fetchStub.callsFake(async () => response());
      expect(box(await mount(true))).to.equal(null);
    });
});
