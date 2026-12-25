import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { emulateMedia, sendKeys, sendMouse } from '@web/test-runner-commands';
import { css, LitElement, nothing } from 'lit';
import sinon from 'sinon';
import { state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import {
  disclose,
  installConsoleMotion,
  MOTION_NODE_LIMIT,
} from './console-motion';
import { MOTION } from './motion-tokens';
import consoleSurfaces from './styles/console-surfaces.css?inline';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from './utils/console-preferences';

let connects = 0;
class MotionChild extends LitElement {
  connectedCallback(): void {
    super.connectedCallback();
    connects++;
  }
  render() {
    return html`<p style="margin:0;height:60px">Child</p>`;
  }
}
customElements.define('motion-child', MotionChild);

class MotionHost extends LitElement {
  static styles = css`
    :host {
      display: block;
      width: 400px;
    }
    .panel {
      padding: 20px;
      border: 1px solid;
      margin: 10px 0;
    }
    .bar {
      display: flex;
      flex-wrap: wrap;
    }
    .side {
      display: none;
      flex-wrap: wrap;
      width: 100px;
    }
    .side.shown {
      display: flex;
      width: auto;
      flex: 1 1 100%;
    }
    [role='tab'] {
      border: 0;
      border-bottom: 2px solid transparent;
    }
    [role='tab'][aria-selected='true'] {
      border-bottom-color: rgb(0, 128, 0);
    }
  `;
  @state() open = false;
  @state() rows = 1;
  @state() tab = 0;
  @state() tick = 0;
  @state() side = false;
  @state() around = 0;
  render() {
    return html`<button id="toggle" @click=${() => (this.open = !this.open)}>
        Toggle
      </button>
      ${disclose(
        this.open,
        () =>
          html`<div class="panel">
              <input /><motion-child></motion-child>${this.tick}
              ${repeat(Array(this.rows).keys(), (i) => html`<i>${i}</i>`)}
            </div>
            ${nothing}`
      )}
      <p id="below">Below</p>
      <table>
        <tbody>
          <tr>
            <td><button id="row">Row</button></td>
          </tr>
          ${disclose(
            this.open,
            () =>
              html`<tr id="detail">
                <td style="padding:10px">
                  <div style="height:80px">More</div>
                </td>
              </tr>`
          )}
          ${repeat(
            Array(this.around).keys(),
            (i) =>
              html`<tr>
                <td>${i}</td>
              </tr>`
          )}
        </tbody>
      </table>
      <button
        id="side-toggle"
        aria-controls="side"
        aria-expanded=${this.side}
        @click=${() => (this.side = !this.side)}
      >
        Filters
      </button>
      <div class="bar">
        <div id="side" class=${this.side ? 'side shown' : 'side'}>
          <div style="width:150px;height:50px">Choices</div>
          ${this.side ? html`<div style="width:400px;height:50px">More</div>` : nothing}
        </div>
      </div>
      <p id="under-side">Under</p>
      <details>
        <summary>Summary</summary>
        <div style="height:120px">Body</div>
      </details>
      <sl-details summary="Shoelace"><div>Body</div></sl-details>
      <div role="tablist">
        ${['One', 'Two and more'].map(
          (label, i) =>
            html`<button
              role="tab"
              aria-controls="panel"
              aria-selected=${this.tab === i}
              @click=${() => (this.tab = i)}
            >
              ${label}
            </button>`
        )}
      </div>
      <div id="panel" role="tabpanel">Panel ${this.tab}</div>`;
  }
}
customElements.define('motion-host', MotionHost);

const $ = <T extends HTMLElement>(el: Element, selector: string): T =>
  el.shadowRoot!.querySelector<T>(selector)!;

async function press(target: Element): Promise<void> {
  const box = target.getBoundingClientRect();
  await sendMouse({
    type: 'click',
    position: [
      Math.round(box.left + box.width / 2),
      Math.round(box.top + Math.min(box.height / 2, 8)),
    ],
  });
}
const heightOf = (node: Element): number => node.getBoundingClientRect().height;

/** Heights of `read` on every frame until it stops for the motion's length. */
async function sample(read: () => number): Promise<number[]> {
  const seen: number[] = [];
  const until = performance.now() + MOTION.duration + 120;
  while (performance.now() < until) {
    seen.push(read());
    await nextFrame();
  }
  return seen;
}
const between = (seen: number[], low: number, high: number): number =>
  seen.filter((value) => value > low + 1 && value < high - 1).length;

describe('console motion', () => {
  let el: MotionHost;

  before(() => installConsoleMotion());

  beforeEach(async () => {
    setNewConsoleForTest(true);
    el = await fixture<MotionHost>(html`<motion-host></motion-host>`);
    connects = 0;
  });

  afterEach(async () => {
    await emulateMedia({ reducedMotion: 'no-preference' });
    resetConsolePreferencesForTest();
  });

  it('states the same tokens in CSS and in script', () => {
    expect(consoleSurfaces).to.contain(
      `--console-motion-duration: ${MOTION.duration}ms`
    );
    expect(consoleSurfaces).to.contain(
      `--console-motion-easing: ${MOTION.easing}`
    );
  });

  it('opens and closes through heights in between, then leaves the page', async () => {
    const below = $(el, '#below');
    const shut = below.getBoundingClientRect().top;
    const opening = sample(() => below.getBoundingClientRect().top);
    await press($(el, '#toggle'));
    const up = await opening;
    const wide = below.getBoundingClientRect().top;
    expect(wide).to.be.greaterThan(shut + 100);
    expect(between(up, shut, wide), 'opening frames').to.be.greaterThan(3);
    const panel = $(el, '.panel');
    expect(panel.dataset.disclose).to.equal(undefined);

    const closing = sample(() => below.getBoundingClientRect().top);
    await press($(el, '#toggle'));
    expect(panel.inert, 'closing content takes no input').to.equal(true);
    const down = await closing;
    expect(between(down, shut, wide), 'closing frames').to.be.greaterThan(3);
    expect($(el, '.panel')).to.equal(null);
    expect(below.getBoundingClientRect().top).to.equal(shut);
    expect(connects, 'the content was mounted once').to.equal(1);
  });

  it('turns back in the middle with the same content', async () => {
    await press($(el, '#toggle'));
    await sample(() => 0);
    const panel = $(el, '.panel');
    const full = heightOf(panel);
    $<HTMLInputElement>(el, 'input').value = 'kept';
    await press($(el, '#toggle'));
    await nextFrame();
    await nextFrame();
    el.open = true;
    await el.updateComplete;
    const back = await sample(() => heightOf(panel));
    expect($(el, '.panel')).to.equal(panel);
    expect(panel.inert).to.equal(false);
    expect($<HTMLInputElement>(el, 'input').value).to.equal('kept');
    expect(back[back.length - 1]).to.equal(full);
    expect(connects).to.equal(1);
  });

  it('keeps an open panel up to date without moving it', async () => {
    await press($(el, '#toggle'));
    await sample(() => 0);
    el.tick = 7;
    await el.updateComplete;
    expect($(el, '.panel').textContent).to.contain('7');
    expect($(el, '.panel').dataset.disclose).to.equal(undefined);
  });

  it('moves a table row through the box inside its cell', async () => {
    const table = $(el, 'table');
    const shut = heightOf(table);
    const seen = sample(() => heightOf(table));
    await press($(el, '#toggle'));
    const heights = await seen;
    const wide = heightOf(table);
    expect(between(heights, shut, wide)).to.be.greaterThan(3);
    await press($(el, '#toggle'));
    await sample(() => 0);
    expect($(el, '#detail')).to.equal(null);
  });

  it('is instant for a first render, a live update and a script', async () => {
    await sample(() => 0);
    await new Promise((resolve) => setTimeout(resolve, 1000));
    el.open = true;
    await el.updateComplete;
    expect($(el, '.panel').dataset.disclose).to.equal(undefined);
    $(el, '#toggle').click();
    await el.updateComplete;
    expect($(el, '.panel')).to.equal(null);
  });

  it('is instant with reduced motion, in Classic and for a large list', async () => {
    const instant = async (why: string) => {
      await press($(el, '#toggle'));
      await el.updateComplete;
      expect($(el, '.panel').dataset.disclose, why).to.equal(undefined);
      await press($(el, '#toggle'));
      await el.updateComplete;
      expect($(el, '.panel'), why).to.equal(null);
    };
    await emulateMedia({ reducedMotion: 'reduce' });
    await instant('reduced motion');
    await emulateMedia({ reducedMotion: 'no-preference' });
    setNewConsoleForTest(false);
    await instant('Classic');
    setNewConsoleForTest(true);
    el.rows = MOTION_NODE_LIMIT;
    await instant('large');
  });

  it('drops closing content when its page goes away', async () => {
    await press($(el, '#toggle'));
    await sample(() => 0);
    await press($(el, '#toggle'));
    const parent = el.parentElement!;
    el.remove();
    expect($(el, '.panel')).to.equal(null);
    parent.append(el);
    await sample(() => 0);
    expect($(el, '.panel')).to.equal(null);
  });

  it('gives every details the same motion, by mouse and by key', async () => {
    const details = $<HTMLDetailsElement>(el, 'details');
    const summary = $(el, 'summary');
    const shut = heightOf(details);
    let seen = sample(() => heightOf(details));
    await press(summary);
    let heights = await seen;
    const wide = heightOf(details);
    expect(wide).to.be.greaterThan(shut + 100);
    expect(between(heights, shut, wide), 'open').to.be.greaterThan(3);
    expect(details.dataset.motion).to.equal(undefined);
    summary.focus();
    seen = sample(() => heightOf(details));
    await sendKeys({ press: 'Enter' });
    heights = await seen;
    expect(details.open).to.equal(false);
    expect(between(heights, shut, wide), 'close').to.be.greaterThan(3);
    expect(heightOf(details)).to.equal(shut);
    expect(el.shadowRoot!.activeElement).to.equal(summary);
  });

  it('times Shoelace details with the same token', async () => {
    const details = $<HTMLElement>(el, 'sl-details');
    await press(details);
    const body = details.shadowRoot!.querySelector('.details__body')!;
    await waitUntil(() => body.getAnimations().length > 0);
    const { duration, easing } = body.getAnimations()[0].effect!.getTiming();
    expect(duration).to.equal(MOTION.duration);
    expect(easing).to.equal(MOTION.easing);
  });

  it('closes a panel that its own styles hide', async () => {
    const under = $(el, '#under-side');
    const top = () => under.getBoundingClientRect().top;
    const shut = top();
    await press($(el, '#side-toggle'));
    await sample(() => 0);
    const wide = top();
    expect(wide).to.be.greaterThan(shut + 90);
    const seen = sample(top);
    await press($(el, '#side-toggle'));
    const tops = await seen;
    expect(between(tops, shut, wide)).to.be.greaterThan(3);
    expect(Math.max(...tops), 'keeps its open shape').to.equal(wide);
    // Half of the choices left at once. The panel still starts from full.
    expect(
      tops.some((y) => y > shut + 55 && y < wide - 1),
      'starts from its full height'
    ).to.equal(true);
    expect(top()).to.equal(shut);
    const panel = $(el, '#side');
    expect(getComputedStyle(panel).display).to.equal('none');
    expect(panel.getAttribute('style') ?? '').to.equal('');
  });

  it('is instant for a row in a large table', async () => {
    el.around = MOTION_NODE_LIMIT / 2;
    await el.updateComplete;
    await press($(el, '#toggle'));
    await el.updateComplete;
    expect($(el, '#detail div').dataset.disclose).to.equal(undefined);
    // Only the table is large. What opens beside it still moves.
    expect($(el, '.panel').dataset.disclose).to.equal('opening');
    await press($(el, '#toggle'));
    await el.updateComplete;
    expect($(el, '#detail')).to.equal(null);
  });

  for (const [tag, part] of [
    ['sl-dialog', 'panel'],
    ['sl-drawer', 'panel'],
    ['sl-dropdown', 'panel'],
    ['sl-alert', 'base'],
  ]) {
    it(`times ${tag}, or not at all when still or large`, async () => {
      const spy = sinon.spy(Element.prototype, 'animate');
      const durations = async (rows: number): Promise<unknown[]> => {
        const box = document.createElement(tag) as HTMLElement & {
          show(): Promise<void>;
          updateComplete: Promise<unknown>;
        };
        const body = document.createElement('div');
        body.append(
          ...Array.from({ length: rows }, () => document.createElement('i'))
        );
        const trigger = document.createElement('button');
        trigger.slot = 'trigger';
        if (tag === 'sl-dropdown') box.append(trigger);
        box.append(body);
        el.after(box);
        await box.updateComplete;
        await press($(el, '#below'));
        spy.resetHistory();
        await box.show();
        const target =
          tag === 'sl-dropdown'
            ? box.shadowRoot!.querySelector('sl-popup')!.popup
            : box.shadowRoot!.querySelector(`[part~="${part}"]`);
        const found = spy
          .getCalls()
          .filter((call) => call.thisValue === target)
          .map((call) => (call.args[1] as KeyframeAnimationOptions).duration);
        box.remove();
        return found;
      };
      try {
        expect(await durations(1), 'moves').to.eql([MOTION.duration]);
        expect(await durations(MOTION_NODE_LIMIT), 'large').to.eql([0]);
        await emulateMedia({ reducedMotion: 'reduce' });
        expect(await durations(1), 'reduced motion').to.eql([0]);
      } finally {
        spy.restore();
      }
    });
  }

  it('slides the underline and fades the panel in on a tab change', async () => {
    const [one, two] =
      el.shadowRoot!.querySelectorAll<HTMLElement>('[role="tab"]');
    await press(two);
    await waitUntil(() => two.dataset.tabLine !== undefined);
    const line = two.getAnimations({ subtree: true });
    expect(line.length).to.be.greaterThan(0);
    expect($(el, '#panel').getAnimations()).to.have.length(1);
    await sample(() => 0);
    expect(two.dataset.tabLine).to.equal(undefined);
    expect(getComputedStyle(two).borderBottomColor).to.equal('rgb(0, 128, 0)');
    expect(one.dataset.tabLine).to.equal(undefined);
  });
});
