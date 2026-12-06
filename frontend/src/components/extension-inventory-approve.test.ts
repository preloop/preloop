import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './extension-inventory';
import type { ExtensionInventory } from './extension-inventory';
import type { ApproveDialogOptions } from './extension-approve-dialog';
import type {
  ApproveOptions,
  ExtensionAggregate,
  ExtensionPage,
} from '../extension-inventory-api';

const H1 = 'sha256:' + '1'.repeat(64);
const H2 = 'sha256:' + '2'.repeat(64);

const row = (extra: Partial<ExtensionAggregate>): ExtensionAggregate => ({
  agent_kind: 'claude_code',
  extension_kind: 'skill',
  extension_id: 'review',
  device_count: 2,
  versions: [],
  source_kinds: ['local'],
  approval_state: 'unknown',
  effective_state: 'unknown',
  content_hashes: [
    { content_hash: H1, status: 'ok', device_count: 1, pinned: false },
    { content_hash: H2, status: 'ok', device_count: 1, pinned: false },
    { content_hash: null, status: 'too_large', device_count: 1, pinned: false },
  ],
  ...extra,
});

interface Calls {
  asked: ApproveDialogOptions[];
  updates: [string, string | undefined, ApproveOptions | undefined][];
}

async function mount(
  item: ExtensionAggregate,
  answer: Awaited<ReturnType<ExtensionInventory['approveAsker']>>
): Promise<[ExtensionInventory, Calls]> {
  const calls: Calls = { asked: [], updates: [] };
  const page: ExtensionPage = {
    items: [item],
    next_cursor: null,
    completeness: 'complete',
  };
  const element = await fixture<ExtensionInventory>(
    html`<extension-inventory
      .loader=${async () => page}
      .accessLoader=${async () => ({ view: true, manage: true })}
      .statusLoader=${async () => Promise.reject(new Error('no status'))}
      .modeLoader=${async () => 'block'}
      .approveAsker=${async (options: ApproveDialogOptions) => {
        calls.asked.push(options);
        return answer;
      }}
      .updater=${async (
        _row: unknown,
        state: string,
        hash?: string,
        options?: ApproveOptions
      ) => {
        calls.updates.push([state, hash, options]);
      }}
    ></extension-inventory>`
  );
  await waitUntil(() => !!element.shadowRoot?.querySelector('.footer'));
  return [element, calls];
}

function choose(element: ExtensionInventory, value: string): void {
  const select = element.shadowRoot!.querySelector(
    'sl-select[aria-label="Approval for review"]'
  ) as HTMLElement & { value: string };
  select.value = value;
  select.dispatchEvent(new CustomEvent('sl-change'));
}

