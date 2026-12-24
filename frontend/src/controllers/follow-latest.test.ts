import { aTimeout, expect, fixture, html, nextFrame } from '@open-wc/testing';
import { LitElement, css } from 'lit';
import { state } from 'lit/decorators.js';
import { sendKeys, sendMouse } from '@web/test-runner-commands';
import { FollowLatest, jumpToLatestLabel } from './follow-latest';

class FollowHost extends LitElement {
  static styles = css`
    .box {
      width: 300px;
      height: 200px;
      overflow-y: auto;
      font: 12px/20px monospace;
    }
    .line {
      overflow-wrap: anywhere;
    }
  `;
  @state() lines: string[] = [];
  @state() hiddenTab = false;
  @state() generation = 0;
  full = true;
  follow = new FollowLatest(this, {
    container: () => this.box,
    canResume: () => this.full,
    newest: () => this.lines[this.lines.length - 1],
  });
  get box(): HTMLElement | null {
    return this.renderRoot?.querySelector<HTMLElement>('.box');
  }
  get gap(): number {
    const box = this.box!;
    return box.scrollHeight - box.scrollTop - box.clientHeight;
  }
  add(count: number, text = 'line'): Promise<boolean> {
    const from = this.lines.length;
    this.lines = [
      ...this.lines,
      ...Array.from({ length: count }, (_, i) => `${text} ${from + i}`),
    ];
    return this.updateComplete;
  }
  render() {
    const content = html`<div data-follow-content>
      ${this.lines.map((line) => html`<div class="line">${line}</div>`)}
      <slot></slot>
      <details>
        <summary>More</summary>
        <div style="height: 900px">Long</div>
      </details>
    </div>`;
    if (this.hiddenTab) return html`<p>Other tab</p>`;
    return this.generation % 2
      ? html`<section><div class="box" tabindex="0">${content}</div></section>`
      : html`<div class="box" tabindex="0">${content}</div>`;
  }
}
customElements.define('follow-host', FollowHost);

const frames = async (n = 3) => {
  for (let i = 0; i < n; i++) await nextFrame();
};

async function mount(lines = 60): Promise<FollowHost> {
  const el = await fixture<FollowHost>(html`<follow-host></follow-host>`);
  await el.add(lines);
  await frames();
  expect(el.gap).to.be.at.most(1);
  return el;
}

const centre = (el: FollowHost): [number, number] => {
  const box = el.box!.getBoundingClientRect();
  return [Math.round(box.left + 100), Math.round(box.top + 100)];
};

