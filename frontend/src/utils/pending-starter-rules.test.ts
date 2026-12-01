import { expect } from '@open-wc/testing';

import {
  clearPendingStarterRules,
  pendingStarterRules,
  savePendingStarterRules,
} from './pending-starter-rules';

describe('pending starter rules', () => {
  afterEach(() => sessionStorage.clear());

  it('keeps choices per server until they are cleared', () => {
    savePendingStarterRules('a', ['refunds-need-approval']);
    savePendingStarterRules('b', ['reads-allowed']);
    clearPendingStarterRules('a');
    expect(pendingStarterRules()).to.deep.equal({ b: ['reads-allowed'] });
    savePendingStarterRules('b', []);
    expect(pendingStarterRules()).to.deep.equal({});
  });
});
