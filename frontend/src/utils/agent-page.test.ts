import { expect } from '@open-wc/testing';

import {
  agentPagePlace,
  agentRangeWindow,
  allSessionsHref,
  caseApprover,
  caseDecision,
  caseDetail,
  caseSentence,
  readAgentRange,
} from './agent-page';
import { readCriteria } from '../views/authed/session-criteria';
import type { AgentRecentCase } from '../agent-page-api';

const row = (overrides: Partial<AgentRecentCase> = {}): AgentRecentCase => ({
  id: 'c1',
  kind: 'approval',
  tool_name: 'read_customer',
  server_name: 'billing',
  summary: null,
  status: 'approved',
  approver: null,
  approver_hidden: false,
  decided_by_rule: false,
  requested_at: '2026-12-16T09:00:00Z',
  resolved_at: null,
  href: '/console/approval/c1',
  ...overrides,
});

describe('agent page addresses and words', () => {
  it('translates all eleven classic tab values and the new ones', () => {
    const cases: Record<string, [string | null, string | null, string]> = {
      sessions: ['activity', null, 'sessions'],
      tools: ['rules', null, 'tools'],
      models: ['cost', null, 'models'],
      credentials: ['access', null, 'credentials'],
      extensions: ['extensions', null, 'extensions'],
      notes: [null, 'notes', 'notes'],
      vnc: [null, 'vnc', 'vnc'],
      desktop: [null, 'desktop', 'desktop'],
      ssh: [null, 'ssh', 'ssh'],
      dashboard: [null, 'dashboard', 'dashboard'],
      'associated-flows': [null, 'associated-flows', 'associated-flows'],
      activity: ['activity', null, 'sessions'],
      access: ['access', null, 'credentials'],
      rules: ['rules', null, 'tools'],
      cost: ['cost', null, 'models'],
      nonsense: ['activity', null, 'sessions'],
    };
    for (const [value, [tab, panel, classic]] of Object.entries(cases)) {
      const place = agentPagePlace(value);
      expect([place.tab, place.panel, place.classic], value).to.deep.equal([
        tab,
        panel,
        classic,
      ]);
    }
    expect(agentPagePlace(null).value).to.equal('activity');
  });

  it('reads ranges and refuses malformed custom ones', () => {
    expect(readAgentRange('?range=last-7')).to.deep.equal({ key: 'last-7' });
    expect(readAgentRange('')).to.deep.equal({ key: 'last-30' });
    expect(
      readAgentRange('?range=custom&from=2026-12-01&to=2026-12-07')
    ).to.deep.equal({ key: 'custom', from: '2026-12-01', to: '2026-12-07' });
    expect(
      readAgentRange('?range=custom&from=2026-12-07&to=2026-12-01')
    ).to.deep.equal({ key: 'last-30' });
    const now = Date.parse('2026-12-16T12:00:30Z');
    const window = agentRangeWindow({ key: 'last-7' }, now);
    expect(window.key).to.equal('last-7');
    expect(window.start).to.equal('2026-12-09T12:00:00.000Z');
    const custom = agentRangeWindow({
      key: 'custom',
      from: '2026-12-01',
      to: '2026-12-07',
    });
    expect(Date.parse(custom.end!) - Date.parse(custom.start)).to.be.closeTo(
      7 * 864e5,
      3600e3
    );
  });

  it('builds All sessions links with only active filters, and Sessions reads them', () => {
    const plain = new URL(
      allSessionsHref('agent-1', { key: 'last-30' }, ''),
      location.origin
    );
    expect([...plain.searchParams.keys()]).to.deep.equal(['agentId', 'range']);
    const ended = allSessionsHref('agent-1', { key: 'last-90' }, 'ended');
    expect(ended).to.equal(
      '/console/sessions?agentId=agent-1&range=last-90&status=ended'
    );
    const filters = readCriteria(ended.split('?')[1]!).filters;
    expect(filters.agent_id).to.equal('agent-1');
    expect(filters.state).to.equal('ended');
    expect(filters.relative_minutes).to.equal(90 * 1440);
    const custom = allSessionsHref(
      'agent-1',
      { key: 'custom', from: '2026-12-01', to: '2026-12-07' },
      ''
    );
    expect(custom).to.equal(
      '/console/sessions?agentId=agent-1&from=2026-12-01&to=2026-12-07'
    );
  });

  it('names a case as the Inbox names it', () => {
    const said = row({
      tool_name: 'Monitor',
      server_name: null,
      summary: 'Allow Monitor with cwd /work/example, timeout 300000?',
      arguments: {
        command: 'tail -f build.log',
        description: 'Watch the build',
      },
    });
    expect(caseSentence(said, 'Example Agent')).to.equal(
      '“Watch the build”, says Example Agent · Monitor: tail -f build.log'
    );
    expect(caseDetail(said, 'Example Agent')).to.equal('');

    // Without the agent's words the arguments follow the tool, not lead.
    const bare = row({ ...said, arguments: {} });
    expect(caseSentence(bare, 'Example Agent')).to.equal(
      'Example Agent asked to run Monitor'
    );
    expect(caseDetail(bare, 'Example Agent')).to.equal(
      'cwd /work/example, timeout 300000'
    );
    const paid = row({
      tool_name: 'create_refund',
      server_name: null,
      summary: 'Allow create_refund with amount 80.00 (sent as 8000 cents)?',
    });
    expect(caseSentence(paid, 'Example Agent')).to.contain(
      'with amount 80.00 (sent as 8000 cents)'
    );
  });

  it('says in the badge that nobody looked at an approval', () => {
    const auto = row({
      decided_by_rule: true,
      auto_approved_reason: 'native_tool_approvals_off',
    });
    expect(caseDecision(auto)).to.deep.equal({
      label: 'Auto-approved',
      tone: '',
    });
    expect(caseApprover(auto)).to.equal(
      'Approved by a setting, nobody looked at it'
    );
    expect(
      caseApprover(row({ decided_by_rule: true, decided_by_ai: true }))
    ).to.equal('Approved by the AI approver');
    expect(caseDecision(row({ ...auto, did_not_run: true })).label).to.equal(
      'Approved, did not run'
    );
  });

  it('words cases with the outcome and who decided', () => {
    expect(caseDecision(row()).label).to.equal('Approved');
    expect(caseDecision(row({ did_not_run: true }))).to.deep.equal({
      label: 'Approved, did not run',
      tone: 'warn',
    });
    expect(caseDecision(row({ awaiting_poll: true })).label).to.equal(
      'Approved, not run yet'
    );
    expect(caseDecision(row({ status: 'pending' }))).to.deep.equal({
      label: 'Held',
      tone: 'warn',
    });
    expect(caseDecision(row({ status: 'declined' }))).to.deep.equal({
      label: 'Denied',
      tone: 'bad',
    });
    expect(caseDecision(row({ status: 'expired' })).label).to.equal(
      'Not answered'
    );
    expect(
      caseDecision(row({ status: 'expired', local_prompt: 'unknown' }))
    ).to.deep.equal({ label: 'Not answered in Preloop', tone: '' });
    expect(
      caseDecision(row({ status: 'expired', local_prompt: 'ran' })).label
    ).to.equal('Allowed in the terminal');
    expect(caseSentence(row(), 'Example Agent')).to.equal(
      'Example Agent asked to run read_customer on billing.'
    );
    expect(
      caseSentence(row({ summary: 'Read a customer record' }), 'X')
    ).to.equal('Read a customer record.');
    expect(caseApprover(row({ approver: 'Jane Doe' }))).to.equal('Jane Doe');
    expect(caseApprover(row({ approver_hidden: true }))).to.equal(
      'An approver'
    );
    expect(caseApprover(row({ status: 'pending' }))).to.equal(
      'Waiting for an approver'
    );
    expect(caseApprover(row({ decided_by_rule: true }))).to.equal(
      'Decided by a rule'
    );
  });
});
