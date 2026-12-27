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
  forStorage,
  isSecretName,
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
    const samples = [
      'sk-' + 'test0123456789abcdef',
      'ghp_' + '0123456789abcdefghij',
      'xoxb-' + '0123456789-abcdef',
      'Bearer ' + 'abc123def456ghi789',
      'https://user:' + 'hunter22@example.test/mcp',
      'https://hooks.slack.com/' + 'services/T0/B0/zzz',
      '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----',
      '"password": ' + '"correct-horse"',
    ];
    for (const sample of samples) {
      writeDraft('test', 'new', { note: 'before ' + sample + ' after' });
      const raw = sessionStorage.getItem('form-draft:v1:test:new')!;
      expect(raw, sample).to.not.contain(sample.slice(-9, -1));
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

  it('drops the value beside a secret argument name', () => {
    writeDraft('test', 'new', {
      rows: [
        { field: 'password', operator: '==', value: 'hunter2' },
        { field: 'headers', key: 'authorization', value: 'hunter2' },
        { field: 'amount', operator: '>', value: '100' },
      ],
      matches: {
        clientSecret: { operator: 'contains', text: 'hunter2' },
        memo: { operator: 'contains', text: 'invoice' },
      },
      typed: { field: 'args.accessKey', argument: 'hunter2' },
    });
    const raw = sessionStorage.getItem('form-draft:v1:test:new')!;
    expect(raw).not.to.contain('hunter2');
    const stored = readDraft<Record<string, any>>('test', 'new')!;
    expect(stored.leftOut).to.equal(true);
    expect(stored.data.rows[0]).to.deep.equal({
      field: 'password',
      operator: '==',
      value: '',
    });
    expect(stored.data.rows[2].value).to.equal('100');
    // An exact comparison must not take the place of the chosen one.
    expect(stored.data.matches).to.deep.equal({
      clientSecret: { operator: 'contains', text: '' },
      memo: { operator: 'contains', text: 'invoice' },
    });
  });

  it('drops the text a condition compares a secret argument with', () => {
    for (const text of [
      'args.password == "hunter2"',
      'args.amount > 5 && args["password"] != "hunter2"',
      "args.login.clientSecret == 'hunter2'",
      'args.password.startsWith("hunter2")',
      'args.headers["Authorization"].contains("hunter2")',
      'args.access_key in ["hunter2", "other"]',
      'args.access_key in ["a]b", "hunter2"]',
      '"hunter2" == args.refreshToken',
      // Stored on every key press, so also before the quote is closed.
      'args.password == "hunter2',
      'args.password.contains("hunter2',
      'args.password in ["other", "hunter2',
      '{"clientSecret": "hunter2"}',
      'X-Api-Key: hunter2',
    ]) {
      const stored = forStorage({ text });
      expect(stored.data.text, text).not.to.contain('hunter2');
      expect(stored.data.text, text).to.contain(LEFT_OUT);
      expect(stored.leftOut).to.equal(true);
      // Storing a restored draft again changes nothing.
      expect(forStorage(stored.data).data).to.deep.equal(stored.data);
    }
  });

  it('knows a secret by its name in any spelling', () => {
    for (const name of [
      'password',
      'clientSecret',
      'client_secret',
      'accessKey',
      'access_key',
      'accessToken',
      'refreshToken',
      'accesstoken',
      'APIKey',
      'X-Api-Key',
      'headers.authorization',
      'args["privateKey"]',
      'credentials',
      'webhookUrl',
    ])
      expect(isSecretName(name), name).to.equal(true);
    for (const name of [
      'max_tokens',
      'maxTokens',
      'tokenizer',
      'secretary',
      'key',
      'keys',
      'monkey',
      'idempotency_key',
      'authorizationType',
      'webhook_config',
      'name',
    ])
      expect(isSecretName(name), name).to.equal(false);
  });

  it('reads a long text quickly', () => {
    const started = performance.now();
    forStorage({
      text: 'a'.repeat(100_000),
      path: 'a.'.repeat(50_000),
      open: 'password=["'.repeat(10_000),
    });
    expect(performance.now() - started).to.be.below(1000);
  });

  it('leaves ordinary words alone', () => {
    for (const text of [
      'args.password != "" && args.token == args.previous_token',
      'Ask first when there is a password in plaintext',
      'Basic authentication for the sk-learn-pipelines tool',
      'args.currency == "gbp" && args.max_tokens > 1000',
    ])
      expect(forStorage({ text })).to.deep.equal({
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
