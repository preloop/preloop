import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';
import { type CodePreset } from '../api';
import './code-rule-presets';
import { type CodeRulePresets } from './code-rule-presets';

describe('execute tool rule presets', () => {
  it('displays the evaluated examples and saves the ordered rules together', async () => {
    localStorage.setItem('accessToken', 'example');
    const request = sinon
      .stub(window, 'fetch')
      .resolves(new Response(JSON.stringify({ results: [] }), { status: 200 }));
    try {
      const preset: CodePreset = {
        tool: 'execute',
        name: 'Reads run, writes need approval',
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
      expect(el.shadowRoot!.textContent).to.contain(
        'Anything Preloop cannot read for certain is treated as a write.'
      );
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
