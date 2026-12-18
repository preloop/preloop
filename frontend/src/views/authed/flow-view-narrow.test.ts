import { expect } from '@open-wc/testing';

import './flow-view';

const RUN_ID = '00000000-0000-4000-8000-000000000101';

const runs = [
  {
    id: RUN_ID,
    status: 'SUCCEEDED',
    start_time: '2026-03-09T10:00:00Z',
    end_time: '2026-03-09T10:02:00Z',
    trigger_subject:
      'example-organization/an-example-repository-with-a-long-name #1203 · ' +
      'Pull request synchronize · 949d625b',
    trigger_subject_url: 'https://example.com/example/example/pull/1203',
  },
  {
    id: '00000000-0000-4000-8000-000000000102',
    status: 'FAILED',
    start_time: '2026-03-09T09:00:00Z',
    end_time: '2026-03-09T09:01:00Z',
    trigger_subject: 'example/example #7',
  },
];

async function mount(width: number) {
  const element = document.createElement('flow-view') as any;
  element.flowReady = true;
  element.isNew = false;
  element.isEditing = false;
  element.initialized = true;
  element.flow = { id: 'flow-1', name: 'PR Reviewer', agent_type: 'codex' };
  element.recentExecutions = runs;
  const host = document.createElement('div');
  host.style.width = `${width}px`;
  host.appendChild(element);
  document.body.appendChild(host);
  await element.updateComplete;
  await new Promise((resolve) => requestAnimationFrame(resolve));
  const root = element.shadowRoot as ShadowRoot;
  const scroller = root.querySelector(
    '[data-recent-executions] .table-scroll'
  ) as HTMLElement;
  const table = scroller.querySelector('.executions-table') as HTMLElement;
  return { host, element, scroller, table };
}

describe('FlowView recent executions on a phone', () => {
  for (const width of [360, 390]) {
    it(`keeps the subject readable and the other columns reachable at ${width}px`, async () => {
      const { host, element, scroller, table } = await mount(width);
      try {
        const headers = [
          ...table.querySelectorAll('thead th'),
        ] as HTMLElement[];
        const [subject, status, started, duration] = headers.map((th) =>
          th.getBoundingClientRect()
        );
        // The subject had collapsed to zero pixels, with Status at its x.
        expect(subject.width).to.be.at.least(140);
        expect(status.left).to.be.at.least(subject.right - 1);
        for (const cell of table.querySelectorAll('td.subject-cell')) {
          expect((cell as HTMLElement).clientWidth).to.be.at.least(120);
        }

        // The linked subject still opens its pull request and can take focus.
        const link = table.querySelector(
          'td.subject-cell a.execution-subject-link'
        ) as HTMLAnchorElement;
        expect(link.getAttribute('href')).to.equal(
          'https://example.com/example/example/pull/1203'
        );
        expect(link.getBoundingClientRect().width).to.be.greaterThan(40);
        link.focus();
        expect(element.shadowRoot.activeElement).to.equal(link);

        // The table scrolls inside its own box, never the page or the host.
        expect(host.scrollWidth).to.equal(host.clientWidth);
        expect(scroller.scrollWidth).to.be.greaterThan(scroller.clientWidth);
        // Every column, Status and Started included, can be scrolled into
        // full view; none sits past the scroller's reach.
        const box = scroller.getBoundingClientRect();
        for (const th of headers) {
          scroller.scrollLeft = th.offsetLeft;
          const rect = th.getBoundingClientRect();
          expect(rect.left).to.be.at.least(box.left - 1);
          expect(rect.right).to.be.at.most(box.right + 1);
        }
        scroller.scrollLeft = 0;
        expect(started.width).to.be.greaterThan(0);
        expect(duration.width).to.be.greaterThan(0);

        // Started stays the row's keyboard destination.
        const startedLink = table.querySelector(
          'tbody tr.execution-row a.row-link'
        ) as HTMLAnchorElement;
        expect(startedLink.getAttribute('href')).to.equal(
          `/console/flows/executions/${RUN_ID}`
        );
        expect(startedLink.getBoundingClientRect().width).to.be.greaterThan(0);
      } finally {
        host.remove();
      }
    });
  }

  it('still gives the subject the slack on a wide page', async () => {
    const { host, scroller, table } = await mount(1280);
    try {
      expect(scroller.scrollWidth).to.equal(scroller.clientWidth);
      const subject = table.querySelector('td.subject-cell') as HTMLElement;
      expect(subject.clientWidth).to.be.at.least(table.clientWidth * 0.5);
    } finally {
      host.remove();
    }
  });
});
