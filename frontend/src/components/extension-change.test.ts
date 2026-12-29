import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type { InboxRow } from '../console-inbox-item';
import type { ExtensionContent } from '../extension-content-api';
import {
  extensionRow,
  hashOf,
  storedText,
} from '../test-helpers/extension-row';
import type { DiscoveryEvidence } from '../utils/extension-step';
import './extension-change';
import type { ExtensionChange } from './extension-change';

describe('extension-change', () => {
  const mount = async (
    row: InboxRow,
    stored: Record<string, ExtensionContent>
  ): Promise<{ el: ExtensionChange; reads: string[] }> => {
    const reads: string[] = [];
    const el = await fixture<ExtensionChange>(
      html`<extension-change
        .row=${row}
        .loader=${async (_: string, hash: string) => {
          reads.push(hash);
          return stored[hash] ?? null;
        }}
      ></extension-change>`
    );
    await waitUntil(() => !el.shadowRoot!.querySelector('[aria-busy]'));
    await el.updateComplete;
    return { el, reads };
  };
  const text = (el: ExtensionChange) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('shows the lines that differ from the version approved last', async () => {
    const { el, reads } = await mount(extensionRow(1), {
      [hashOf(1)]: storedText(hashOf(1), '# Notes\nRun new.sh\n'),
      [hashOf(9)]: storedText(hashOf(9), '# Notes\nRun old.sh\n'),
    });
    expect(reads.sort()).to.deep.equal([hashOf(1), hashOf(9)]);
    const lines = (type: string) =>
      [...el.shadowRoot!.querySelectorAll(`.lines .${type}`)].map(
        (line) => line.textContent
      );
    expect(lines('added')).to.deep.equal(['+ Run new.sh']);
    expect(lines('removed')).to.deep.equal(['- Run old.sh']);
    expect(text(el)).to.contain('1 file changed since the version approved on');
  });

  it('shows the whole text when nothing was approved before', async () => {
    const { el, reads } = await mount(extensionRow(1, { change: 'new' }), {
      [hashOf(1)]: storedText(hashOf(1), '# Notes\n<img src=x>\n'),
    });
    expect(reads).to.deep.equal([hashOf(1)]);
    expect(text(el)).to.contain('Nothing of it was approved before');
    expect(text(el)).to.contain('<img src=x>');
    expect(el.shadowRoot!.querySelector('img')).to.equal(null);
  });

  it('writes hidden characters out', async () => {
    const { el } = await mount(extensionRow(1, { change: 'new' }), {
      [hashOf(1)]: storedText(hashOf(1), 'safe\u202Eevil\n'),
    });
    expect(text(el)).not.to.contain('\u202E');
  });

  it('says when a change sits inside a removed secret', async () => {
    const { el } = await mount(extensionRow(1), {
      [hashOf(1)]: storedText(hashOf(1), 'token: [removed]\n'),
      [hashOf(9)]: storedText(hashOf(9), 'token: [removed]\n'),
    });
    expect(text(el)).to.contain('changed inside a value the device removed');
  });

  it('says what cannot be read, and reads nothing when there is nothing', async () => {
    const none: Partial<DiscoveryEvidence> = {
      extension_kind: 'mcp_server',
      text: { state: 'none', stored: 0, entries: 0, withheld: 0, reason: null },
    };
    const { el, reads } = await mount(extensionRow(1, none), {});
    expect(reads).to.deep.equal([]);
    expect(text(el)).to.contain('An MCP server has no text to read');
  });

  it('keeps a long file short until the rest is asked for', async () => {
    const long = Array.from({ length: 60 }, (_, n) => `line ${n}`).join('\n');
    const { el } = await mount(extensionRow(1, { change: 'new' }), {
      [hashOf(1)]: storedText(hashOf(1), long),
    });
    expect(el.shadowRoot!.querySelectorAll('.lines > div')).to.have.length(40);
    const more = el.shadowRoot!.querySelector('button')!;
    expect(more.textContent).to.contain('Show 20 more lines');
    more.click();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll('.lines > div')).to.have.length(60);
  });

  it('offers a retry when the text could not be loaded', async () => {
    const el = await fixture<ExtensionChange>(
      html`<extension-change
        .row=${extensionRow(1)}
        .loader=${async () => {
          throw new Error('unavailable');
        }}
      ></extension-change>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[role="alert"]'));
    expect(text(el)).to.contain('Could not load what changed');
  });
});
