import { expect, waitUntil } from '@open-wc/testing';
import { LitElement, html } from 'lit';
import { FormDraft } from '../controllers/form-draft';
import { invalidateApiCaches, signOut } from '../api';
import { memberToken } from '../test-helpers/member-token';
import {
  claimDrafts,
  dropDraft,
  LEFT_OUT,
  openFormAddress,
  plainAddress,
  readDraft,
  withoutSecrets,
  writeDraft,
} from './form-drafts';

class DraftHost extends LitElement {
  static properties = { text: { state: true } };
  declare text: string;
  draft = new FormDraft<{ text: string }>(this, {
    kind: 'test',
    read: () => (this.text ? { text: this.text } : undefined),
    address: () => '/console/rules?dialog=write',
  });
  constructor() {
    super();
    this.text = '';
  }
  open(): void {
    this.text = this.draft.begin('new')?.text ?? '';
  }
  render() {
    return html`${this.draft.notice(() => {
      this.draft.finish();
      this.text = '';
      this.requestUpdate();
    })}`;
  }
}
customElements.define('draft-host', DraftHost);

const mount = async (): Promise<DraftHost> => {
  const host = document.createElement('draft-host') as DraftHost;
  document.body.append(host);
  host.open();
  await host.updateComplete;
  return host;
};

