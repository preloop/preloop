import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import {
  type ConsoleRow,
  ConsoleWindowedList,
  shortName,
} from './console-windowed-list';
import './console-windowed-list';

const columns = [
  { label: 'Agent', sort: 'name' },
  { label: 'State' },
  { label: 'Owner' },
  { label: 'Device' },
  { label: 'Connections', numeric: true },
];
const row = (i: number): ConsoleRow => ({
  id: 'row-' + i,
  name: 'Agent ' + i + '-longname'.repeat(10),
  href: '/console/agents/' + i,
  facts: ['Active', 'Reviewer', 'Build server', i.toString()],
  actions: html`<button>View activity</button>`,
});
async function list(width: number, count = 500): Promise<ConsoleWindowedList> {
  await setViewport({ width, height: 800 });
  await loadShoelaceTokens();
  const element = await fixture<ConsoleWindowedList>(
    html` <console-windowed-list
      style=${'width:' + (width - (width < 768 ? 32 : width < 1200 ? 128 : 296)) + 'px'}
      label="Agents"
      .columns=${columns}
      sort="name"
      .count=${{ matched: count, total: count + 100 }}
      .present=${(item: ConsoleRow) => item}
      .rows=${Array.from({ length: count }, (_, i) => row(i))}
    ></console-windowed-list>`
  );
  await nextFrame();
  await nextFrame();
  return element;
}

describe('shortName', () => {
  it('keeps the end of a long name, where names of one template differ', () => {
    const name = (end: string) =>
      'Nightly comparison of the sample catalogue with the previous export for the documentation project ' +
      end;
    const [a, b] = [name('region one'), name('region two')].map(shortName);
    expect(a).to.not.equal(b);
    expect(a.length).to.be.at.most(92);
    expect(a).to.match(/^Nightly comparison .* … .*region one$/);
    expect(shortName('Release helper')).to.equal('Release helper');
    expect(shortName('x'.repeat(200)).length).to.be.at.most(92);
  });
});

