import { expect } from '@open-wc/testing';
import {
  callLabel,
  inboxToolLabel,
  setBuiltinPrefix,
  toolLabel,
} from './tool-label';
import { searchRank } from './tools-organisation';

describe('Exposed tool labels', () => {
  afterEach(() => {
    setBuiltinPrefix(false);
    localStorage.removeItem('accessToken');
  });

  it('only prefixes built-ins for the current membership and never twice', () => {
    localStorage.setItem('accessToken', 'membership-one');
    const tool = { name: 'search', source: 'builtin', is_enabled: true };
    expect(toolLabel(tool)).to.equal('search');
    setBuiltinPrefix(true);
    expect(toolLabel(tool)).to.equal('preloop_search');
    expect(searchRank(tool, 'preloop_search')).to.equal(0);
    expect(searchRank(tool, 'search')).to.not.equal(null);
    expect(toolLabel({ ...tool, name: 'preloop_search' })).to.equal(
      'preloop_search'
    );
    for (const source of ['agent', 'mcp', 'http'])
      expect(toolLabel({ ...tool, source })).to.equal('search');
    expect(tool.name).to.equal('search');
    localStorage.setItem('accessToken', 'membership-two');
    expect(toolLabel(tool)).to.equal('search');
  });

  it('uses the recorded origin on audit, approval and inbox rows', () => {
    localStorage.setItem('accessToken', 'membership');
    setBuiltinPrefix(true);
    const call = { tool_name: 'search', server_name: 'preloop-mcp' };
    expect(callLabel(call)).to.equal('preloop_search');
    expect(callLabel({ ...call, tool_source: 'mcp' })).to.equal('search');
    expect(callLabel({ tool_name: 'search' })).to.equal('search');
    expect(inboxToolLabel({ tool: 'search', tool_source: 'builtin' })).to.equal(
      'preloop_search'
    );
    setBuiltinPrefix(false);
    expect(callLabel(call)).to.equal('search');
  });
});
