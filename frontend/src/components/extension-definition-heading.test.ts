import { fixture, html, expect, waitUntil, nextFrame } from '@open-wc/testing';
import { ConsoleReadCache } from '../console-read-cache';
import type { ConsoleSession } from '../console-session';
import { setConsoleSession } from '../console-session';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type RecordedCall,
} from '../test-helpers/capability-api';
import { path } from './extension-evidence';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import './extension-definition';
import '../views/authed/settings/extension-detail-view';

const key = {
  agent_kind: 'claude_code',
  extension_kind: 'skill' as const,
  extension_id: 'lookup',
};
const review = (devices: number, delivered: number, id: string) => ({
  ...key,
  extension_id: id,
  revision: 1,
  evidence_revision: 'a'.repeat(64),
  devices: Array.from({ length: devices }, (_, i) => 'device-' + i),
  installations: devices,
  sessions: 0,
  seats: 1,
  hashes: [],
  files: [],
  versions: [],
  scopes: [],
  sources: [],
  decidable: true,
  failures: [],
  delivered,
  denial: { status: 'will_block' },
  approval: null,
});

describe('Extension detail header', () => {
  let session: ConsoleSession, api: MockApi | undefined;
  let restoreDelay: (() => void) | undefined;
  beforeEach(() => {
    signInForTest();
    session = {
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
  });
  afterEach(() => {
    session.cache.dispose();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    restoreDelay?.();
    restoreDelay = undefined;
    api?.restore();
    api = undefined;
    (document.activeElement as HTMLElement | null)?.blur();
  });
  function serve(devices: number, delivered: number, delay = 0): void {
    api?.restore();
    api = mockApi({
      routes: [
        {
          path: '/api/v1' + path,
          body: ({ search }: RecordedCall) =>
            new URLSearchParams(search).get('view') === 'review'
              ? review(
                  devices,
                  delivered,
                  new URLSearchParams(search).get('extension_id')!
                )
              : { items: [], nextCursor: null },
        },
      ],
    });
    if (!delay) return;
    const inner = window.fetch;
    window.fetch = (...args: Parameters<typeof fetch>) =>
      new Promise<void>((r) => setTimeout(r, delay)).then(() => inner(...args));
    restoreDelay = () => {
      window.fetch = inner;
    };
  }
  async function state(devices: number, delivered: number): Promise<string> {
    serve(devices, delivered);
    const el = await fixture(
      html`<extension-definition
        .session=${session}
        .identity=${{ ...key, extension_id: 'n' + devices }}
      ></extension-definition>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () => !root.querySelector('header .page-state sl-skeleton')
    );
    return root
      .querySelector('header .page-state')!
      .textContent!.replace(/\s+/g, ' ');
  }

  it('counts devices and receipts for zero, one and many', async () => {
    const none = await state(0, 0);
    expect(none).to.contain('0 devices');
    expect(none).not.to.contain('receipt');
    const one = await state(1, 1);
    expect(one).to.contain('1 device ·');
    expect(one).to.contain('1 current settings receipt');
    expect(one).not.to.contain('receipts');
    expect(one).not.to.contain('1 devices');
    const many = await state(6, 4);
    expect(many).to.contain('6 devices');
    expect(many).to.contain('4 current settings receipts');
  });

  it('moves cold focus to the heading before a delayed reply', async () => {
    serve(1, 1, 200);
    const el = await fixture(
      html`<extension-definition
        .session=${session}
        .identity=${key}
      ></extension-definition>`
    );
    const h1 = el.shadowRoot!.querySelector('h1')!;
    await waitUntil(() => el.shadowRoot!.activeElement === h1);
    expect(el.shadowRoot!.querySelector('header .page-state sl-skeleton')).to
      .exist;
  });

  it('keeps focus a person already moved', async () => {
    serve(1, 1);
    const outside = await fixture<HTMLButtonElement>(
      html`<button>Elsewhere</button>`
    );
    outside.focus();
    const el = await fixture(
      html`<extension-definition
        .session=${session}
        .identity=${key}
      ></extension-definition>`
    );
    await nextFrame();
    await nextFrame();
    expect(document.activeElement).to.equal(outside);
    expect(el.shadowRoot!.activeElement).to.equal(null);
  });

  it('moves cold focus to the heading through the old alias', async () => {
    serve(1, 1);
    setNewConsoleForTest(true);
    setConsoleSession(session);
    const el = document.createElement(
      'extension-detail-view'
    ) as HTMLElement & {
      location?: unknown;
      updateComplete: Promise<unknown>;
    };
    el.location = {
      params: {
        agentKind: key.agent_kind,
        extensionKind: key.extension_kind,
        extensionId: key.extension_id,
      },
    };
    await fixture(html`<div>${el}</div>`);
    const definition = await waitUntil(
      () => el.shadowRoot?.querySelector('extension-definition'),
      'definition rendered'
    ).then(() => el.shadowRoot!.querySelector('extension-definition')!);
    const h1 = await waitUntil(
      () => definition.shadowRoot?.querySelector('h1'),
      'heading rendered'
    ).then(() => definition.shadowRoot!.querySelector('h1')!);
    await waitUntil(() => definition.shadowRoot!.activeElement === h1);
  });
});
