import { expect } from '@open-wc/testing';
import { loadExtensionMode } from './extension-mode-api';
import {
  TEST_PROFILE,
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
} from './test-helpers/capability-api';

const POLICY = '/api/v1/agents/extension-policy/claude_code';
const FLEET = '/api/v1/fleet/settings';

const policy = (deny: boolean): MockRoute => ({
  path: POLICY,
  body: {
    revision: 1,
    marketplaces: [],
    options: { deny_unapproved_at_runtime: deny },
  },
});
const fleetRule = (enabled: boolean): MockRoute => ({
  path: FLEET,
  body: {
    schema_version: 1,
    rules: { unapproved_extension: { channels: { attention: true } } },
    unapproved_extension_enabled: enabled,
  },
});
const fleetViewer = { ...TEST_PROFILE, permissions: ['view_device_fleet'] };

describe('loadExtensionMode', () => {
  let api: MockApi;
  beforeEach(() => signInForTest());
  afterEach(() => {
    api?.restore();
    localStorage.clear();
  });

  // protects=the dialogs' mode matches Settings > Compliance; fails_when=a
  // branch maps policy and fleet rule to the wrong mode; no_claim=the
  // server's own enforcement.
  it('is Block when runtime denial is on, without reading the fleet rule', async () => {
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: fleetViewer,
      routes: [policy(true), fleetRule(true)],
    });
    expect(await loadExtensionMode()).to.equal('block');
    expect(api.callsTo(FLEET)).to.be.empty;
  });

  it('is Warn or Record from the fleet rule when denial is off', async () => {
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: fleetViewer,
      routes: [policy(false), fleetRule(true)],
    });
    expect(await loadExtensionMode()).to.equal('warn');
    api.restore();
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: fleetViewer,
      routes: [policy(false), fleetRule(false)],
    });
    expect(await loadExtensionMode()).to.equal('record');
  });

  it('says only that it runs when the fleet is absent or unreadable', async () => {
    api = mockApi({ routes: [policy(false)] });
    expect(await loadExtensionMode()).to.equal('runs');
    expect(api.callsTo(FLEET)).to.be.empty;
    api.restore();
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: fleetViewer,
      routes: [policy(false), { path: FLEET, status: 500, body: {} }],
    });
    expect(await loadExtensionMode()).to.equal('runs');
  });

  it('is unknown when the policy cannot be read', async () => {
    api = mockApi({ routes: [{ path: POLICY, status: 403, body: {} }] });
    expect(await loadExtensionMode()).to.equal(null);
  });
});
