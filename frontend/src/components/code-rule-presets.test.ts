import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';
import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';
import { type CodePreset } from '../api';
import './code-rule-presets';
import { type CodeRulePresets } from './code-rule-presets';

describe('execute tool rule presets', () => {
  it('explains how the two SQL presets treat custom functions', async () => {
    const presets: CodePreset[] = ['sql.read_only', 'sql.strict_read_only'].map(
      (expression) => ({
        name: expression,
        tool: 'execute_sql',
        rules: [
          {
            id: 'read',
            tool: 'execute_sql',
            expression,
            action: 'allow',
            sentence: '',
            ticked: true,
          },
        ],
        checks: [],
      })
    );
    const el = await fixture<CodeRulePresets>(
      html`<code-rule-presets .presets=${presets}></code-rule-presets>`
    );
    const content = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(content).to.contain('user-defined functions');
    expect(content).to.contain('known-pure list');
    expect(content).not.to.contain('JavaScript');
    expect(el.shadowRoot!.querySelectorAll('sl-button')).to.have.length(2);
  });

  it('confirms the exact every-call rule before retrying Add', async () => {
    localStorage.setItem('accessToken', 'example');
    const blockers = { execute: [{ id: 'old', action: 'require_approval' }] };
    const request = sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (!init?.body) return new Response(null, { status: 404 });
      const body = JSON.parse(String(init.body));
      return body.remove_every_call
        ? Response.json({ results: body.rules })
        : Response.json(
            { detail: { remove_every_call: blockers } },
            { status: 409 }
          );
    });
    try {
      const presets: CodePreset[] = ['execute', 'run_script'].map((tool) => ({
        tool,
        name: 'Inspect scripts on this tool',
        checks: [],
        rules: ['code.writes', 'code.read_only'].map((expression, i) => ({
          tool,
          expression,
          action: i ? 'allow' : 'require_approval',
          id: String(i),
          sentence: '',
          ticked: true,
        })),
      }));
      const node = await fixture<CodeRulePresets>(
        html`<code-rule-presets
          serverId="demo"
          .presets=${presets}
        ></code-rule-presets>`
      );
      expect(
        [...node.shadowRoot!.querySelectorAll('h3')].map((h) =>
          h.textContent!.trim().replace(/\s+/g, ' ')
        )
      ).to.deep.equal([
        'Script inspection presets · execute',
        'Script inspection presets · run_script',
      ]);
      const saved = oneEvent(node, 'code-rules-added');
      node.shadowRoot!.querySelector('sl-button')!.click();
      const confirmation = await answerConfirmDialog(true);
      expect(confirmation).to.include('matches every call');
      expect(confirmation).to.include('execute · Require approval');
      await saved;
      const saves = request
        .getCalls()
        .filter((call) =>
          String(call.args[0]).endsWith('/rule-suggestions/save')
        );
      expect(saves).to.have.length(2);
      expect(JSON.parse(String(saves[1].args[1]?.body))).to.deep.equal({
        rules: presets[0].rules,
        remove_every_call: blockers,
      });
    } finally {
      request.restore();
      resetConfirmDialogForTests();
      localStorage.removeItem('accessToken');
    }
  });

  it('displays the evaluated examples and saves the ordered rules together', async () => {
    localStorage.setItem('accessToken', 'example');
    const request = sinon
      .stub(window, 'fetch')
      .resolves(new Response(JSON.stringify({ results: [] }), { status: 200 }));
    try {
      const preset: CodePreset = {
        tool: 'execute',
        name: 'Inspect scripts on this tool',
        rules: [
          { action: 'require_approval', expression: 'code.writes' },
          { action: 'allow', expression: 'code.read_only' },
        ].map((rule, index) => ({
          ...rule,
          action: rule.action as 'allow' | 'require_approval',
          tool: 'execute',
          sentence: '',
          id: String(index),
          ticked: true,
          enable_fetch_inspection: true,
        })),
        checks: [
          {
            tool: 'execute',
            label: 'Indirect call',
            matches: [{ rule: '0', action: 'require_approval' }],
          },
        ],
      };
      const el = await fixture<CodeRulePresets>(
        html`<code-rule-presets
          serverId="demo"
          .presets=${[preset]}
        ></code-rule-presets>`
      );
      const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('262,144 characters');
      expect(text).to.match(
        /Write or unreadable script.*Needs approval.*code.writes/
      );
      expect(text).to.match(/Read-only script.*Runs.*code.read_only/);
      expect(el.shadowRoot!.querySelector('details')!.textContent).to.contain(
        'Needs approval'
      );
      const saved = oneEvent(el, 'code-rules-added');
      el.shadowRoot!.querySelector('sl-button')!.click();
      await saved;
      expect(
        JSON.parse(String(request.firstCall.args[1]?.body)).rules
      ).to.deep.equal(preset.rules);
    } finally {
      request.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
