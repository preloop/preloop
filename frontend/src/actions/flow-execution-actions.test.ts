import { expect } from '@open-wc/testing';
import {
  confirmRetryExecution,
  canRetryExecution,
  retryConfirmDetail,
  retryChildId,
  isManualRepair,
  executionSessionUrl,
  flowExecutionActions,
} from './flow-execution-actions';
import { actionIds, intersectActions } from './registry';

const ctx = {
  includeOpen: true,
  onCancel: () => {},
  onRetry: () => {},
};

describe('flowExecutionActions', () => {
  it('explains why a running execution cannot be retried', () => {
    const execution = { id: 'e1', status: 'RUNNING' };
    const actions = flowExecutionActions(execution, ctx);
    expect(canRetryExecution(execution)).to.be.false;
    expect(actions.find((a) => a.id === 'retry')).to.include({
      disabled: true,
      tooltip: 'This execution is still running.',
    });
  });

  it('offers Cancel run on a run that has not started yet', () => {
    // The founder-reported case: a queued run, nothing dispatched, and no way
    // to call it off. The stop command accepts all four of these.
    for (const status of ['PENDING', 'INITIALIZING', 'STARTING', 'RUNNING']) {
      const ids = actionIds(flowExecutionActions({ id: 'e1', status }, ctx));
      expect(ids, status).to.deep.equal(['open', 'retry', 'cancel']);
    }
  });

  it('omits retry and run again for Code Mode in both list and detail', () => {
    for (const binding of [
      { agent_type: 'mcp_code' },
      { trigger_event_details: { _code_flow_revision: 3 } },
    ]) {
      for (const status of ['RUNNING', 'FAILED', 'SUCCEEDED']) {
        const run = { id: 'e1', status, ...binding };
        expect(canRetryExecution(run)).to.be.false;
        expect(actionIds(flowExecutionActions(run, ctx))).to.deep.equal(
          status === 'RUNNING' ? ['open', 'cancel'] : ['open']
        );
      }
    }
  });

  it('links to the parent flow using the list or detail binding', () => {
    for (const [binding, page] of [
      [{ agent_type: 'mcp_code' }, 'code-flows'],
      [{ trigger_event_details: { _code_flow_revision: 3 } }, 'code-flows'],
      [{ agent_type: 'claude' }, 'flows'],
    ] as const) {
      const actions = flowExecutionActions(
        { id: 'run', flow_id: 'flow/1', status: 'FAILED', ...binding },
        { ...ctx, includeViewFlow: true }
      );
      expect(actions.find((item) => item.id === 'view-flow')?.href).to.equal(
        `/console/${page}/flow%2F1`
      );
    }
  });

  it('offers Retry run on a failed run, and no cancel', () => {
    for (const status of [
      'FAILED',
      'STOPPED',
      'TIMEOUT',
      'CANCELLED',
      'TIMED_OUT',
      'ABORTED',
      'CANCELED',
      'SKIPPED',
    ]) {
      const execution = { id: 'e1', status };
      const actions = flowExecutionActions(execution, ctx);
      expect(actionIds(actions), status).to.deep.equal(['open', 'retry']);
      expect(canRetryExecution(execution), status).to.be.true;
      expect(actions.find((a) => a.id === 'retry')?.label).to.equal(
        'Retry run'
      );
    }
  });

  it('requires stopped feedback or the matching typed list projection', () => {
    const row = {
      id: 'repair',
      status: 'TIMED_OUT',
      resume_of: 'publisher',
      retry_kind: 'manual_repair' as const,
      repair_stop_reason: 'repair_runtime_failed',
    };
    expect(isManualRepair(row)).to.be.true;
    expect(canRetryExecution(row, true)).to.be.false;
    expect(canRetryExecution({ ...row, park_resume_of: 'paused' })).to.be.false;
    expect(canRetryExecution({ ...row, retry_kind: undefined })).to.be.false;
    expect(canRetryExecution({ ...row, retry_kind: 'blocked' })).to.be.false;
    for (const status of ['TIMEOUT', 'ERROR', 'SUCCEEDED', 'RUNNING'])
      expect(canRetryExecution({ ...row, status })).to.be.false;
    for (const reason of ['flow_disabled', 'cost_budget_exhausted', null])
      expect(canRetryExecution({ ...row, repair_stop_reason: reason })).to.be
        .false;

    const details = {
      type: 'implementation_feedback',
      _resume: { thread_id: 'thread', resume_root: 'publisher' },
    };
    const continuation = {
      state: 'stopped',
      thread_id: 'thread',
      stop_reason: 'turn_budget_exhausted',
    };
    const detail = {
      id: 'repair',
      status: 'FAILED',
      trigger_event_details: details,
      result: { continuation },
    };
    expect(canRetryExecution(detail)).to.be.true;
    expect(canRetryExecution(detail, true)).to.be.false;
    expect(canRetryExecution({ ...detail, status: 'TIMEOUT' })).to.be.false;
    expect(canRetryExecution({ ...detail, status: 'SUCCEEDED' })).to.be.false;
    for (const change of [
      { state: 'closed' },
      { stop_reason: 'flow_disabled' },
      { state: 'repairing' },
      { thread_id: 'other' },
    ])
      expect(
        canRetryExecution({
          ...detail,
          result: { continuation: { ...continuation, ...change } },
        })
      ).to.be.false;
    for (const change of [
      { type: 'conversation' },
      { _resume: {} },
      { _answers: { resumed_from_execution_id: 'paused' } },
      { _children: { resumed_from_execution_id: 'paused' } },
    ])
      expect(
        canRetryExecution({
          ...detail,
          trigger_event_details: { ...details, ...change },
        })
      ).to.be.false;
    expect(retryConfirmDetail({ manualRepair: true })).to.contain(
      'automatic turns unchanged'
    );
  });

  it('follows only a new child of the reviewed run', () => {
    const run = { id: 'run', flow_id: 'flow', status: 'FAILED' };
    for (const result of [
      null,
      {},
      { id: '.' },
      { id: '..' },
      { id: ' run ' },
      { id: 'child', flow_id: '' },
      { id: 'run' },
      { id: 'child', flow_id: 'other' },
      { id: 'child', retry_of_execution_id: 'another' },
    ])
      expect(retryChildId(run, result)).to.be.undefined;
    expect(
      retryChildId(run, {
        id: 'child',
        flow_id: 'flow',
        retry_of_execution_id: 'run',
      })
    ).to.equal('child');
  });

  it('points controller-owned continuations to the publishing run', () => {
    const actions = flowExecutionActions(
      {
        id: 'repair',
        status: 'FAILED',
        trigger_event_details: { _resume: { thread_id: 'native-thread' } },
      },
      ctx
    );
    const retry = actions.find((a) => a.id === 'retry');
    expect(retry?.disabled).to.be.true;
    expect(retry?.tooltip).to.contain('follow-up preview');
  });

  it('points a completed park continuation to the original run', () => {
    const actions = flowExecutionActions(
      { id: 'e1', status: 'SUCCEEDED', park_resume_of: 'original' },
      ctx
    );
    const retry = actions.find((a) => a.id === 'retry');
    expect(retry?.disabled).to.be.true;
    expect(retry?.tooltip).to.contain('Run the original execution again');
  });

  it('offers Run again and warns about duplicate results after success', () => {
    const execution = { id: 'e1', status: 'SUCCEEDED' };
    const actions = flowExecutionActions(execution, ctx);
    expect(canRetryExecution(execution)).to.be.true;
    expect(actions.find((a) => a.id === 'retry')?.label).to.equal('Run again');
    const detail = retryConfirmDetail(execution);
    expect(detail).to.contain('same trigger');
    expect(detail).to.contain('may post its results again');
  });

  it('points native chat continuations back to the conversation', () => {
    const execution = {
      id: 'turn',
      status: 'SUCCEEDED',
      resume_of: 'original',
      trigger_event_details: { _resume: { resume_root: 'original' } },
    };
    const retry = flowExecutionActions(execution, ctx).find(
      (a) => a.id === 'retry'
    );
    expect(retry?.disabled).to.be.true;
    expect(retry?.tooltip).to.contain('Open the conversation');
    expect(retry?.tooltip).not.to.contain('review and CI controller');
  });

  it('explains which trigger a read-only review requires', () => {
    const execution = { id: 'e1', status: 'SUCCEEDED' };
    expect(canRetryExecution(execution, true)).to.be.false;
    const retry = flowExecutionActions(execution, {
      ...ctx,
      readOnlyReview: true,
    }).find((a) => a.id === 'retry');
    expect(retry?.disabled).to.be.true;
    expect(retry?.tooltip).to.contain('restricted CI identity');
  });

  it('offers Open session only for a run that opened one', () => {
    const withSession = flowExecutionActions(
      { id: 'e1', status: 'SUCCEEDED', runtime_session_id: 'sess-1' },
      ctx
    );
    expect(actionIds(withSession)).to.contain('open-session');
    expect(
      withSession.find((action) => action.id === 'open-session')!.href
    ).to.equal('/console/runtime-sessions?sessionId=sess-1');
    const runner = {
      id: 'e1',
      status: 'SUCCEEDED',
      agent_session_reference: 'runner:command',
    };
    expect(executionSessionUrl(runner)).to.be.undefined;
    expect(actionIds(flowExecutionActions(runner, ctx))).not.to.include(
      'open-session'
    );
    expect(
      actionIds(flowExecutionActions({ id: 'e1', status: 'SUCCEEDED' }, ctx))
    ).to.not.contain('open-session');
  });

  it('lets a surface say where Open session goes', () => {
    const actions = flowExecutionActions(
      { id: 'e1', status: 'SUCCEEDED', agent_session_reference: 'sess-1' },
      { ...ctx, sessionHref: (item) => `/runs/${item.id}?tab=transcript` }
    );
    expect(actions.find((a) => a.id === 'open-session')!.href).to.equal(
      '/runs/e1?tab=transcript'
    );
  });

  it('offers View flow on the execution page only, and only with a flow', () => {
    expect(
      actionIds(
        flowExecutionActions(
          { id: 'e1', status: 'SUCCEEDED', flow_id: 'flow-1' },
          { ...ctx, includeOpen: false, includeViewFlow: true }
        )
      )
    ).to.deep.equal(['retry', 'view-flow']);
    expect(
      actionIds(
        flowExecutionActions(
          { id: 'e1', status: 'SUCCEEDED' },
          { ...ctx, includeOpen: false, includeViewFlow: true }
        )
      )
    ).to.deep.equal(['retry']);
  });

  it('offers a running and a failed run only their common actions', () => {
    const running = flowExecutionActions({ id: 'a', status: 'RUNNING' }, ctx);
    const failed = flowExecutionActions({ id: 'b', status: 'FAILED' }, ctx);
    expect(actionIds(intersectActions([running, failed]))).to.deep.equal([
      'open',
    ]);
  });

  it('warns that a retry repeats a credential failure', () => {
    const detail = retryConfirmDetail({
      agent_type: 'codex',
      model_name: 'gpt-5',
      failure_category: 'repository_access',
    });
    expect(detail).to.contain('retry repeats');
    expect(detail).to.contain('repository access');
    expect(detail).to.contain('tracker token');
  });

  it('keeps the plain retry wording for a transient failure', () => {
    const detail = retryConfirmDetail({
      agent_type: 'codex',
      model_name: 'gpt-5',
      failure_category: 'model_transient',
    });
    expect(detail).to.equal(
      'The retry will run with codex using gpt-5, re-resolved from the current flow definition. It may post its results again, such as a second review or comment.'
    );
  });

  it('exposes confirmRetryExecution function', () => {
    expect(confirmRetryExecution).to.be.a('function');
  });
});

describe('persistent execution session link', () => {
  it('links to the tracking session instead of a control command id', () => {
    expect(
      executionSessionUrl({
        id: 'execution-example',
        status: 'RUNNING',
        agent_session_reference: 'control:agent-example:command-example',
        trigger_event_details: {
          _agent_control: {
            history_session_id: 'session-example',
            runtime_session_id: 'live-example',
          },
        },
      })
    ).to.equal('/console/runtime-sessions?sessionId=session-example');
  });
});
