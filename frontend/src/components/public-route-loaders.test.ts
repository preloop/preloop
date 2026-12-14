import { expect } from '@open-wc/testing';
import { publicRouteLoaders } from './public-route-loaders';

describe('publicRouteLoaders', () => {
  it('defines each lazy public view under the tag its route renders', async () => {
    for (const [tag, load] of Object.entries(publicRouteLoaders)) {
      await load();
      expect(customElements.get(tag), tag).to.not.equal(undefined);
    }
  });
});
