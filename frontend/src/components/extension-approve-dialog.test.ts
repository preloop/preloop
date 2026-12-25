import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type { ChangedContentMode } from '../compliance-settings';
import './extension-approve-dialog';
import type { ExtensionApproveDialog } from './extension-approve-dialog';

const H1 = 'sha256:' + '1'.repeat(64);
const H2 = 'sha256:' + '2'.repeat(64);

async function open(
  options: Parameters<ExtensionApproveDialog['ask']>[0],
  mode: ChangedContentMode = 'warn'
): Promise<
  [ExtensionApproveDialog, ReturnType<ExtensionApproveDialog['ask']>]
> {
  const el = await fixture<ExtensionApproveDialog>(
    html`<extension-approve-dialog></extension-approve-dialog>`
  );
  el.modeLoader = async () => mode;
  const answer = el.ask(options);
  await waitUntil(() => el.mode !== undefined);
  await el.updateComplete;
  return [el, answer];
}

describe('extension approve dialog', () => {
  // protects=Approve lists what it pins and pins by default; fails_when=the
  // hashes are not shown or the default is any version; no_claim=none.
  it('lists the hashes Approve pins and returns exact by default', async () => {
    const [el, answer] = await open({ name: 'review', hashes: [H1, H2] });
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Pins 2 versions devices report now');
    const codes = el.shadowRoot!.querySelectorAll('.hashes code');
    expect([...codes].map((c) => c.getAttribute('title'))).to.deep.equal([
      H1,
      H2,
    ]);
    expect(el.shadowRoot!.querySelector('.keep')).to.equal(null);
    el.confirm();
    expect(await answer).to.deep.equal({
      scope: 'exact',
      note: null,
      keepExistingPins: false,
    });
  });

  // protects=a person can tell the contents apart; fails_when=only hashes
  // are listed; no_claim=a failed read still lists the hashes.
  it('names the version and devices behind each hash', async () => {
    const el = await fixture<ExtensionApproveDialog>(
      html`<extension-approve-dialog></extension-approve-dialog>`
    );
    el.modeLoader = async () => 'warn';
    el.contentLoader = async () => [
      {
        content_hash: H1,
        versions: ['1.4.0'],
        device_count: 3,
        device: null,
        last_seen_at: new Date().toISOString(),
      },
      {
        content_hash: H2,
        versions: [],
        device_count: 1,
        device: 'abc123abc123',
        last_seen_at: new Date().toISOString(),
      },
    ];
    const extension = {
      agent_kind: 'claude_code',
      extension_kind: 'skill' as const,
      extension_id: 'review',
    };
    void el.ask({ name: 'review', hashes: [H1, H2], extension });
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Version 1.4.0')
    );
    const items = [...el.shadowRoot!.querySelectorAll('.hashes li')].map((li) =>
      li.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(items[0]).to.contain('Version 1.4.0 · 3 devices · last reported');
    expect(items[1]).to.contain('No version reported · Device abc123abc123');
    el.contentLoader = async () => Promise.reject(new Error('down'));
    void el.ask({ name: 'review', hashes: [H1], extension });
    await new Promise((resolve) => setTimeout(resolve));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll('.hashes code').length).to.equal(1);
  });

  // protects=nothing to pin is stated, not hidden; fails_when=an empty list
  // reads as approving everything; no_claim=none.
  it('says the first reported content will need review when none exists', async () => {
    const [el] = await open({ name: 'review', hashes: [] });
    expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.contain(
      'The first content any device reports is not approved.'
    );
  });

  // protects=the dialog states what a changed version does under the
  // account's mode and links to the setting; fails_when=it promises review
  // while Warn lets the change run; no_claim=the hook's own enforcement.
  for (const [mode, says] of [
    [
      'warn',
      'set to Warn: a changed version still runs. You are notified; it is not stopped.',
    ],
    [
      'block',
      'set to Block: a changed version is refused until someone reviews it, on agents with the Preloop hook installed.',
    ],
    [
      'record',
      'set to Record: a changed version still runs and is only listed.',
    ],
    ['runs', 'Runtime denial is off: a changed version still runs'],
    [null, 'depends on the Unapproved extensions setting'],
  ] as const) {
    it(`states what a changed version does under ${mode ?? 'an unknown mode'}`, async () => {
      for (const hashes of [[H1], []]) {
        const [el] = await open(
          { name: 'review', hashes, kind: 'skill' },
          mode
        );
        const line = el.shadowRoot!.querySelector(
          '[data-testid="changed-consequence"]'
        )!;
        const text = line.textContent!.replace(/\s+/g, ' ');
        expect(text).to.contain(says);
        expect(text).not.to.contain('will need review');
        expect(line.querySelector('a')!.getAttribute('href')).to.equal(
          '/console/settings/compliance#policy-extensions'
        );
      }
    });
  }

  it('accepts any version without a reason', async () => {
    const [el, answer] = await open({ name: 'review', hashes: [H1] });
    el.scope = 'any';
    el.confirm();
    expect(await answer).to.deep.equal({
      scope: 'any',
      note: null,
      keepExistingPins: false,
    });
  });

  it('preserves an optional reason', async () => {
    const [el, answer] = await open({ name: 'review', hashes: [H1] });
    el.scope = 'any';
    el.reason = ' Vendor-signed ';
    el.confirm();
    expect(await answer).to.deep.equal({
      scope: 'any',
      note: 'Vendor-signed',
      keepExistingPins: false,
    });
  });

  // protects=keep both versions is an explicit choice; fails_when=it is
  // offered without pins or ignored; no_claim=none.
  it('offers to keep older pins only when some exist', async () => {
    const [el, answer] = await open({
      name: 'review',
      hashes: [H2],
      hasPins: true,
    });
    expect(el.shadowRoot!.querySelector('.keep')).to.exist;
    el.keep = true;
    el.confirm();
    expect((await answer)?.keepExistingPins).to.equal(true);
  });

  it('resolves null on cancel', async () => {
    const [el, answer] = await open({ name: 'review', hashes: [H1] });
    el.cancel();
    expect(await answer).to.equal(null);
  });

  // protects=Block is claimed only for kinds the hook compares by content;
  // fails_when=a changed MCP server, plugin or hook reads as refused under
  // Block while it still runs; no_claim=the hook's own matching.
  for (const [kind, says] of [
    [
      'mcp_server',
      'an MCP server is matched by name: a changed version still runs.',
    ],
    ['plugin', 'Block does not check a changed plugin: it still runs.'],
    ['hook', 'Block does not check a changed hook: it still runs.'],
  ] as const) {
    it(`does not promise a refusal for a changed ${kind} under Block`, async () => {
      const [el] = await open({ name: 'thing', hashes: [H1], kind }, 'block');
      const text = el
        .shadowRoot!.querySelector('[data-testid="changed-consequence"]')!
        .textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain(says);
      expect(text).not.to.contain('refused');
    });
  }
});
