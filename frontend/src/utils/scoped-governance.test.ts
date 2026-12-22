import { expect } from '@open-wc/testing';
import {
  normalizeScopedToolRules,
  serializeScopedToolRules,
} from './scoped-governance';

describe('Scoped governance', () => {
  it('keeps the tool rule identity, fallback and hold behavior on agent saves', () => {
    const rule = {
      id: '00000000-0000-4000-8000-000000000001',
      action: 'require_approval',
      source: 'mcp',
      inherit_on_miss: true,
      approval_behavior: 'every_call',
    };
    const saved = serializeScopedToolRules(
      normalizeScopedToolRules({ lookup: [rule, { action: 'deny' }] })
    );
    expect(saved.lookup[0]).to.include(rule);
    expect(saved.lookup[1]).not.to.have.property('id');
  });
});
