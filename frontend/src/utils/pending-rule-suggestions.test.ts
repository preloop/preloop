import { expect } from '@open-wc/testing';

import {
  clearRuleSuggestions,
  pendingRuleSuggestions,
  rememberRuleSuggestions,
} from './pending-rule-suggestions';

describe('pending rule suggestions', () => {
  afterEach(() => sessionStorage.clear());

  it('remembers one server until it is cleared', () => {
    expect(pendingRuleSuggestions()).to.equal(null);
    rememberRuleSuggestions('server-1');
    expect(pendingRuleSuggestions()).to.equal('server-1');
    clearRuleSuggestions();
    expect(pendingRuleSuggestions()).to.equal(null);
  });
});
