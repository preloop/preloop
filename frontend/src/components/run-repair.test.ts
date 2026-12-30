import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import './run-repair';
import { branchFor, type RunRepair } from './run-repair';

/**
 * Fix and run again. The server is stubbed with synthetic receipts; the
 * tests check that nothing is written before the review step, that one
 * confirmed plan keeps one request id, and that a lost response is reconciled
 * before another submit.
 */
describe('Fix and run again', () => {
  const plan = (overrides: Record<string, unknown> = {}) => ({
    execution_id: 'run',
    flow_id: 'flow',
    flow_name: 'PR reviewer',
    revision: 4,
    plan_digest: 'a'.repeat(64),
    cause: { category: 'model_error', message: 'The reply was empty.' },
    changes: [],
    trigger: { source: 'github', event_type: 'pull_request_opened' },
    estimated_cost: 0.04,
    cost_basis: 'Average of 9 earlier runs of this flow',
    effects: [
      'This change affects future reviews. Running again uses the original event and can post another comment.',
    ],
    can_save: true,
    can_retry: true,
    blockers: [],
    previous: [],
    ...overrides,
  });
  const started = {
    request_id: 'x',
    execution_id: 'run',
    flow_id: 'flow',
    state: 'started',
    revision_before: 4,
    revision_after: 5,
    changed_fields: ['prompt_template'],
    child_execution_id: 'child',
    save_audit_id: 'a1',
    retry_audit_id: 'a2',
    error: null,
    created_at: null,
  };
  let posts: { path: string; body: Record<string, any> }[];
  let reply: Record<string, () => Response | Promise<Response>>;

  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    invalidateUserProfileCache();
    posts = [];
    reply = {
      'flows/flow': () =>
        json({ id: 'flow', prompt_template: 'Review it', ai_model_id: 'm1' }),
      'ai-models': () =>
        json([
          { id: 'm1', name: 'One', provider_name: 'openai' },
          { id: 'm2', name: 'Two', provider_name: 'openai' },
        ]),
      'flows/executions/run/repair-preview': () => {
        const body = posts.at(-1)!.body;
        const changes = Object.entries(body.changes || {}).map(
          ([field, after]) => ({
            field,
            label: field === 'prompt_template' ? 'Prompt' : 'Model',
            before: 'Review it',
            after,
          })
        );
        return json(
          plan({
            changes,
            plan_digest: (changes.length ? 'b' : 'a').repeat(64),
          })
        );
      },
      'flows/executions/run/repair': () => json(started),
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input).split('/api/v1/').pop()!.split('?')[0]!;
      if (init?.method === 'POST')
        posts.push({ path, body: JSON.parse(String(init.body || '{}')) });
      const handler =
        reply[path] ??
        (path.startsWith('flows/executions/run/repairs/')
          ? reply['reconcile']
          : undefined);
      if (!handler) return json({});
      const response = await handler();
      if (
        response.ok &&
        (path.endsWith('/repair') || path.includes('/repairs/'))
      ) {
        const receipt = await response.json();
        if (receipt.request_id === 'x')
          receipt.request_id = applies().at(-1)?.body.request_id;
        return json(receipt);
      }
      return response;
    });
  });

  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
  });

  async function open(props: Partial<RunRepair> = {}) {
    const el = await fixture<RunRepair>(
      html`<run-repair
        .executionId=${'run'}
        .flowId=${'flow'}
        .errorLine=${'The tracker refused the post.'}
        .canEditFlows=${true}
        .signinHref=${'/console/trackers?dialog=connect&returnTo=%2Fconsole%2Fruns%2Frun%3Fstep%3Drepair'}
        .ruleHref=${'/console/rules'}
        .flowEditHref=${'/console/flows/flow?edit=true'}
      ></run-repair>`
    );
    Object.assign(el, props);
    el.open = true;
    await el.updateComplete;
    return el;
  }
  const root = (el: RunRepair) => el.shadowRoot!;
  const button = (el: RunRepair, text: string) =>
    Array.from(root(el).querySelectorAll<HTMLElement>('sl-button')).find(
      (b) => b.textContent?.trim() === text
    );
  async function click(el: RunRepair, text: string) {
    if (text === 'Continue')
      await waitUntil(() => !button(el, text)?.hasAttribute('loading'));
    const target = button(el, text);
    expect(target, text).to.exist;
    target!.click();
    await el.updateComplete;
  }
  async function choose(el: RunRepair, label: string) {
    const input = Array.from(root(el).querySelectorAll('label.choice'))
      .find((l) => l.textContent?.includes(label))!
      .querySelector('input')!;
    input.click();
    await el.updateComplete;
  }
  async function toReview(el: RunRepair, prompt?: string) {
    await click(el, 'Continue');
    if (prompt !== undefined) {
      await waitUntil(() => root(el).querySelector('textarea'));
      const area = root(el).querySelector('textarea')!;
      area.value = prompt;
      area.dispatchEvent(new Event('input'));
      await el.updateComplete;
    }
    const next = prompt !== undefined ? 'Check change' : 'Recheck';
    await waitUntil(() => !button(el, next)?.hasAttribute('disabled'));
    await click(el, next);
    await waitUntil(() => root(el).textContent!.includes('Step 3 of 4'));
  }
  async function confirm(el: RunRepair) {
    const box = root(el).querySelector('sl-checkbox') as HTMLInputElement;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
  }
  const applies = () => posts.filter((p) => p.path.endsWith('/repair'));

  it('starts on the cause with one primary and writes nothing before review', async () => {
    const el = await open();
    expect(root(el).textContent).to.include('Step 1 of 4');
    expect(root(el).textContent).to.include('The tracker refused the post.');
    expect(
      root(el).querySelectorAll('sl-button[variant=primary]')
    ).to.have.length(1);
    await choose(el, 'Prompt or model');
    await toReview(el, 'Review it carefully');
    expect(applies()).to.be.empty;
    expect(root(el).querySelector('pre')!.textContent).to.equal('Review it');
  });

  it('shows estimates only while the case grants cost access', async () => {
    const el = await open({ canViewCost: true });
    await choose(el, 'Already fixed elsewhere');
    await toReview(el);
    expect(root(el).textContent).to.include('$0.04');
    el.canViewCost = false;
    await el.updateComplete;
    expect(root(el).textContent).not.to.include('$0.04');
    expect(root(el).textContent).not.to.include('Average of 9');
    expect(root(el).textContent).to.include('Original event');
    expect(applies()).to.be.empty;
  });

  it('saves the change and opens the linked new case', async () => {
    const el = await open();
    const applied = sinon.spy();
    el.addEventListener('repair-applied', applied);
    await choose(el, 'Prompt or model');
    await toReview(el, 'Review it carefully');
    expect(
      button(el, 'Save change and run again')!.hasAttribute('disabled')
    ).to.equal(true);
    await confirm(el);
    await click(el, 'Save change and run again');
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    expect(applies()).to.have.length(1);
    expect(applies()[0]!.body).to.deep.include({
      plan_digest: 'b'.repeat(64),
      revision: 4,
      changes: { prompt_template: 'Review it carefully' },
    });
    expect(root(el).textContent).to.include('revision 5');
    expect(button(el, 'Open new case')!.getAttribute('href')).to.include(
      '/console/runs/child'
    );
    expect(applied.calledOnce).to.equal(true);
  });

  it('asks to compare again on a stale revision and keeps the draft', async () => {
    reply['flows/executions/run/repair'] = () =>
      json({ detail: 'This changed since you opened it. Compare again.' }, 412);
    const el = await open();
    await choose(el, 'Prompt or model');
    await toReview(el, 'Edited');
    await confirm(el);
    await click(el, 'Save change and run again');
    await waitUntil(() => !!button(el, 'Compare again'));
    expect(root(el).textContent).to.include('Compare again.');
    reply['flows/executions/run/repair'] = () => json(started);
    await click(el, 'Compare again');
    await waitUntil(
      () =>
        !!button(el, 'Save change and run again') &&
        !button(el, 'Save change and run again')!.hasAttribute('loading')
    );
    expect(
      (root(el).querySelector('sl-checkbox') as HTMLInputElement).checked
    ).to.equal(false);
    await click(el, 'Back');
    expect(root(el).querySelector('textarea')!.value).to.equal('Edited');
  });

  it('reconciles a lost response by request id and starts one child', async () => {
    reply['flows/executions/run/repair'] = () => {
      throw new TypeError('Failed to fetch');
    };
    reply['reconcile'] = () => json(started);
    const el = await open();
    await choose(el, 'Already fixed elsewhere');
    await toReview(el);
    await confirm(el);
    await click(el, 'Run again');
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    expect(applies()).to.have.length(1);
    expect(button(el, 'Open new case')).to.exist;
  });

  it('resubmits a lost request with the same id when the server never saw it', async () => {
    reply['flows/executions/run/repair'] = () => {
      throw new TypeError('Failed to fetch');
    };
    reply['reconcile'] = () => json({ detail: 'Repair not found' }, 404);
    const el = await open();
    await choose(el, 'Already fixed elsewhere');
    await toReview(el);
    await confirm(el);
    await click(el, 'Run again');
    await waitUntil(() => root(el).textContent!.includes('No receipt yet'));
    reply['flows/executions/run/repair'] = () => json(started);
    await click(el, 'Run again');
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    expect(applies()).to.have.length(2);
    expect(applies()[0]!.body.request_id).to.equal(
      applies()[1]!.body.request_id
    );
  });

  it('ignores a double click on the confirmed plan', async () => {
    let release!: () => void;
    reply['flows/executions/run/repair'] = () =>
      new Promise<Response>((resolve) => {
        release = () => resolve(json(started));
      });
    const el = await open();
    await choose(el, 'Already fixed elsewhere');
    await toReview(el);
    await confirm(el);
    button(el, 'Run again')!.click();
    button(el, 'Run again')!.click();
    await waitUntil(() => typeof release === 'function');
    release();
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    expect(applies()).to.have.length(1);
  });

  it('offers retry of this run only after a saved change did not start', async () => {
    reply['flows/executions/run/repair'] = () =>
      json({
        ...started,
        state: 'retry_failed',
        child_execution_id: null,
        error: 'Change saved. Run did not start. Concurrency limit reached',
      });
    const el = await open();
    await choose(el, 'Prompt or model');
    await toReview(el, 'Edited');
    await confirm(el);
    await click(el, 'Save change and run again');
    await waitUntil(() =>
      root(el).textContent!.includes(
        'Change saved. Run did not start. Retry this run only.'
      )
    );
    await click(el, 'Retry this run only');
    await waitUntil(() => !!button(el, 'Run again'));
    const previews = posts.filter((p) => p.path.endsWith('repair-preview'));
    expect(previews.at(-1)!.body.changes).to.deep.equal({});
  });

  it('keeps the owner link and Recheck without edit access', async () => {
    const el = await open({ canEditFlows: false });
    await choose(el, 'Prompt or model');
    await click(el, 'Continue');
    expect(root(el).querySelector('textarea')).to.be.null;
    expect(root(el).querySelector('a[href="/console/flows/flow?edit=true"]')).to
      .exist;
    await click(el, 'Recheck');
    await waitUntil(() => root(el).textContent!.includes('Step 3 of 4'));
    expect(posts.at(-1)!.body.changes).to.deep.equal({});
  });

  it('sends sign-in repairs to the owning dialog with a return marker', async () => {
    const el = await open({
      failureCategory: 'tracker_auth',
    } as Partial<RunRepair>);
    el.open = false;
    await el.updateComplete;
    el.open = true;
    await el.updateComplete;
    await click(el, 'Continue');
    const link = root(el).querySelector<HTMLAnchorElement>(
      'a[href*="dialog=connect"]'
    )!;
    expect(decodeURIComponent(link.getAttribute('href')!)).to.include(
      'step=repair'
    );
  });

  it('blocks a retry the server refuses and names the reason', async () => {
    reply['flows/executions/run/repair-preview'] = () =>
      json(
        plan({
          can_retry: false,
          blockers: ['Runs are halted for this account.'],
        })
      );
    const el = await open();
    await waitUntil(() => root(el).textContent?.includes('Runs are halted'));
    expect(root(el).textContent).to.include('Step 1');
    expect(root(el).querySelector('sl-checkbox')).to.be.null;
    expect(button(el, 'Continue')?.hasAttribute('disabled')).to.equal(true);
  });

  it('can drop a blocked edit and review an unchanged retry', async () => {
    const el = await open();
    await choose(el, 'Prompt or model');
    reply['flows/executions/run/repair-preview'] = () =>
      json(
        Object.keys(posts.at(-1)!.body.changes).length
          ? plan({
              can_retry: false,
              blockers: ['Repository missing.'],
              changes: [
                {
                  field: 'prompt_template',
                  label: 'Prompt',
                  before: 'Review it',
                  after: 'Edited',
                },
              ],
            })
          : plan()
      );
    await toReview(el, 'Edited');
    await click(el, 'Run without this change');
    await waitUntil(() => !!root(el).querySelector('sl-checkbox'));
    expect(posts.at(-1)!.body).to.deep.equal({
      check: 'external',
      changes: {},
    });
    expect(applies()).to.be.empty;
  });

  it('binds the selected check and displays the reviewed destination and revision', async () => {
    reply['flows/executions/run/repair-preview'] = () =>
      json(
        plan({
          target: {
            repository: 'example/api',
            number: '7',
            head: 'abcdef',
            branch: 'main',
          },
          preview: {
            sentence: 'Check {flow} on {run}.',
            what_this_allows: false,
          },
        })
      );
    const el = await open({ canEditRules: false });
    await choose(el, 'A rule');
    await toReview(el);
    expect(posts.at(-1)!.body.check).to.equal('rule');
    expect(root(el).textContent).to.include('Check PR reviewer on this run.');
    expect(root(el).textContent).to.include('example/api #7');
    expect(root(el).textContent).to.include('abcdef');
    await confirm(el);
    await click(el, 'Run again');
    await waitUntil(() => !!button(el, 'Open new case'));
    expect(applies()[0]!.body.check).to.equal('rule');
  });

  it('discards a late check when the case changes', async () => {
    const el = await open();
    let finish!: () => void;
    reply['flows/executions/run/repair-preview'] = () =>
      new Promise((resolve) => {
        finish = () => resolve(json(plan()));
      });
    await choose(el, 'Tracker sign-in');
    await click(el, 'Continue');
    await click(el, 'Recheck');
    await waitUntil(() => !!finish);
    expect(posts.at(-1)!.body.check).to.equal('signin');
    el.executionId = 'different';
    await el.updateComplete;
    finish();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(root(el).textContent).to.include('Step 1 of 4');
    expect(root(el).querySelector('sl-checkbox')).to.be.null;
    expect(applies()).to.be.empty;
  });

  it('withdraws a reviewed change when access is revoked during apply', async () => {
    reply['flows/executions/run/repair'] = () =>
      json({ detail: 'Revoked' }, 403);
    const el = await open();
    await choose(el, 'Prompt or model');
    await toReview(el, 'Edited');
    await confirm(el);
    await click(el, 'Save change and run again');
    await waitUntil(() =>
      root(el).textContent!.includes('outside your access')
    );
    expect(root(el).textContent).not.to.include('Edited');
    expect(root(el).querySelector('sl-checkbox')).to.be.null;
    expect(applies()).to.have.length(1);
  });

  it('reads back the same pending save through a late response without another POST', async () => {
    reply['flows/executions/run/repair'] = () => json({}, 504);
    reply.reconcile = () =>
      json({ ...started, state: 'saved', child_execution_id: null });
    const el = await open();
    await choose(el, 'Prompt or model');
    await toReview(el, 'Edited');
    await confirm(el);
    await click(el, 'Save change and run again');
    await waitUntil(() => !!button(el, 'Check receipt'));
    expect(root(el).textContent).to.include('Change saved as revision 5');
    expect(button(el, 'Retry this run only')).to.be.undefined;
    reply.reconcile = () => json({ ...started, request_id: 'other' });
    await click(el, 'Check receipt');
    await waitUntil(() => root(el).textContent!.includes('Could not match'));
    expect(button(el, 'Open new case')).to.be.undefined;
    reply.reconcile = () => json(started);
    await click(el, 'Check receipt');
    await waitUntil(() => !!button(el, 'Open new case'));
    expect(applies()).to.have.length(1);
  });

  it('returns focus to the opener on close', async () => {
    const opener = document.createElement('button');
    document.body.append(opener);
    opener.focus();
    const el = await open();
    el.dispatchEvent(new Event('noop'));
    (el as unknown as { close(): void }).close();
    expect(document.activeElement).to.equal(opener);
    opener.remove();
  });

  const turnLimit = {
    key: 'limit_turns',
    label: 'Turn limit reached',
    setting: 'max_iterations' as const,
    allowed: 40,
    instance_default: false,
  };
  const field = (el: RunRepair) =>
    root(el).querySelector<HTMLInputElement>('input[name="max_iterations"]')!;

  it('offers the limit that stopped the run and saves only that', async () => {
    reply['flows/flow'] = () =>
      json({ id: 'flow', prompt_template: 'Review it', max_iterations: 40 });
    const el = await open({
      failureCategory: 'limit_turns',
      limit: turnLimit,
    });
    expect(root(el).textContent).to.contain('Maximum model calls per run');
    await click(el, 'Continue');
    await waitUntil(() => field(el));
    expect(field(el).value).to.equal('80');
    expect(
      root(el).querySelector('a[href*="setting=max_iterations"]')
    ).to.not.equal(null);
    field(el).value = '40';
    field(el).dispatchEvent(new Event('input'));
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Enter more than 40 turns');
    expect(button(el, 'Check change')!.hasAttribute('disabled')).to.equal(true);
    field(el).value = '90';
    field(el).dispatchEvent(new Event('input'));
    await el.updateComplete;
    await click(el, 'Check change');
    await waitUntil(() => root(el).textContent!.includes('Step 3 of 4'));
    expect(posts.at(-1)!.body).to.deep.equal({
      changes: { max_iterations: 90 },
      check: 'limit',
    });
  });

  it('offers an amount the form takes for a very small spend limit', async () => {
    reply['flows/flow'] = () =>
      json({ id: 'flow', prompt_template: 'Review it', max_budget: 0.004 });
    const el = await open({
      limit: { ...turnLimit, setting: 'max_budget', allowed: 0.004 },
    });
    await click(el, 'Continue');
    await waitUntil(() => root(el).querySelector('input[name="max_budget"]'));
    expect(button(el, 'Check change')!.hasAttribute('disabled')).to.equal(
      false
    );
    await click(el, 'Check change');
    await waitUntil(() => posts.length === 2);
    expect(posts.at(-1)!.body.changes).to.deep.equal({ max_budget: 0.01 });
  });

  it('offers another way out when the limit cannot be raised', async () => {
    const top = {
      ...turnLimit,
      setting: 'timeout_seconds' as const,
      allowed: 86_400,
    };
    expect(branchFor('limit_time', top)).to.equal('prompt');
    const el = await open({ limit: top });
    expect(root(el).textContent).to.not.contain('A higher limit');
    expect(root(el).textContent).to.contain('cannot be set higher');
    await click(el, 'Continue');
    await waitUntil(() => root(el).querySelector('textarea'));
    expect(button(el, 'Recheck') ?? button(el, 'Check change')).to.exist;
  });

  it('keeps a limit someone already raised', async () => {
    reply['flows/flow'] = () =>
      json({ id: 'flow', prompt_template: 'Review it', max_iterations: 200 });
    const el = await open({ limit: turnLimit });
    await click(el, 'Continue');
    await waitUntil(() => field(el));
    expect(field(el).value).to.equal('200');
    expect(root(el).textContent).to.contain('already allows 200 turns');
    await click(el, 'Check change');
    await waitUntil(() => posts.length === 2);
    expect(posts.at(-1)!.body.changes).to.deep.equal({});
  });

  it('offers no flow limit for a limit that is not on the flow', async () => {
    const elsewhere = (key: string) => ({ ...turnLimit, key, setting: null });
    const el = await open({ limit: elsewhere('limit_unknown') });
    expect(root(el).textContent).to.contain('did not record which one');
    expect(root(el).textContent).to.not.contain('A higher limit');
    expect(branchFor('x', elsewhere('limit_budget'))).to.equal('external');
    expect(branchFor('x', elsewhere('limit_hosted'))).to.equal('prompt');
    expect(
      branchFor('limit_tokens', {
        ...turnLimit,
        key: 'limit_tokens',
        setting: 'max_total_tokens',
      })
    ).to.equal('limit');
  });

  it('chooses the branch from the failure category', () => {
    expect(branchFor('tracker_auth')).to.equal('signin');
    expect(branchFor('policy_denied')).to.equal('rule');
    expect(branchFor('model_error')).to.equal('prompt');
    expect(branchFor(null)).to.equal('prompt');
  });
});
