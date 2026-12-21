import { expect } from '@open-wc/testing';
import { render } from 'lit';
import * as onboarding from './onboard-agents';
import * as rules from './write-rule';
import * as extensions from './extension-directory';
import * as coverage from '../views/authed/device-coverage';
import * as optimization from './session-case-optimization';
import * as review from './review-setup';
import * as find from './console-launchers';

describe('New console choices and evidence', () => {
  it('only defaults to a unique enabled connection', () => {
    const org = { id: 'one', name: 'Example', enabled: true };
    expect(onboarding.defaultConnection([org])).to.equal('one');
    expect(onboarding.defaultConnection([{ ...org, enabled: false }])).to.equal(
      ''
    );
    expect(onboarding.defaultConnection([org, { ...org, id: 'two' }])).to.equal(
      ''
    );
  });
  it('keeps proposals and undecided calls on hold', () => {
    expect(rules.callAction('approved', true)).to.equal('allow');
    expect(rules.callAction('approved', false)).to.equal('require_approval');
    expect(rules.callAction('pending', true)).to.equal('require_approval');
  });
  it('keeps the controlling refusal visible when a hold cannot apply', () => {
    const div = document.createElement('div');
    render(
      rules.proposedEffect(
        { outcome: 'blocked', reason: 'Tool excluded' },
        'require_approval'
      ),
      div
    );
    expect(div.textContent)
      .to.include('Tool excluded')
      .and.include('cannot send');
  });
  it('explains absent inventory and load reports separately', () => {
    expect(extensions.reportingHint([{ versions: [], loaded: null }]))
      .to.include('version')
      .and.include('Claude Code');
    expect(
      extensions.reportingHint([
        { versions: ['1'], loaded: { seats: 0, last_loaded_at: null } },
      ])
    ).to.equal('');
  });
  it('distinguishes findings from assignable repairs', () => {
    expect(coverage.repairStatus(3)).to.include('3 open findings');
    expect(coverage.repairStatus(null)).not.to.include('findings');
  });
  it('uses the server fit only for an oversized range with a usable prefix', () => {
    const scope = {
      too_large: true,
      fits_through: 8,
      selection: { first: 1, through: 100 },
    };
    expect(optimization.initialThrough(scope)).to.equal(8);
    expect(optimization.initialThrough({ ...scope, fits_through: 0 })).to.equal(
      undefined
    );
    expect(
      optimization.initialThrough({ ...scope, too_large: false })
    ).to.equal(undefined);
  });
  it('counts hidden trackers once and keeps eligible Bitbucket hosts', () => {
    const host = {
      id: 'a',
      name: 'Example',
      tracker_type: 'bitbucket',
      is_active: true,
      is_valid: true,
    };
    const result = review.reviewTrackers([
      host,
      { ...host, is_active: false, is_valid: false },
      { ...host, is_valid: false },
      { ...host, tracker_type: 'jira' },
    ]);
    expect(result.visible).to.deep.equal([host]);
    expect(result.summary)
      .to.include('3 hidden')
      .and.include('1 inactive')
      .and.include('1 invalid')
      .and.include('1 not a code host');
  });
  it('adds context only to displayed team results', () => {
    const row = {
      label: 'Teams',
      href: '/console/people/teams',
      detail: 'People',
    };
    expect(find.resultDetail(row)).to.include('Account teams');
    expect(
      find.resultDetail({
        ...row,
        href: '/docs/guide/approvals/teams/',
        excerpt: 'Microsoft Teams notifications',
      })
    ).to.include('Account teams');
    expect(
      find.resultDetail({ ...row, href: '/docs/microsoft-teams' })
    ).to.include('Microsoft Teams');
    expect(find.resultDetail({ ...row, href: '/docs/general' })).to.equal(
      'People'
    );
  });
});
