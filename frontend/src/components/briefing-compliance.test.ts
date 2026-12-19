import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import type { BriefingSection, ComplianceItem } from '../console-briefing-api';
import { checkTarget, type BriefingCompliance } from './briefing-compliance';
import './briefing-compliance';

const at = '2026-12-16T00:00:00Z';

function read(
  items: ComplianceItem[],
  partial = false
): BriefingSection<{ partial: boolean; checked: string[] }, ComplianceItem> {
  return {
    section: 'compliance',
    scope: 's'.repeat(64),
    range: '7d',
    since: at,
    until: '2026-12-17T00:00:00Z',
    prior_since: at,
    prior_until: at,
    as_of: at,
    buckets: [],
    visible: true,
    unit: 'checks',
    headline: items.filter((i) => (i.value ?? 0) > 0).length,
    prior: null,
    coverage: {},
    details: {
      partial,
      checked: items.filter((i) => i.state === 'measured').map((i) => i.id),
    },
    items,
    next_cursor: null,
  };
}

const check = (
  id: string,
  value: number | null,
  state = 'measured',
  scope: 'now' | 'period' = 'now'
): ComplianceItem => ({
  id,
  scope,
  value,
  state,
  target: {
    'not-onboarded': 'agents',
    'outside-runner': 'runners',
    'unapproved-extensions': 'extensions',
    'over-hard-budget': 'budgets',
    'over-soft-budget': 'budgets',
    redactions: 'redaction_applied',
    'policy-blocks': 'policy_deny',
  }[id]!,
});

describe('Home Compliance body', () => {
  it('lists each of the seven checks with its words and remediation', async () => {
    const el = await fixture<BriefingCompliance>(
      html`<briefing-compliance
        can-manage-budgets
        .data=${read([
          check('not-onboarded', 2),
          check('outside-runner', 1),
          check('unapproved-extensions', 3),
          check('over-hard-budget', 1),
          check('over-soft-budget', 2),
          check('redactions', 4, 'measured', 'period'),
          check('policy-blocks', 1, 'measured', 'period'),
        ])}
      ></briefing-compliance>`
    );
    const root = el.shadowRoot!;
    const line = (id: string) =>
      root
        .querySelector(`[data-check="${id}"]`)!
        .textContent!.replace(/\s+/g, ' ');
    expect(line('not-onboarded')).to.contain(
      '2 discovered agents not onboarded'
    );
    expect(line('outside-runner')).to.contain(
      '1 agent outside a required runner'
    );
    expect(line('unapproved-extensions')).to.contain(
      '3 unapproved extensions loaded'
    );
    expect(line('over-hard-budget')).to.contain('1 agent over hard budget');
    expect(line('over-soft-budget')).to.contain('2 agents over soft budget');
    expect(line('redactions')).to.contain('4 records redacted');
    expect(line('policy-blocks')).to.contain('1 policy block');
    expect(
      [...root.querySelectorAll('h3')].map((h) => h.textContent)
    ).to.deep.equal(['Now', 'In 7d']);
    expect(
      root.querySelector('[data-check="policy-blocks"] a')!.getAttribute('href')
    ).to.contain('event_type=policy_deny');
    expect(root.querySelectorAll('button.link')).to.have.length(1);
    const configure = root.querySelector<HTMLButtonElement>(
      '[data-check="over-hard-budget"] button'
    )!;
    setTimeout(() => configure.click());
    await oneEvent(el, 'configure-limits');
  });

  it('names clean checks once and gives them no rows', async () => {
    const el = await fixture<BriefingCompliance>(
      html`<briefing-compliance
        .data=${read([
          check('not-onboarded', 0),
          check('unapproved-extensions', 0),
          check('redactions', 0, 'measured', 'period'),
        ])}
      ></briefing-compliance>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelectorAll('[data-check]')).to.have.length(0);
    expect(
      [...root.querySelectorAll('[data-clear]')].map((p) =>
        p.textContent!.replace(/\s+/g, ' ').trim()
      )
    ).to.deep.equal([
      'Clear: agent onboarding, extensions.',
      'Clear: redactions.',
    ]);
    expect(
      root.querySelector('a[href="/console/reports/compliance?inventory=1"]')
    ).to.exist;
  });

  it('keeps unmeasured, unavailable, partial and unconfigured checks out of the clean list', async () => {
    const el = await fixture<BriefingCompliance>(
      html`<briefing-compliance
        .data=${read(
          [
            check('outside-runner', null, 'not_configured'),
            check('unapproved-extensions', 2, 'partial'),
            check('over-hard-budget', null, 'unavailable'),
            check('not-onboarded', null, 'unmeasured'),
          ],
          true
        )}
      ></briefing-compliance>`
    );
    const root = el.shadowRoot!;
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Required runners: Not configured');
    expect(text).to.contain('At least 2 unapproved extensions loaded');
    expect(text).to.contain('Hard budgets: Could not check');
    expect(text).to.contain('Agent onboarding: Not measured yet');
    expect(root.querySelector('[data-clear]')).to.equal(null);
    expect(text).to.contain('not counted as clean');
    // Without manage_budgets a budget check never offers the dialog.
    expect(
      root.querySelector('[data-check="over-hard-budget"] button')
    ).to.equal(null);
  });

  it('names partial checks and keeps one action when only the soft limit needs it', async () => {
    const el = await fixture<BriefingCompliance>(
      html`<briefing-compliance
        can-manage-budgets
        .data=${read(
          [
            check('over-hard-budget', 0),
            check('over-soft-budget', null, 'not_configured'),
            check('unapproved-extensions', null, 'partial'),
          ],
          true
        )}
      ></briefing-compliance>`
    );
    const root = el.shadowRoot!;
    expect(root.textContent).to.include('Soft budgets: Not configured');
    expect(root.textContent).to.include('Extensions: Partly measured');
    expect(root.querySelector('[data-check=over-soft-budget] button')).to.exist;
  });

  it('maps every target to a permitted destination', () => {
    const r = { since: at, until: '2026-12-17T00:00:00Z' };
    expect(checkTarget(check('not-onboarded', 1), r).href).to.equal(
      '/console/agents#not-yet-governed'
    );
    expect(checkTarget(check('outside-runner', 1), r).href).to.equal(
      '/console/flows/runners'
    );
    expect(checkTarget(check('over-soft-budget', 1), r).action).to.equal(
      'configure-limits'
    );
    expect(checkTarget(check('redactions', 1), r).href).to.contain(
      'event_type=redaction_applied'
    );
  });
});
