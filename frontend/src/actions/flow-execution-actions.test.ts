import { expect } from '@open-wc/testing';
import {
  confirmRetryExecution,
  canRetryExecution,
  retryConfirmDetail,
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

  it('offers one manual retry for stopped repairs in detail and list rows', () => {
    const detail = {
      id: 'repair',
      status: 'FAILED',
      trigger_event_details: {
        type: 'implementation_feedback',
        _resume: { thread_id: 'thread', resume_root: 'publisher' },
      },
      result: { continuation: { stop_reason: 'turn_budget_exhausted' } },
    };
    expect(canRetryExecution(detail)).to.be.true;
    expect(canRetryExecution(detail, true)).to.be.false;
    expect(canRetryExecution({ ...detail, park_resume_of: 'paused' })).to.be
      .false;
    expect(
      canRetryExecution({
        ...detail,
        trigger_event_details: {
          ...detail.trigger_event_details,
          type: 'conversation',
        },
      })
    ).to.be.false;
    expect(canRetryExecution({ ...detail, status: 'TIMEOUT' })).to.be.false;
    expect(
      canRetryExecution({
        ...detail,
        trigger_event_details: { type: 'implementation_feedback' },
      })
    ).to.be.false;
    expect(canRetryExecution({ ...detail, status: 'SUCCEEDED' })).to.be.false;
    expect(
      canRetryExecution({
        ...detail,
        result: { continuation: { stop_reason: 'flow_disabled' } },
      })
    ).to.be.false;
    expect(
      canRetryExecution({
        id: 'repair',
        status: 'TIMED_OUT',
        resume_of: 'publisher',
        repair_stop_reason: 'repair_runtime_failed',
      })
    ).to.be.true;
    expect(retryConfirmDetail({ manualRepair: true })).to.contain(
      'automatic turns unchanged'
    );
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
      'The retry will run with codex using gpt-5, re-resolved from the current flow definition.'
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
