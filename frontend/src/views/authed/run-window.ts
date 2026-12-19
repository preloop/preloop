import { html } from 'lit';
import { repeat } from 'lit/directives/repeat.js';

/**
 * Groups and their members share the outlet's scroll position. Measure actual
 * row heights (including wrapped labels and the open group), leaving space
 * for offscreen records. Keep a focused row mounted across scrolls.
 */
export class RunWindow {
  private heights = new Map<string, number>();
  private first = 0;
  private end = 20;

  clear(): void {
    this.heights.clear();
    this.first = 0;
    this.end = 20;
  }

  measure(
    container: Element | null,
    keys: string[],
    estimate: number
  ): boolean {
    if (!container) return false;
    const rect = container.getBoundingClientRect();
    let changed = false;
    for (const row of container.querySelectorAll<HTMLElement>(
      ':scope > [data-window]'
    )) {
      const key = row.dataset.window!;
      const height = row.getBoundingClientRect().height;
      if (height && height !== this.heights.get(key)) {
        this.heights.set(key, height);
        changed = true;
      }
    }
    let y = rect.top;
    let first = 0;
    let end = 0;
    for (const key of keys) {
      y += this.heights.get(key) ?? estimate;
      if (y < 0) first++;
      end++;
      if (y > innerHeight) break;
    }
    first = Math.max(0, first - 5);
    end = Math.min(keys.length, end + 5);
    changed ||= this.first !== first || this.end !== end;
    this.first = first;
    this.end = end;
    return changed;
  }

  render<T>(
    rows: readonly T[],
    keyOf: (row: T) => string,
    estimate: number,
    pinned: readonly (string | null)[],
    render: (row: T, index: number) => unknown,
    columns = 0
  ): unknown {
    const visible: Array<{ key: string; index: number; height: number }> = [];
    let gap = 0;
    const space = (index: number): void => {
      if (gap) visible.push({ key: 'gap:' + index, index: -1, height: gap });
      gap = 0;
    };
    rows.forEach((row, index) => {
      const key = keyOf(row);
      if ((index >= this.first && index < this.end) || pinned.includes(key)) {
        space(index);
        visible.push({ key: 'row:' + key, index, height: 0 });
      } else gap += this.heights.get(key) ?? estimate;
    });
    space(rows.length);
    return repeat(
      visible,
      (entry) => entry.key,
      ({ index, height }) => {
        if (index >= 0) return render(rows[index], index);
        const style = 'height:' + height + 'px';
        // The trailing spacer moves as rows mount. If it anchors the
        // viewport, a large scroll can skip the newly rendered rows.
        return columns
          ? html`<tbody style="overflow-anchor: none">
              <tr aria-hidden="true">
                <td colspan=${columns} style=${style}></td>
              </tr>
            </tbody>`
          : html`<div aria-hidden="true" style=${style}></div>`;
      }
    );
  }
}
