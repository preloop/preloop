import { expect, fixture, html, nextFrame } from '@open-wc/testing';
import { css, LitElement } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import { WINDOW_FROM, WindowedRows } from './windowed-rows';

@customElement('test-windowed-rows')
class Rows extends LitElement {
  static styles = css`
    :host {
      display: block;
    }
  `;
  @property({ attribute: false }) items: string[] = [];
  @property({ type: Boolean }) grid = false;
  /** Rows of uneven height, unlike the estimate. */
  heightOf = (id: string) => 20 + (Number(id) % 5) * 10;
  rows!: WindowedRows;

  connectedCallback(): void {
    this.rows ??= new WindowedRows(this, {
      container: () => this.renderRoot.querySelector('main'),
      overscan: 2,
      estimate: 90,
      grid: this.grid,
      spacer: (height) =>
        html`<i
          aria-hidden="true"
          style="display: block; grid-column: 1 / -1; overflow-anchor: none; height: ${height}px"
        ></i>`,
    });
    super.connectedCallback();
  }

  render() {
    return html`<main
      style=${this.grid ? 'display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(100px, 1fr))' : ''}
    >
      ${this.rows.render(
        this.items,
        (id) => id,
        (row, key) =>
          row.map(
            (id) =>
              html`<div
                tabindex="0"
                data-selection-id=${id}
                data-window=${id === key ? key : undefined}
                style="height: ${this.grid ? 50 : this.heightOf(id)}px"
              >
                ${id}
              </div>`
          )
      )}
    </main>`;
  }
}

describe('WindowedRows', () => {
  let port: HTMLElement;
  let host: Rows;

  async function mount(count: number, grid = false): Promise<void> {
    port = await fixture(
      html`<div style="height: 300px; width: 450px; overflow-y: auto">
        <test-windowed-rows
          ?grid=${grid}
          .items=${Array.from({ length: count }, (_, i) => String(i))}
        ></test-windowed-rows>
      </div>`
    );
    host = port.querySelector('test-windowed-rows') as Rows;
    await settle();
  }
  async function settle(): Promise<void> {
    for (let i = 0; i < 3; i++) {
      await host.updateComplete;
      await nextFrame();
    }
  }
  const drawn = () => [
    ...host.renderRoot.querySelectorAll<HTMLElement>('[data-selection-id]'),
  ];
  const row = (id: string) =>
    host.renderRoot.querySelector<HTMLElement>(`[data-selection-id="${id}"]`);

  it('draws a short list whole', async () => {
    await mount(WINDOW_FROM);
    expect(drawn()).to.have.length(WINDOW_FROM);
    expect(host.rows.windowed).to.equal(false);
  });

  it('learns the height of rows it has not drawn from those it has', async () => {
    await mount(500);
    expect(host.rows.windowed).to.equal(true);
    expect(drawn().length).to.be.lessThan(100);
    // 40px on average; the estimate alone would make the page 45,000px.
    expect(port.scrollHeight).to.be.within(16_000, 24_000);
  });

  it('draws an item that is far away on request', async () => {
    await mount(500);
    expect(row('400')).to.equal(null);
    const found = await host.rows.reveal('400');
    expect(found).to.equal(row('400'));
    expect(await host.rows.reveal('unknown')).to.equal(null);
  });

  it('puts an item back where it was after rows were added above it', async () => {
    await mount(500);
    port.scrollTop = 6000;
    await settle();
    const place = host.rows.anchor()!;
    host.items = [
      ...Array.from({ length: 70 }, (_, i) => String(1000 + i)),
      ...host.items,
    ];
    await host.updateComplete;
    await host.rows.restore(place);
    await settle();
    const again = host.rows.anchor()!;
    expect(again.id).to.equal(place.id);
    expect(Math.abs(again.offset - place.offset)).to.be.at.most(1);
  });

  it('keeps the focused item drawn, and focused', async () => {
    await mount(500);
    row('3')!.focus();
    port.scrollTop = 9000;
    await settle();
    expect(host.shadowRoot!.activeElement).to.equal(row('3'));
    expect(row('30')).to.equal(null);
  });

  it('keeps grid rows full and counts the gaps between them', async () => {
    await mount(600, true);
    const columns = new Set(drawn().map((item) => item.offsetLeft)).size;
    expect(columns).to.equal(4);
    expect(port.scrollHeight).to.equal((600 / columns) * 60 - 10);
    port.scrollTop = 4000;
    await settle();
    expect(drawn().length % columns).to.equal(0);
    expect(port.scrollHeight).to.equal((600 / columns) * 60 - 10);

    port.style.width = '230px';
    await settle();
    await settle();
    expect(new Set(drawn().map((item) => item.offsetLeft)).size).to.equal(2);
    expect(port.scrollHeight).to.equal(300 * 60 - 10);
  });

  it('follows the window where the page itself scrolls', async () => {
    await mount(500);
    port.style.cssText = '';
    // Moved out of its scroll box, as in another layout.
    document.body.append(host);
    try {
      await settle();
      window.scrollTo(0, 8000);
      await nextFrame();
      await settle();
      expect(row('0')).to.equal(null);
      const box = drawn().map((item) => item.getBoundingClientRect());
      expect(Math.min(...box.map((rect) => rect.top))).to.be.at.most(0);
      expect(Math.max(...box.map((rect) => rect.bottom))).to.be.at.least(
        innerHeight
      );
    } finally {
      host.remove();
      window.scrollTo(0, 0);
    }
  });
});
