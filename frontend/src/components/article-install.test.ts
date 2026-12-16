import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import './article-install';

describe('article install actions', () => {
  afterEach(() => sinon.restore());

  async function setup(): Promise<{
    block: HTMLElement;
    goal: sinon.SinonSpy;
    button: HTMLButtonElement;
  }> {
    const goal = sinon.spy();
    Object.defineProperty(window, 'plausible', {
      configurable: true,
      value: goal,
    });
    const block = await fixture<HTMLElement>(html`
      <article-install>
        <strong>Install</strong>
        <code slot="command">example install</code>
        <a slot="video" href="#video">Overview</a>
        <a slot="demo" href="#demo">Book a demo</a>
      </article-install>
    `);
    return { block, goal, button: block.shadowRoot!.querySelector('button')! };
  }

  afterEach(() => {
    Reflect.deleteProperty(window, 'plausible');
  });

  it('copies the visible command and counts only successful writes', async () => {
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    const { button, goal } = await setup();
    button.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(write.calledOnceWithExactly('example install')).to.be.true;
    expect(button.textContent).to.contain('Copied');
    expect(goal.firstCall.args[0]).to.equal('Install Copy');
    expect(goal.callCount).to.equal(1);
  });

  it('does not count a rejected clipboard and failed fallback', async () => {
    sinon.stub(navigator.clipboard, 'writeText').rejects();
    sinon.stub(document, 'execCommand').returns(false);
    const { button, goal } = await setup();
    button.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(button.textContent).not.to.contain('Copied');
    expect(goal.called).to.be.false;
  });

  it('keeps native links and distinguishes a video link from playback', async () => {
    const { block, goal } = await setup();
    for (const link of block.querySelectorAll('a')) {
      link.addEventListener('click', (event) => event.preventDefault());
      link.click();
    }
    expect(goal.args.map((args) => args[0])).to.deep.equal([
      'Hero Video Link',
      'Demo Click',
    ]);
  });
});