describe('FollowLatest', () => {
  afterEach(async () => {
    await sendMouse({ type: 'up' });
    await sendMouse({ type: 'move', position: [1, 1] });
  });

  it('stays at the end through hundreds of lines, before the next paint', async () => {
    const el = await mount();
    for (let i = 0; i < 6; i++) {
      await el.add(300);
      await nextFrame();
      await nextFrame();
      expect(el.gap, `chunk ${i}`).to.be.at.most(1);
      expect(el.follow.following).to.equal(true);
    }
  });

  it('is not switched off by the late event of its own scroll', async () => {
    const el = await mount();
    // The box grows after our scroll and before its event is delivered.
    el.box!.scrollTop = el.box!.scrollHeight;
    await el.add(400);
    el.box!.dispatchEvent(new Event('scroll'));
    await frames();
    expect(el.follow.following).to.equal(true);
    expect(el.gap).to.be.at.most(1);
  });

  it('follows wrapped lines, late images and a resized box', async () => {
    const el = await mount();
    await el.add(40, 'long '.repeat(400));
    await frames();
    expect(el.gap).to.be.at.most(1);
    const image = document.createElement('div');
    el.append(image);
    await frames();
    image.style.height = '700px';
    await frames();
    expect(el.gap).to.be.at.most(1);
    el.box!.style.width = '120px';
    await frames();
    expect(el.gap).to.be.at.most(1);
    el.box!.style.height = '90px';
    await frames();
    expect(el.gap).to.be.at.most(1);
    expect(el.follow.following).to.equal(true);
  });

  it('finds a replaced box and one that was hidden by a tab', async () => {
    const el = await mount();
    el.generation++;
    await el.updateComplete;
    await el.add(200);
    await frames();
    expect(el.gap).to.be.at.most(1);
    el.hiddenTab = true;
    await el.updateComplete;
    await el.add(200);
    el.hiddenTab = false;
    await el.updateComplete;
    await frames();
    expect(el.gap).to.be.at.most(1);
    el.box!.style.display = 'none';
    await el.add(200);
    await frames();
    el.box!.style.display = '';
    await frames();
    expect(el.gap).to.be.at.most(1);
    expect(el.follow.following).to.equal(true);
  });

  it('pauses on wheel up, holds the place, counts, and resumes at the end', async () => {
    const el = await mount();
    el.box!.dispatchEvent(new WheelEvent('wheel', { deltaY: -30 }));
    el.box!.scrollTop -= 300;
    await frames();
    expect(el.follow.following).to.equal(false);
    expect(el.follow.away).to.equal(true);
    const held = el.box!.scrollTop;
    await el.add(12);
    await frames();
    expect(el.box!.scrollTop).to.equal(held);
    expect(el.follow.newSince(el.lines, (line) => line)).to.equal(12);
    el.box!.scrollTop = el.box!.scrollHeight;
    await frames();
    expect(el.follow.following).to.equal(true);
    await el.add(100);
    await frames();
    expect(el.gap).to.be.at.most(1);
  });

  it('does not resume from the small first step of a scroll up', async () => {
    const el = await mount();
    el.box!.dispatchEvent(new WheelEvent('wheel', { deltaY: -4 }));
    el.box!.scrollTop -= 4;
    await frames();
    expect(el.follow.following).to.equal(false);
    await el.add(50);
    await frames();
    expect(el.gap).to.be.greaterThan(500);
  });

  it('ignores a wheel down, a zoom and a wheel inside a nested box', async () => {
    const el = await mount();
    el.box!.dispatchEvent(new WheelEvent('wheel', { deltaY: 30 }));
    el.box!.dispatchEvent(
      new WheelEvent('wheel', { deltaY: -30, ctrlKey: true })
    );
    const inner = document.createElement('div');
    inner.style.cssText = 'height:50px;overflow-y:auto';
    inner.innerHTML = '<div style="height:500px"></div>';
    el.append(inner);
    await frames();
    inner.scrollTop = 100;
    inner.dispatchEvent(
      new WheelEvent('wheel', { deltaY: -30, bubbles: true, composed: true })
    );
    expect(el.follow.following).to.equal(true);
    inner.scrollTop = 0;
    inner.dispatchEvent(
      new WheelEvent('wheel', { deltaY: -30, bubbles: true, composed: true })
    );
    expect(el.follow.following).to.equal(false);
  });

  for (const key of ['PageUp', 'Home', 'ArrowUp', 'Shift+Space'])
    it(`pauses on ${key}`, async () => {
      const el = await mount();
      el.box!.focus();
      await sendKeys({ press: key });
      await aTimeout(50);
      expect(el.follow.following).to.equal(false);
      await el.add(60);
      await frames();
      expect(el.gap).to.be.greaterThan(500);
    });

  it('pauses while text is being selected, not on a plain click', async () => {
    const el = await mount();
    const [x, y] = centre(el);
    await sendMouse({ type: 'click', position: [x, y] });
    expect(el.follow.following).to.equal(true);
    await sendMouse({ type: 'move', position: [x, y] });
    await sendMouse({ type: 'down' });
    await sendMouse({ type: 'move', position: [x - 60, y - 30] });
    expect(el.follow.following).to.equal(false);
  });

  it('pauses when a held scrollbar moves the box up', async () => {
    const el = await mount();
    el.box!.dispatchEvent(new MouseEvent('mousedown', { button: 0 }));
    await aTimeout(450);
    el.box!.scrollTop -= 200;
    await frames();
    expect(el.follow.following).to.equal(false);
  });

  it('leaves an opened item in view instead of jumping past it', async () => {
    const el = await mount();
    const summary = el.shadowRoot!.querySelector('summary')!;
    const before = summary.getBoundingClientRect().top;
    summary.click();
    await frames();
    expect(el.follow.following).to.equal(false);
    expect(summary.getBoundingClientRect().top).to.equal(before);
  });

  it('puts a paused reader back in a replaced box', async () => {
    const el = await mount();
    el.follow.pause();
    el.follow.move(() => (el.box!.scrollTop = 340));
    el.generation++;
    await el.updateComplete;
    expect(el.box!.scrollTop).to.equal(340);
    expect(el.follow.following).to.equal(false);
  });

  it('does not resume while newer items are elsewhere', async () => {
    const el = await mount();
    el.full = false;
    el.follow.pause();
    el.follow.move(() => (el.box!.scrollTop = 100));
    el.box!.scrollTop = el.box!.scrollHeight;
    await frames();
    expect(el.follow.following).to.equal(false);
    el.follow.resume();
    expect(el.follow.following).to.equal(true);
  });

  it('drops its window listeners with the host', async () => {
    const el = await mount();
    const parent = el.parentElement!;
    el.remove();
    parent.append(el);
    await el.add(200);
    await frames();
    expect(el.gap).to.be.at.most(1);
  });

  it('words the way back', () => {
    expect(jumpToLatestLabel(0, 'line')).to.equal('Jump to latest');
    expect(jumpToLatestLabel(1, 'line')).to.equal('1 new line, jump to latest');
    expect(jumpToLatestLabel(3, 'entry')).to.equal(
      '3 new entries, jump to latest'
    );
  });
});
