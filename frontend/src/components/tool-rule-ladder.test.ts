import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { Router } from '../router';
import './tool-rule-ladder';
import type { ToolRuleLadder } from './tool-rule-ladder';

const tool = {
  name: 'issue_refund',
  source: 'mcp',
  source_id: 'payments',
  is_enabled: true,
  access_rules: [
    {
      id: 'second',
      priority: 2,
      condition_expression: 'args.amount > 50',
      action: 'require_approval',
      is_enabled: true,
    },
    {
      id: 'first',
      priority: 1,
      condition_expression: 'args.currency != "USD"',
      action: 'deny',
      is_enabled: true,
    },
  ],
};
describe('Decision ladder', () => {
  for (const modern of [false, true]) {
    for (const kind of ['member', 'client', 'agent']) {
      it(`lists, edits and removes a ${kind} rule (new console ${modern})`, async () => {
        setNewConsoleForTest(modern);
        const go = sinon.stub(Router, 'go').returns(false);
        try {
          const rule = {
            ...tool.access_rules[0],
            id: 'scoped',
            caller: { kind, id: 'one', label: 'Selected caller' },
          };
          const element = await fixture<ToolRuleLadder>(
            html`<tool-rule-ladder
              .tool=${{ ...tool, caller_rules: [rule] }}
            ></tool-rule-ladder>`
          );
          const root = element.shadowRoot!;
          const row = root.querySelector('[data-rule]')!;
          expect(row.textContent).to.contain('Only Selected caller');
          expect(row.querySelector('.grip')).to.equal(null);
          row.querySelector<HTMLButtonElement>('.line')!.click();
          await waitUntil(() => go.called);
          expect(String(go.firstCall.args[0])).to.include('rule=scoped');
          const remove = sinon.spy();
          element.addEventListener('delete-rule', remove);
          row
            .querySelector<HTMLButtonElement>('[aria-label^="Delete rule"]')!
            .click();
          if (modern) {
            await waitUntil(() => go.calledTwice);
            expect(String(go.lastCall.args[0])).to.include('operation=delete');
            expect(String(go.lastCall.args[0])).to.include('rule=scoped');
          } else expect(remove.firstCall.args[0].detail.rule).to.equal(rule);
          expect(root.querySelectorAll('.grip')).to.have.length(2);
        } finally {
          go.restore();
          resetConsolePreferencesForTest();
        }
      });
    }
  }

  it('opens the selected rule at When, with the original tool', async () => {
    const element = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder
        .tool=${tool}
        mcpDefault="deny"
      ></tool-rule-ladder>`
    );
    const go = sinon.stub(Router, 'go').returns(false);
    try {
      const first =
        element.shadowRoot!.querySelector<HTMLButtonElement>('.line')!;
      expect(first.textContent).to.contain('If currency is not USD');
      first.click();
      await waitUntil(() => go.called);
      const params = new URL(String(go.firstCall.args[0]), location.origin)
        .searchParams;
      expect(params.get('rule')).to.equal('first');
      expect(params.get('tool')).to.equal(tool.name);
      expect(params.get('step')).to.equal('when');
    } finally {
      go.restore();
    }
  });
  it('sends one complete permutation on Alt+Down and rolls back a conflict', async () => {
    const element = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder .tool=${tool}></tool-rule-ladder>`
    );
    const root = element.shadowRoot!;
    let order: string[] = [];
    element.addEventListener('reorder-rules', (event: Event) => {
      const { ordered, reject } = (event as CustomEvent).detail;
      order = ordered;
      reject(new Error('Stale order'));
    });
    root.querySelector('.grip')!.dispatchEvent(
      new KeyboardEvent('keydown', {
        bubbles: true,
        key: 'ArrowDown',
        altKey: true,
      })
    );
    await waitUntil(() => root.textContent!.includes('Stale order'));
    expect(order).to.deep.equal(['second', 'first']);
    expect(root.querySelector('li')!.dataset.rule).to.equal('first');
    expect(root.activeElement).to.equal(root.querySelector('.grip'));
  });
});