describe('extension inventory approve pins content', () => {
  // protects=D-1203-04 a: Approve lists the hashes it pins; fails_when=the
  // select writes a name approval without asking, or a null bucket is listed;
  // no_claim=the server pins, stubbed here.
  it('asks with the reported hashes and approves exact content', async () => {
    const [element, calls] = await mount(row({}), {
      scope: 'exact',
      note: null,
      keepExistingPins: false,
    });
    choose(element, 'approved');
    await waitUntil(() => calls.updates.length === 1);
    expect(calls.asked[0].hashes).to.deep.equal([H1, H2]);
    expect(calls.asked[0].hasPins).to.equal(false);
    expect(calls.updates[0]).to.deep.equal([
      'approved',
      undefined,
      { contentScope: 'exact', keepExistingPins: false },
    ]);
  });

  it('approves every matching extension after selecting beyond the loaded page', async () => {
    const saved: string[][] = [];
    const el = await fixture<ExtensionInventory>(
      html`<extension-inventory
        .accessLoader=${async () => ({ view: true, manage: true })}
        .statusLoader=${async () => Promise.reject(new Error('no status'))}
        .modeLoader=${async () => 'block'}
        .loader=${async ({ cursor }: { cursor?: string }) => ({
          items: [row({ extension_id: cursor ? 'second' : 'first' })],
          next_cursor: cursor ? null : 'next',
          completeness: 'complete',
        })}
        .confirmBulk=${async () => true}
        .bulkUpdater=${async (rows: ExtensionAggregate[]) => {
          saved.push(rows.map((item) => item.extension_id));
        }}
      ></extension-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('.bulk input'));
    root.querySelector<HTMLInputElement>('.bulk input')!.click();
    await el.updateComplete;
    const button = () => [
      ...root.querySelectorAll<HTMLElement>('.bulk sl-button'),
    ];
    button()
      .find((item) => item.textContent?.includes('Select all matching'))!
      .click();
    await waitUntil(() =>
      root.querySelector('.bulk')?.textContent?.includes('2 selected')
    );
    button()
      .find((item) => item.textContent?.includes('Approve selected'))!
      .click();
    await waitUntil(() => saved.length === 1);
    expect(saved).to.deep.equal([['first', 'second']]);
  });

  it('records any version with its reason, and nothing when cancelled', async () => {
    const [element, calls] = await mount(row({}), {
      scope: 'any',
      note: 'Vendor-signed',
      keepExistingPins: false,
    });
    choose(element, 'approved');
    await waitUntil(() => calls.updates.length === 1);
    expect(calls.updates[0][2]).to.deep.equal({
      contentScope: 'any',
      note: 'Vendor-signed',
      keepExistingPins: false,
    });
    const [cancelled, none] = await mount(row({}), null);
    choose(cancelled, 'approved');
    await waitUntil(() => none.asked.length === 1);
    await cancelled.updateComplete;
    expect(none.updates).to.deep.equal([]);
  });

  // protects=any version and pre-pinning approvals are shown distinctly;
  // fails_when=they read as plain Approved or Pin current content is missing.
  it('labels any-version approvals and pins a legacy one in one click', async () => {
    const [anyRow] = await mount(
      row({
        approval_state: 'approved',
        effective_state: 'approved',
        approval_mode: 'any_version',
      }),
      null
    );
    expect(
      anyRow.shadowRoot!.querySelector('.approval-mode')?.textContent?.trim()
    ).to.equal('Any version');
    expect(anyRow.shadowRoot!.querySelector('.pin-current')).to.equal(null);

    const [legacy, calls] = await mount(
      row({
        approval_state: 'approved',
        effective_state: 'approved',
        approval_mode: 'legacy_any_version',
      }),
      { scope: 'exact', note: null, keepExistingPins: false }
    );
    expect(
      legacy.shadowRoot!.querySelector('.approval-mode')?.textContent?.trim()
    ).to.equal('Approved (any version, from before pinning)');
    legacy.shadowRoot!.querySelector<HTMLElement>('.pin-current')!.click();
    await waitUntil(() => calls.updates.length === 1);
    expect(calls.asked[0].pinOnly).to.equal(true);
    expect(calls.updates[0][2]).to.deep.include({ contentScope: 'exact' });
  });

  it('shows changed content as Changed since approval', async () => {
    const [element] = await mount(
      row({
        approval_state: 'approved',
        effective_state: 'content_changed',
        approval_mode: 'pinned',
        pin_count: 1,
      }),
      null
    );
    expect(
      element.shadowRoot!.querySelector('.content-changed')?.textContent?.trim()
    ).to.equal('Changed since approval');
    // The badge says what the account's mode does with the change, in a
    // tooltip a keyboard reaches (the badge is focusable).
    const tip = () =>
      element.shadowRoot!.querySelector('.content-changed-tip')!;
    await waitUntil(() => tip().getAttribute('content')?.includes('Block'));
    expect(tip().getAttribute('content')).to.contain(
      'refused until someone reviews it, on agents with the Preloop hook installed'
    );
    expect(
      element
        .shadowRoot!.querySelector('.content-changed')!
        .getAttribute('tabindex')
    ).to.equal('0');
  });
});
