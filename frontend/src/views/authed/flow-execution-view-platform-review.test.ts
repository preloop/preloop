import { expect } from '@open-wc/testing';
import { render } from 'lit';
import './flow-execution-view';

/**
 * A run with no result, summary or error still shows what was (not) posted
 * on the pull request: the record is the reason the section exists.
 */
describe('flow-execution-view platform review record', () => {
  it('shows the record on a run that reported nothing else', async () => {
    const view = document.createElement('flow-execution-view') as any;
    const container = document.createElement('div');
    document.body.appendChild(container);
    render(
      view.renderOutputPanel({
        id: 'e1',
        flow_id: 'f1',
        status: 'FAILED',
        result: null,
        platform_review: {
          status: 'failed',
          reason: 'statuses_permission_missing',
          review: null,
          commit_status: null,
          attempts: 1,
          retry_scheduled: false,
        },
      }),
      container
    );
    expect(container.querySelector('.panel-empty')).to.equal(null);
    const section = container.querySelector('execution-platform-review');
    expect(section).to.exist;
    container.remove();
  });
});

describe('incomplete platform review', () => {
  const result = {
    verdict: 'error',
    success: false,
    review: 'Missing visual checks.\n<img src="/private" />',
    findings: [{ severity: 'MEDIUM' }, { severity: 'LOW' }],
  };

  function output(changes = {}) {
    const view = document.createElement('flow-execution-view') as any;
    const container = document.createElement('div');
    render(
      view.renderOutputPanel({
        id: 'e1',
        flow_id: 'f1',
        status: 'FAILED',
        failure_category: 'agent_reported_failure',
        platform_review: { status: 'status_only', review: 'skipped' },
        result_schema_validation: { valid: true },
        result,
        ...changes,
      }),
      container
    );
    return container.querySelector('[data-testid="incomplete-review"]');
  }

  it('shows the unpublished text and labels provisional findings without interpreting HTML', () => {
    const section = output();
    expect(section?.textContent).to.include(result.review);
    expect(section?.textContent).to.include('2 provisional findings');
    expect(section?.querySelector('img')).to.equal(null);
  });

  it('says that a posted incomplete review is on the pull request', () => {
    for (const status of ['status_only', 'skipped', 'failed']) {
      const section = output({
        platform_review: { status, review: 'incomplete' },
      });
      expect(section?.textContent).to.include('marked as incomplete');
      expect(section?.textContent).to.include('does not count as a review');
      expect(section?.textContent).to.not.include('Only the commit status');
    }
    expect(output()?.textContent).to.include('Only the commit status');
  });

  it('uses the first nonempty summary, review or overview like the publisher', () => {
    for (const [fields, expected] of [
      [{ summary: 'Summary only' }, 'Summary only'],
      [{ summary: 'First', review: 'Second', overview: 'Third' }, 'First'],
      [{ summary: ' ', review: 'Second', overview: 'Third' }, 'Second'],
      [{ overview: 'Overview only' }, 'Overview only'],
    ] as const) {
      const section = output({ result: { verdict: 'error', ...fields } });
      expect(section?.querySelector('pre')?.textContent).to.equal(expected);
    }
  });

  it('leaves other failures, invalid documents and published reviews alone', () => {
    for (const changes of [
      { platform_review: null },
      { status: 'SUCCEEDED' },
      { platform_review: { status: 'posted', review: 'posted' } },
      { result_schema_validation: { valid: false } },
      { result: null },
      { result: { ...result, verdict: 'pass' } },
      { result: { ...result, success: true } },
      { result: { ...result, review: ' ' } },
    ])
      expect(output(changes)).to.equal(null);
  });
});