describe('ConsoleWindowedList', () => {
  for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1439, 1440]) {
    it(`keeps name, state, owner and actions inside one accessible row at ${width}px`, async () => {
      const el = await list(width);
      const root = el.shadowRoot!;
      const first = root.querySelector<HTMLElement>('tr.data')!;
      const link = root.querySelector('.name a')!;
      link.dispatchEvent(
        new PointerEvent('pointerdown', { pointerType: 'touch' })
      );
      expect(link.classList.contains('pending')).to.be.true;
      link.dispatchEvent(new PointerEvent('pointercancel'));
      expect(link.classList.contains('pending')).to.be.false;
      expect(root.querySelectorAll('tr.data').length).to.be.lessThan(35);
      expect(root.querySelectorAll('[data-id="row-0"]')).to.have.length(1);
      expect(first.getAttribute('aria-rowindex')).to.equal('2');
      expect(
        root.querySelector('table')!.getAttribute('aria-rowcount')
      ).to.equal('501');
      const bounds = el.getBoundingClientRect();
      expect(el.scrollWidth).to.be.at.most(el.clientWidth);
      for (const selector of [
        '.name a',
        '.fact:nth-child(2)',
        '.fact:nth-child(3)',
        '.action button',
      ]) {
        const box = first.querySelector(selector)!.getBoundingClientRect();
        expect(box.width, selector).to.be.greaterThan(0);
        expect(box.left, selector).to.be.at.least(bounds.left);
        expect(box.right, selector).to.be.at.most(bounds.right + 1);
        if (width < 768 && ['.name a', '.action button'].includes(selector)) {
          expect(box.width).to.be.at.least(44);
          expect(box.height).to.be.at.least(44);
        }
      }
      if (width < 768) {
        expect(
          first.querySelector('.fact:nth-child(3)')!.getBoundingClientRect().top
        ).to.be.at.least(
          first.querySelector('.name')!.getBoundingClientRect().bottom
        );
        expect(root.querySelector('select')!.offsetWidth).to.be.greaterThan(0);
      } else if (width >= 1200)
        expect(root.querySelector('th')!.getAttribute('aria-sort')).to.equal(
          'ascending'
        );
      first.querySelector('button')!.click();
      await el.updateComplete;
      expect(first.querySelector('.details')!.textContent).to.include(
        'Build server'
      );
      expect(first.scrollWidth).to.be.at.most(first.clientWidth);
    });
  }

  it('formats only the visible cause groups and retains the server sort on resize', async () => {
    const el = await list(1280);
    const formatted = new Set<string>();
    el.columns = [
      { label: 'Cause', sort: 'name' },
      { label: 'State' },
      { label: 'Runs', numeric: true },
    ];
    el.sort = '-name';
    el.present = (item: ConsoleRow): ConsoleRow => {
      formatted.add(item.id);
      return {
        ...item,
        name: 'Connection unavailable',
        facts: ['Failed', '284'],
      };
    };
    await el.updateComplete;
    expect(formatted.size).to.be.lessThan(35);
    const root = el.shadowRoot!;
    expect(root.querySelector('th')?.getAttribute('aria-sort')).to.equal(
      'descending'
    );
    await setViewport({ width: 390, height: 800 });
    el.style.width = '358px';
    await nextFrame();
    expect(root.querySelector('select')?.value).to.equal('-name');
    expect(root.querySelector('tr.data')?.textContent).to.include('284');
    const trigger = root.querySelector<HTMLButtonElement>('.action button')!;
    trigger.focus();
    await sendKeys({ press: 'Enter' });
    await nextFrame();
    await nextFrame();
    expect(root.activeElement).to.equal(trigger);
    expect(root.querySelector('.details')?.textContent).to.include(
      'Connection unavailable'
    );
  });

  it('pins focus, measures open rows and restores the reading anchor across insertions and Back', async () => {
    const el = await list(1280);
    const root = el.shadowRoot!;
    const link = root.querySelector('tbody a') as HTMLAnchorElement;
    link.focus();
    const body = root.querySelector('tbody')!;
    body.scrollTop = 5000;
    await waitUntil(() => !!root.querySelector('[aria-rowindex="105"]'));
    expect(root.activeElement).to.equal(link);
    const current = el.anchor()!;
    const item = root.querySelector<HTMLElement>(`[data-id="${current.id}"]`)!;
    const top = item.getBoundingClientRect().top;
    item.querySelector('button')!.click();
    await nextFrame();
    expect(item.offsetHeight).to.be.greaterThan(80);
    el.rows = [row(-1), ...el.rows];
    await nextFrame();
    await nextFrame();
    expect(el.anchor()!.id).to.equal(current.id);
    expect(item.getBoundingClientRect().top).to.be.closeTo(top, 1);
    expect(root.activeElement).to.equal(link);
    const back = await list(1280);
    back.restore(current);
    await nextFrame();
    await nextFrame();
    expect(back.anchor()!.id).to.equal(current.id);
    expect(back.shadowRoot!.activeElement?.textContent).to.contain('Agent 0');
  });

  it('loads by keyboard, focuses the first added row and asks again on scroll', async () => {
    const el = await list(390, 50);
    el.more = true;
    let calls = 0;
    el.addEventListener('load-more', () => {
      calls++;
      el.fetching = true;
      window.setTimeout(() => {
        el.rows = [
          ...el.rows,
          ...Array.from({ length: 50 }, (_, i) => row(el.rows.length + i)),
        ];
        el.fetching = false;
      }, 10);
    });
    await el.updateComplete;
    el.shadowRoot!.querySelector<HTMLButtonElement>('.more')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement?.textContent?.includes('Agent 50') ?? false
    );
    expect(calls).to.equal(1);
    const body = el.shadowRoot!.querySelector('tbody')!;
    body.scrollTop = body.scrollHeight;
    await waitUntil(() => calls === 2);
    expect(el.shadowRoot!.activeElement?.textContent).to.include('Agent 50');
  });
});
