import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { mockApi, signInForTest } from '../../test-helpers/capability-api';
import { csvValue } from './velocity-report';
import './velocity-report';

describe('Velocity', () => {
  it('quotes CSV fields and prevents formulas', () => {
    expect(csvValue('  =1,"x"')).to.equal('"\'  =1,""x"""');
  });
  it('keeps person grouping off and distinguishes missing data from zero', async () => {
    signInForTest();
    const api = mockApi({
      routes: [
        {
          path: '/api/v1/delivery-reports/velocity',
          body: {
            owner: false,
            people: false,
            warnings: ['No synced issues'],
            groups: [],
          },
        },
      ],
    });
    try {
      const el = await fixture(html`<velocity-report></velocity-report>`);
      await waitUntil(() =>
        el.shadowRoot?.textContent?.includes('No synced issues')
      );
      expect(el.shadowRoot!.querySelector('option[value=person]')).to.be.null;
      expect(el.shadowRoot!.querySelector('input[type=checkbox]')).to.be.null;
    } finally {
      api.restore();
    }
  });
  for (const failed of [false, true]) {
    it(`shows activity before CI and preserves it on ${failed ? 'failure' : 'success'}`, async () => {
      signInForTest();
      const week = {
        from: '2026-03-09',
        opened: ['one'],
        closed: [],
        open: ['one'],
        merged: [],
        unlinked: [],
        times: Object.fromEntries(
          ['total', 'start', 'development', 'review'].map((key) => [
            key,
            { n: 0, median: null, rows: [] },
          ])
        ),
      };
      const report = {
        end: '2026-03-16',
        ci_available: true,
        has_issues: true,
        has_forge: true,
        warnings: [],
        groups: [{ name: 'Whole codebase', issues: {}, weeks: [week] }],
      };
      const api = mockApi({
        routes: [{ path: '/api/v1/delivery-reports/velocity', body: report }],
      });
      let finish!: (response: Response) => void;
      api.stub.onSecondCall().returns(
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
      );
      try {
        const el = await fixture(html`<velocity-report></velocity-report>`);
        const text = () => el.shadowRoot!.textContent!;
        await waitUntil(() => text().includes('Loading CI'));
        expect(text()).to.include('Issues opened').and.include('Merged PRs');
        expect(String(api.stub.firstCall.args[0])).to.include(
          'section=activity'
        );
        const url = String(api.stub.secondCall.args[0]);
        expect(url).to.include('section=ci').and.include('week_end=2026-03-16');
        const ci = {
          runs: 2,
          covered: 1,
          decided: 2,
          success_rate: 0.5,
          rows: [],
          flaky: [],
          jobs: 1,
        };
        finish(
          Response.json(
            {
              has_ci: true,
              warnings: ['Partial coverage'],
              groups: [
                { name: 'Whole codebase', weeks: [{ from: week.from, ci }] },
              ],
            },
            { status: failed ? 500 : 200 }
          )
        );
        await waitUntil(() => !text().includes('Loading CI'));
        expect(text()).to.include('Issues opened').and.include('Merged PRs');
        if (failed) expect(text()).to.include('CI is unavailable');
        else
          expect(text())
            .to.include('Partial coverage')
            .and.include('50.0%')
            .and.include('1 of 2 runs');
      } finally {
        api.restore();
      }
    });
  }
});
