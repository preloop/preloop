import { expect } from '@open-wc/testing';
import {
  approvalDestinationSentence,
  approvalDestinations,
  postsToSlack,
  workflowEditHref,
  workflowForRule,
} from './approval-destinations';

const standard = {
  id: 'wf-1',
  name: 'Default Approval Workflow',
  approval_type: 'standard',
  is_default: true,
  notification_channels: ['email'],
};
const slack = {
  id: 'wf-2',
  name: 'Finance',
  approval_type: 'slack',
  notification_channels: ['email'],
};

describe('approval destinations', () => {
  it('picks the named route, else the default', () => {
    expect(
      workflowForRule([slack, standard], 'Default Approval Workflow')
    ).to.equal(standard);
    expect(standard.name).to.equal('Default Approval Workflow');
    expect(workflowForRule([standard, slack], 'Finance')?.id).to.equal('wf-2');
    expect(workflowForRule([standard, slack], null)?.id).to.equal('wf-1');
    expect(workflowForRule([standard, slack], 'Gone')?.id).to.equal('wf-1');
    expect(workflowForRule([], 'Finance')).to.equal(null);
  });

  it('says where a request shows up, console first', () => {
    expect(approvalDestinations(standard)).to.deep.equal([
      'the console',
      'email',
    ]);
    expect(approvalDestinations(slack)).to.deep.equal([
      'the console',
      'Slack',
      'email',
    ]);
    expect(approvalDestinationSentence(standard)).to.equal(
      'Approvals go to Default Approval Route: the console and email.'
    );
  });

  it('knows whether Slack is set up and where to add it', () => {
    expect(postsToSlack(standard)).to.be.false;
    expect(postsToSlack(slack)).to.be.true;
    expect(workflowEditHref(standard)).to.equal(
      '/console/inbox/approval-routes?edit_workflow=wf-1'
    );
  });
});
