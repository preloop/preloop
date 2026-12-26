import { expect } from '@open-wc/testing';
import { flowActions } from './flow-actions';
import { actionIds, intersectActions } from './registry';

const ctx = {
  includeOpen: true,
  onRun: () => {},
  onToggleEnabled: () => {},
  onDelete: () => {},
};

describe('flowActions', () => {
  it('routes Code Mode changes through version review', () => {
    for (const enabled of [true, false]) {
      const actions = flowActions(
        { id: 'code-1', agent_type: 'mcp_code', is_enabled: enabled },
        ctx
      );
      expect(actions.find((action) => action.id === 'open')?.href).to.equal(
        '/console/code-flows/code-1'
      );
      expect(actions.find((action) => action.id === 'edit')?.href).to.equal(
        '/console/code-flows/code-1?edit=true'
      );
      expect(actionIds(actions)).not.to.include('resume');
      expect(actionIds(actions)).not.to.include('pause');
    }
  });

  it('only offers manual starts on enabled manual Code Mode flows', () => {
    for (const trigger of ['schedule', 'manual', undefined]) {
      const actions = flowActions(
        {
          id: 'code-1',
          agent_type: 'mcp_code',
          is_enabled: true,
          trigger_event_source: trigger,
        },
        ctx
      );
      expect(
        actions.find((action) => action.id === 'run-now')?.disabled
      ).to.equal(trigger !== 'manual');
    }
  });

  it('offers Run now on an enabled flow', () => {
    const actions = flowActions({ id: 'f1', is_enabled: true }, ctx);
    expect(actionIds(actions)).to.deep.equal([
      'open',
      'run-now',
      'edit',
      'pause',
      'delete',
    ]);
    expect(actions.find((a) => a.id === 'run-now')!.disabled).to.equal(false);
  });

  it('keeps Run now visible but disabled on a paused flow', () => {
    const actions = flowActions({ id: 'f1', is_enabled: false }, ctx);
    const run = actions.find((action) => action.id === 'run-now')!;
    expect(run.disabled).to.equal(true);
    expect(run.tooltip).to.equal('Resume the flow before running it');
    expect(actionIds(actions)).to.contain('resume');
    expect(actionIds(actions)).to.not.contain('pause');
  });

  it('links Edit to the flow page in edit mode when no handler is wired', () => {
    const [edit] = flowActions({ id: 'f 1', is_enabled: true }, {}).filter(
      (action) => action.id === 'edit'
    );
    expect(edit.href).to.equal('/console/flows/f%201?edit=true');
  });

  it('drops Open on the flow page itself', () => {
    expect(
      actionIds(
        flowActions(
          { id: 'f1', is_enabled: true },
          { ...ctx, includeOpen: false }
        )
      )
    ).to.not.contain('open');
  });

  it('keeps Delete last, outlined and set apart', () => {
    const actions = flowActions({ id: 'f1', is_enabled: true }, ctx);
    const remove = actions[actions.length - 1];
    expect(remove.id).to.equal('delete');
    expect(remove.variant).to.equal('danger');
    expect(remove.outline).to.equal(true);
    expect(remove.separated).to.equal(true);
  });

  it('offers a paused and a running flow only their common actions', () => {
    const running = flowActions({ id: 'a', is_enabled: true }, ctx);
    const paused = flowActions({ id: 'b', is_enabled: false }, ctx);
    // Run now is disabled on the paused flow, and neither Pause nor Resume
    // suits both, so only what they truly share is left.
    expect(actionIds(intersectActions([running, paused]))).to.deep.equal([
      'open',
      'edit',
      'delete',
    ]);
  });

  it('offers Retire only where it is wired, above Delete', () => {
    expect(
      actionIds(flowActions({ id: 'f1', is_enabled: true }, ctx))
    ).to.not.contain('retire');
    const wired = { ...ctx, onRetire: () => {}, onRestore: () => {} };
    expect(
      actionIds(flowActions({ id: 'f1', is_enabled: false }, wired))
    ).to.deep.equal(['open', 'run-now', 'edit', 'resume', 'retire', 'delete']);
  });

  it('offers a retired flow only Restore, and says why it cannot run', () => {
    const wired = { ...ctx, onRetire: () => {}, onRestore: () => {} };
    const actions = flowActions(
      { id: 'f1', is_enabled: false, retired_at: '2026-12-01T00:00:00Z' },
      wired
    );
    expect(actionIds(actions)).to.deep.equal([
      'open',
      'run-now',
      'restore',
      'delete',
    ]);
    const run = actions.find((a) => a.id === 'run-now')!;
    expect(run.disabled).to.equal(true);
    expect(run.tooltip).to.equal('Restore the flow before running it');
  });
});