describe('form drafts', () => {
  let fetchStub: typeof window.fetch;
  beforeEach(() => {
    sessionStorage.clear();
    localStorage.setItem('accessToken', memberToken(1));
    fetchStub = window.fetch;
    window.fetch = async () => new Response('{}');
  });
  afterEach(() => {
    window.fetch = fetchStub;
    document.querySelectorAll('draft-host').forEach((e) => e.remove());
    localStorage.clear();
    sessionStorage.clear();
  });

  it('puts typed text back after the form was closed', async () => {
    const first = await mount();
    first.text = 'Ask before refunds';
    await first.updateComplete;
    first.remove();
    const second = await mount();
    expect(second.text).to.equal('Ask before refunds');
    expect(second.shadowRoot!.textContent).to.contain('Your draft is back.');
    second.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
    await second.updateComplete;
    expect(second.text).to.equal('');
    expect(readDraft('test', 'new')).to.equal(undefined);
  });

  it('says that a closed form keeps its draft, away from the page buttons', async () => {
    const host = await mount();
    host.text = 'Ask before refunds';
    await host.updateComplete;
    host.draft.setAside();
    const toast = document.querySelector<HTMLElement>('sl-alert')!;
    expect(toast.textContent).to.contain('Your draft is kept.');
    await waitUntil(() => toast.getBoundingClientRect().height > 0);
    const box = toast.getBoundingClientRect();
    expect(box.bottom).to.be.greaterThan(innerHeight - 40);
    expect(box.top).to.be.greaterThan(innerHeight / 2);
    toast.remove();
    const empty = await mount();
    empty.draft.finish();
    empty.draft.setAside();
    expect(document.querySelector('sl-alert')).to.equal(null);
  });

  it('stores nothing for a form nobody typed in, or after a save', async () => {
    const host = await mount();
    expect(sessionStorage.length).to.equal(0);
    host.text = 'x';
    await host.updateComplete;
    host.draft.finish();
    host.text = 'y';
    await host.updateComplete;
    expect(sessionStorage.length).to.equal(0);
  });

  it('survives a session that ends, for the same person only', async () => {
    const host = await mount();
    host.text = 'mine';
    await host.updateComplete;
    await signOut({
      serverSignOut: false,
      rememberLocation: true,
      navigate: () => undefined,
    });
    expect(localStorage.getItem('loginRedirect')).to.equal(
      '/console/rules?dialog=write'
    );
    // Nothing is written while nobody is signed in.
    host.text = '';
    await host.updateComplete;
    localStorage.setItem('accessToken', memberToken(2));
    invalidateApiCaches();
    expect(readDraft('test', 'new')?.data).to.deep.equal({ text: 'mine' });

    localStorage.setItem('accessToken', memberToken(3, 'somebody-else'));
    invalidateApiCaches();
    expect(sessionStorage.getItem('form-draft:v1:test:new')).to.equal(null);
  });

  it('keeps a draft away from another account and from delegation', () => {
    writeDraft('test', 'new', { text: 'mine' });
    localStorage.setItem('accessToken', memberToken(1, 'member', 'other'));
    expect(readDraft('test', 'new')).to.equal(undefined);
    localStorage.setItem('accessToken', memberToken(1));
    writeDraft('test', 'new', { text: 'mine' });
    localStorage.setItem(
      'accessToken',
      'x.' +
        btoa(
          JSON.stringify({
            sub: 'member',
            account_id: 'account',
            impersonated_by: 'support',
          })
        ) +
        '.x'
    );
    expect(readDraft('test', 'new')).to.equal(undefined);
  });

  it('removes every draft when a person signs out', async () => {
    writeDraft('test', 'new', { text: 'mine' });
    claimDrafts();
    sessionStorage.setItem('flow-creation:[]', '{}');
    sessionStorage.setItem('preloop.rule.v3:x', '{}');
    await signOut({ navigate: () => undefined, assign: () => undefined });
    expect(
      Object.keys(sessionStorage).filter((key) => /draft|flow|rule/.test(key))
    ).to.deep.equal([]);
  });

  it('removes the flow and rule page drafts of a previous person', () => {
    claimDrafts();
    sessionStorage.setItem('flow-creation:[]', '{}');
    localStorage.setItem('accessToken', memberToken(2));
    invalidateApiCaches();
    expect(sessionStorage.getItem('flow-creation:[]')).to.equal('{}');
    localStorage.setItem('accessToken', memberToken(2, 'somebody-else'));
    invalidateApiCaches();
    expect(sessionStorage.getItem('flow-creation:[]')).to.equal(null);
  });

  it('never stores secrets, keys or credentials', () => {
    // Synthetic values, assembled so that no scanner takes them for real.
    const secrets = [
      'sk-' + 'test0123456789abcdef',
      'ghp_' + '0123456789abcdefghij',
      'xoxb-' + '0123456789-abcdef',
      'Bearer ' + 'abc123def456ghi789',
      'https://user:' + 'hunter22@example.test/mcp',
      'https://hooks.slack.com/' + 'services/T0/B0/zzz',
      '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----',
      '"password": ' + '"correct-horse"',
    ];
    for (const secret of secrets) {
      writeDraft('test', 'new', { note: 'before ' + secret + ' after' });
      const raw = sessionStorage.getItem('form-draft:v1:test:new')!;
      expect(raw, secret).to.not.contain(secret.slice(-9, -1));
      expect(raw).to.contain(LEFT_OUT);
      expect(readDraft('test', 'new')!.leftOut).to.equal(true);
    }
    writeDraft('test', 'new', {
      name: 'n',
      bearer_token: 'one',
      oauth: { client_secret: 'two', api_key: 'three', webhook_url: 'four' },
    });
    expect(readDraft('test', 'new')!.data).to.deep.equal({
      name: 'n',
      oauth: {},
    });
    dropDraft('test', 'new');
  });

  it('leaves ordinary words alone', () => {
    for (const text of [
      'Basic authentication for the sk-learn-pipelines tool',
      'args.currency == "gbp" && args.max_tokens > 1000',
    ])
      expect(withoutSecrets({ text })).to.deep.equal({
        data: { text },
        leftOut: false,
      });
  });

  it('keeps an address only when it cannot carry a credential', () => {
    expect(plainAddress('https://mcp.example.test/mcp')).to.equal(
      'https://mcp.example.test/mcp'
    );
    for (const address of [
      'https://mcp.example.test/mcp?key=abc',
      'https://a:b@mcp.example.test/',
      'https://mcp.example.test/#abc',
    ])
      expect(plainAddress(address)).to.equal('');
  });

  it('writes nothing for a credential that names nobody', () => {
    localStorage.setItem('accessToken', 'opaque');
    expect(writeDraft('test', 'new', { text: 'x' })).to.equal(false);
    expect(sessionStorage.length).to.equal(0);
    expect(openFormAddress()).to.deep.equal({ address: '', kept: false });
  });
});
