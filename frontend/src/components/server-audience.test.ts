import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { audienceChoice, matchesAudience } from './server-audience';

describe('Personal server directory', () => {
  it('keeps hidden independent of sharing', () => {
    for (const only_me of [false, true]) {
      const row = { only_me, hidden: true };
      expect(matchesAudience(row, 'visible')).to.equal(false);
      expect(matchesAudience(row, 'hidden')).to.equal(true);
      row.hidden = false;
      expect(matchesAudience(row, 'team')).to.equal(!only_me);
      expect(matchesAudience(row, 'mine')).to.equal(only_me);
    }
  });

  it('starts on team and explains administrator visibility', async () => {
    let mine = false;
    const host = await fixture(
      html`<section>${audienceChoice(false, (v) => (mine = v))}</section>`
    );
    const group = host.querySelector('sl-radio-group')!;
    expect(group.value).to.equal('team');
    group.value = 'mine';
    group.dispatchEvent(new Event('sl-change'));
    expect(mine).to.equal(true);
    const personal = await fixture(
      html`<section>${audienceChoice(mine, () => undefined)}</section>`
    );
    expect(personal.textContent).to.contain('last use');
    expect(personal.textContent).to.contain('cannot use your credentials');
  });

  it('reviews dependencies before committing an audience change', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes: unknown[] = [];
    const fetch = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (init?.method === 'PUT') {
        writes.push(JSON.parse(String(init.body)));
        return Response.json({ only_me: true });
      }
      if (url.endsWith('/audience'))
        return Response.json({
          only_me: false,
          revision: 'reviewed',
          rules: ['read (deny)'],
          sets: ['Reports'],
          flows: ['Daily'],
          agents: ['Personal'],
        });
      return Response.json({
        admin: false,
        servers: [
          {
            id: 'server',
            name: 'Documents',
            owned: true,
            only_me: false,
            hidden: false,
          },
        ],
      });
    });
    try {
      const host = await fixture(html`<server-audience></server-audience>`);
      const root = host.shadowRoot!;
      const click = async (label: string) => {
        const button = () =>
          Array.from(root.querySelectorAll('sl-button')).find(
            (b) => b.textContent?.trim() === label
          );
        await waitUntil(() => !!button());
        button()!.click();
      };
      await click('Manage servers');
      await click('Make private…');
      await waitUntil(() => root.textContent!.includes('read (deny)'));
      for (const text of ['Reports', 'Daily', 'Personal', 'will lose access']) {
        expect(root.textContent).to.contain(text);
      }
      expect(writes).to.be.empty;
      await click('Make private');
      await waitUntil(() => writes.length === 1);
      expect(writes).to.deep.equal([{ only_me: true, revision: 'reviewed' }]);
      await waitUntil(() => root.textContent!.includes('Hide servers'));
    } finally {
      fetch.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
