import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { currentRelease, entryScript } from './console-release';

const page = (src: string): string =>
  `<!doctype html><script type="module" src="${src}"></script><body></body>`;
const parse = (text: string): Document =>
  new DOMParser().parseFromString(text, 'text/html');

describe('console release', () => {
  afterEach(() => sinon.restore());

  it('names a built console by its entry script', () => {
    expect(entryScript(parse(page('/assets/main-Ab_1-x.js')))).to.equal(
      '/assets/main-Ab_1-x.js'
    );
  });

  it('names nothing for a development build or another script', () => {
    expect(entryScript(parse(page('/src/main.ts')))).to.equal(undefined);
    expect(entryScript(parse(page('/assets/vendor-1.js')))).to.equal(undefined);
  });

  it('asks the server past the browser cache', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .resolves(new Response(page('/assets/main-new.js')));
    expect(await currentRelease()).to.equal('/assets/main-new.js');
    expect(fetch.firstCall.args[1]?.cache).to.equal('no-store');
  });

  it('says nothing when the server fails', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(new Response(page('/assets/main-new.js'), { status: 502 }));
    expect(await currentRelease()).to.equal(undefined);
  });
});
