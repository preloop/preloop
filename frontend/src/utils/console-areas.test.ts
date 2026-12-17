import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  areaKey,
  readArea,
  displayArea,
  routeArea,
  AREA_PAGES,
  PAGES,
} from './console-areas';

describe('Console areas', () => {
  afterEach(() => sinon.restore());

  it('keeps full navigation by default and restores the preference on shared routes', () => {
    expect(displayArea('everything', '/console/tools')).to.equal('everything');
    expect(displayArea('tools', '/console/flows/executions/example')).to.equal(
      'factory'
    );
    expect(displayArea('tools', '/console/cost/gateway')).to.equal('models');
    for (const path of [
      'approvals',
      'settings/profile',
      'settings/emergency',
      'audit',
    ]) {
      expect(displayArea('tools', '/console/' + path)).to.equal('tools');
    }
  });

  it('maps focused links to their owning area except for shared activity', () => {
    for (const area of ['tools', 'models', 'factory'] as const) {
      for (const page of AREA_PAGES[area]) {
        const path = '/console/' + PAGES[page][2].split('?')[0];
        expect(routeArea(path), path).to.equal(
          page === 'activity' ? undefined : area
        );
      }
    }
    expect(routeArea('/console/tools-other')).to.be.undefined;
  });

  it('isolates preferences across accounts, users and impersonators', () => {
    const read = sinon.stub(Storage.prototype, 'getItem').returns(null);
    const normal = areaKey('first', 'viewer');
    expect(normal).not.to.equal(areaKey('second', 'viewer'));
    expect(normal).not.to.equal(areaKey('first', 'other'));
    read.returns(
      'sample.' +
        btoa(JSON.stringify({ impersonated_by: 'operator' })) +
        '.sample'
    );
    expect(areaKey('first', 'viewer')).not.to.equal(normal);
  });

  it('ignores malformed choices and handles unavailable storage', () => {
    const read = sinon.stub(Storage.prototype, 'getItem').returns('tools');
    expect(readArea('sample')).to.equal('tools');
    read.returns('constructor');
    expect(readArea('sample')).to.be.undefined;
    read.throws(new DOMException('Unavailable'));
    expect(readArea('sample')).to.be.undefined;
    expect(areaKey('first', 'viewer')).to.equal('');
  });
});
