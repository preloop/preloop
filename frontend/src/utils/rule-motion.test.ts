import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import { transitionRules } from './rule-motion';
describe('Rule transitions', () => {
  afterEach(() => sinon.restore());
  it('exports a nested participant for a document transition and restores existing parts', async () => {
    const outer = await fixture<HTMLElement>(html`<div></div>`);
    const inner = document.createElement('div');
    inner.setAttribute('exportparts', 'kept');
    outer.attachShadow({ mode: 'open' }).append(inner);
    const item = document.createElement('button');
    inner.attachShadow({ mode: 'open' }).append(item);
    let seen = false;
    sinon
      .stub(window, 'matchMedia')
      .returns({ matches: false } as MediaQueryList);
    sinon.stub(document, 'startViewTransition').callsFake((update) => {
      seen =
        item.part.contains('rule-when') &&
        inner.getAttribute('exportparts') === 'kept,rule-when';
      const finished = Promise.resolve().then(update as () => Promise<void>);
      return { ready: finished, finished } as ViewTransition;
    });
    await transitionRules({ when: item }, async () => ({ when: item }));
    expect(seen).to.equal(true);
    expect(item.part.length).to.equal(0);
    expect(inner.getAttribute('exportparts')).to.equal('kept');
  });
  it('applies reduced motion instantly and uses FLIP when transitions are missing', async () => {
    const el = await fixture<HTMLElement>(html`<div>Rule</div>`);
    const animate = sinon.spy(el, 'animate');
    const media = sinon.stub(window, 'matchMedia');
    media.returns({ matches: true } as MediaQueryList);
    const transition = sinon
      .stub(document, 'startViewTransition')
      .value(undefined);
    await transitionRules({ when: el }, async () => ({ when: el }));
    expect(animate.called).to.be.false;
    media.returns({ matches: false } as MediaQueryList);
    await transitionRules({ when: el }, async () => {
      el.style.marginLeft = '30px';
      return { when: el };
    });
    expect(animate.calledOnce).to.be.true;
    transition.restore();
  });
});
