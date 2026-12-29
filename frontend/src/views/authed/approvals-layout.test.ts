import { expect, fixture, html, nextFrame } from '@open-wc/testing';
import light from '@shoelace-style/shoelace/dist/themes/light.styles.js';
import { adoptStyles, render } from 'lit';
import { ListSelection } from '../../components/list-selection';
import type { ApprovalRequest } from '../../types';
import { ApprovalsView } from './approvals-view';
import { reachMenu } from '../../test-helpers/reach-menu';

const request: ApprovalRequest = {
  id: 'one',
  account_id: 'account',
  tool_configuration_id: null,
  approval_workflow_id: 'workflow',
  execution_id: null,
  tool_name: 'inspect',
  tool_args: { item: 'sample' },
  agent_reasoning: 'Check the totals.',
  status: 'pending',
  requested_at: '2025-01-01T10:00:00Z',
  resolved_at: null,
  expires_at: null,
  approver_comment: null,
};

// Render the real group without connecting the page's socket or polling.
async function group(
  width: number,
  values: Partial<ApprovalRequest> = {},
  busy = false
): Promise<ShadowRoot> {
  const view = new ApprovalsView();
  const rows = [
    { ...request, ...values },
    { ...request, id: 'two' },
  ];
  view['selection'].setItems(rows);
  view['selection'].selection = ListSelection.of(['one']);
  if (busy) {
    view['decidingId'] = 'one';
    view['selection'].running = 'approve';
    view['previewId'] = 'one';
  }
  const box = await fixture<HTMLDivElement>(html`<div></div>`);
  box.style.width = width + 'px';
  const root = box.attachShadow({ mode: 'open' });
  adoptStyles(root, [light, ...ApprovalsView.elementStyles]);
  render(view['renderGroup']('Waiting for you', rows, true, 0), root);
  await nextFrame();
  return root;
}

function fits(element: Element): void {
  expect(element.clientWidth, element.className).to.be.greaterThan(0);
  expect(element.scrollWidth, element.className).to.be.at.most(
    element.clientWidth + 1
  );
  expect(element.scrollHeight, element.className).to.be.at.most(
    element.clientHeight + 1
  );
}

describe('Classic approval rows', () => {
  it('keeps facts, selection, Arguments and separated decisions in reading order', async () => {
    const root = await group(358);
    const row = root.querySelector('.approval-row')!;
    const info = row.querySelector('.approval-info')!;
    const reason = info.querySelector('.reason')!;
    const actions = row.querySelector('.approval-actions')!;
    expect(reason.clientWidth).to.be.greaterThan(240);
    const text = document.createRange();
    text.selectNodeContents(reason);
    expect(
      new Set([...text.getClientRects()].map((r) => r.top)).size
    ).to.be.at.most(2);
    for (const element of [
      row,
      info,
      reason,
      info.querySelector('summary')!,
      actions,
    ])
      fits(element);
    expect(actions.getBoundingClientRect().top).to.be.at.least(
      info.getBoundingClientRect().bottom
    );
    const controls = row.querySelectorAll(
      '.row-select, summary, .row-approve, .row-deny, .row-details'
    );
    expect([...controls].map((el) => el.className)).to.deep.equal([
      'row-select',
      'arguments',
      'row-approve',
      'row-deny',
      'row-details',
    ]);
    expect(controls[0].hasAttribute('checked')).to.be.true;
    const approve = controls[2].getBoundingClientRect();
    const deny = controls[3].getBoundingClientRect();
    expect(deny.left - approve.right).to.be.at.least(24);
    expect(approve.height).to.be.at.least(44);
    const bulk = root.querySelector('list-bulk-bar')!;
    expect(bulk.getBoundingClientRect().bottom).to.be.at.most(
      row.getBoundingClientRect().top
    );
    const resources = bulk.shadowRoot!.querySelector('.bulk-actions')!;
    await nextFrame();
    fits(resources);
    fits(resources.shadowRoot!.querySelector('.actions-container')!);
    await reachMenu(resources);
    expect(resources.shadowRoot!.querySelector('[data-action="deny"]')).to
      .exist;
  });

  it('wraps long facts and expanded arguments without clipping busy rows', async () => {
    const value = 'sample'.repeat(22);
    const root = await group(
      358,
      {
        summary: value,
        tool_name: value,
        managed_agent_name: value,
        agent_reasoning: value,
        tool_args: {
          [value]: value,
          _preloop_repository: {
            remote: 'example.com/' + value,
            relative_path: value,
          },
        },
      },
      true
    );
    const row = root.querySelector('.approval-row')!;
    const content = row.querySelector('approval-request-content')!.shadowRoot!;
    const repo = row.querySelector('repository-chip')!.shadowRoot!;
    const attribution = row.querySelector('attribution-line')!.shadowRoot!;
    for (const element of [
      row,
      ...row.querySelectorAll(
        '.approval-info, .approval-tool, .request-title, .approval-meta, .reason, details, summary, .approval-actions'
      ),
      repo.querySelector('.remote')!,
      repo.querySelector('.relative')!,
      ...content.querySelectorAll('dt, dd'),
      attribution.querySelector('.value')!,
    ])
      fits(element);
    expect(content.querySelector('dd')!.textContent).to.equal(value);
    expect(row.querySelector('.reason')!.clientHeight).to.be.greaterThan(40);
    for (const control of row.querySelectorAll(
      '.row-select, .row-approve, .row-deny'
    ))
      expect(control.hasAttribute('disabled')).to.be.true;
  });

  it('gives a nonselectable row the whole information line', async () => {
    const root = await group(358, {
      my_decision: 'declined',
      summary: 'Already reviewed',
    });
    const row = root.querySelector('.approval-row')!;
    expect(row.querySelector('.row-select, .row-approve, .row-deny')).to.be
      .null;
    expect(row.querySelector('.row-details')).to.exist;
    expect(row.querySelector('.approval-info')!.clientWidth).to.equal(
      row.clientWidth
    );
  });

  it('leaves room beside the information for desktop actions', async () => {
    const root = await group(1080);
    const info = root.querySelector('.approval-info')!.getBoundingClientRect();
    const actions = root
      .querySelector('.approval-actions')!
      .getBoundingClientRect();
    expect(info.width).to.be.greaterThan(600);
    expect(actions.left).to.be.greaterThan(info.right);
    expect(actions.top).to.be.lessThan(info.bottom);
  });
});
