import { expect } from '@open-wc/testing';

// The operator sections are their own slice; Home's routing needs none.
if (!customElements.get('dashboard-view'))
  customElements.define('dashboard-view', class extends HTMLElement {});

import { homeTabTarget } from './briefing-view';

const at = (pathname: string, search = '', hash = '') => ({
  pathname,
  search,
  hash,
});

describe('Home default tab', () => {
  it('opens Map only for an unqualified Home visit after opting in', () => {
    expect(homeTabTarget('map', at('/console'))).to.equal('/console/map');
    expect(homeTabTarget('map', at('/console/'))).to.equal('/console/map');
  });

  it('keeps Briefing when unset, inverse or explicitly chosen', () => {
    expect(homeTabTarget(null, at('/console'))).to.equal(null);
    expect(homeTabTarget('briefing', at('/console'))).to.equal(null);
  });

  it('lets an explicit URL win over the saved choice', () => {
    expect(homeTabTarget('map', at('/console', '?range=7d'))).to.equal(null);
    expect(homeTabTarget('map', at('/console', '', '#usage'))).to.equal(null);
    expect(homeTabTarget('map', at('/console/inbox'))).to.equal(null);
  });
});
