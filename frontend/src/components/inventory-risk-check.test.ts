import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './inventory-risk-check';
import type { InventoryRiskCheck } from './inventory-risk-check';
import type { InventoryPlan } from '../extension-risk-api';

const hash = 'sha256:' + 'a'.repeat(64);
const key = {
  extension_kind: 'skill',
  content_hash: hash,
  baseline_hash: null,
};
const check = {
  status: 'unchecked' as const,
  model: null,
  risk: null,
  coverage: null,
  clear: false,
  failure: null,
  checked_at: null,
  categories: [],
};
const plan: InventoryPlan = {
  entries: [
    {
      ...key,
      agent_kind: 'codex',
      extension_id: 'notes',
      check,
      problem: null,
    },
  ],
  items: [key],
  model_id: null,
  problem: null,
  input_tokens: 1000,
  output_tokens: 250,
  models: [
    {
      id: 'one',
      name: 'Example',
      provider_name: 'Provider',
      included_model: true,
      cost_usd: 0.012,
      confirmation: 'estimate',
    },
  ],
};

describe('inventory risk check', () => {
  it('distinguishes built-in plugins from missing CLI hashes', async () => {
    const entries = ['builtin_plugin', 'ok'].map((problem, i) => ({
      ...plan.entries[0],
      extension_id: i ? 'external' : 'example@builtin',
      extension_kind: 'plugin',
      content_hash: null,
      problem,
    }));
    const el = await fixture<InventoryRiskCheck>(
      html`<inventory-risk-check
        .preview=${async () => ({ ...plan, items: [], entries })}
      ></inventory-risk-check>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[data-open]')!.click();
    await waitUntil(() => root.querySelectorAll('li').length === 2);
    const [builtin, external] = root.querySelectorAll('li');
    expect(builtin.textContent).to.contain(
      'built into the agent and has no files to check'
    );
    expect(builtin.textContent).not.to.contain('Update the CLI');
    expect(external.textContent).to.contain('No hash reported. Update the CLI');
  });
  it('offers hosted estimates without a default and waits for confirmation', async () => {
    let calls = 0;
    const el = await fixture<InventoryRiskCheck>(
      html`<inventory-risk-check
        .preview=${async () => plan}
        .start=${async (body: unknown) => {
          calls++;
          expect(body).to.deep.equal({
            model_id: 'one',
            inventory: true,
            items: plan.items,
            confirmation: 'estimate',
          });
        }}
      ></inventory-risk-check>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[data-open]')!.click();
    await waitUntil(() => !!root.querySelector('[data-confirm]'));
    expect(calls).to.equal(0);
    expect(root.textContent).to.contain('Provider');
    expect(root.textContent).to.contain('plan');
    expect(root.textContent).to.contain('$0.01');
    root.querySelector<HTMLElement>('[data-confirm]')!.click();
    await waitUntil(() => calls === 1);
  });
  it('lists Preloop’s own hooks last, apart from risks and gaps', async () => {
    const hook = { ...plan.entries[0], extension_kind: 'hook' };
    const el = await fixture<InventoryRiskCheck>(
      html`<inventory-risk-check
        .preview=${async () => ({
          ...plan,
          items: [],
          entries: [
            {
              ...hook,
              extension_id: 'A-PermissionRequest',
              check: { ...check, own: true },
            },
            { ...hook, extension_id: 'PreToolUse' },
          ],
        })}
      ></inventory-risk-check>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[data-open]')!.click();
    await waitUntil(() => root.querySelectorAll('li').length === 2);
    const own = root.querySelectorAll('li')[1];
    expect(own.textContent).to.contain('PermissionRequest');
    expect(own.textContent).to.contain('Preloop’s own hook');
    expect(own.textContent).not.to.match(/Not checked|Partly|Look closer|safe/);
    expect(own.querySelector('button')).to.equal(null);
    const filters = [...root.querySelectorAll('.filters button')].map((b) =>
      b.textContent!.trim()
    );
    expect(filters).to.deep.equal([
      'All 2',
      'Not checked 1',
      'Preloop’s own hooks 1',
    ]);
  });
  it('puts findings first and distinguishes gaps and complete results', async () => {
    const entries = Array.from({ length: 300 }, (_, i) => ({
      ...plan.entries[0],
      extension_id: 'notes-' + i,
      check: {
        ...check,
        status: 'done' as const,
        model: 'Example',
        risk: 'none' as const,
        clear: true,
        coverage: 'full' as const,
      },
    }));
    const el = await fixture<InventoryRiskCheck>(
      html`<inventory-risk-check
        .preview=${async () => ({
          ...plan,
          items: [],
          entries: [
            ...entries,
            { ...plan.entries[0], problem: 'outside_root' },
            {
              ...plan.entries[0],
              check: {
                ...check,
                status: 'done',
                coverage: 'partial',
                risk: 'none',
              },
            },
            {
              ...plan.entries[0],
              check: {
                ...check,
                status: 'done',
                coverage: 'full',
                risk: 'high',
              },
            },
          ],
        })}
      ></inventory-risk-check>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[data-open]')!.click();
    await waitUntil(() => !!root.querySelector('li'));
    expect(root.querySelector('li')!.textContent).to.contain('High risk');
    expect(root.textContent).to.contain('No risk found by Example');
    expect(root.textContent).to.contain('Partly checked');
    expect(root.textContent).to.contain('Not checked');
    expect(root.textContent).to.contain('Relink');
    expect(root.textContent).not.to.match(/\bsafe\b/i);
  });
});
