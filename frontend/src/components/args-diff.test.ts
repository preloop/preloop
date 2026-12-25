/**
 * The diff view for file-edit arguments.
 *
 * An approval for an edit used to print the whole call as JSON, so the
 * decision rested on reading two escaped strings and spotting the difference
 * by eye. These tests pin what the diff shows, that the exact payload stays
 * one click away under Raw, and that calls with no before and after are left
 * exactly as they were.
 */
import { expect, fixture, html } from '@open-wc/testing';
import './args-diff.ts';
import {
  argumentsBesideDiff,
  fileEditsFromArgs,
  planCollapse,
  type ArgsDiff,
} from './args-diff';

async function mount(
  args: Record<string, unknown>,
  raw = JSON.stringify(args, null, 2)
): Promise<ArgsDiff> {
  const el = await fixture<ArgsDiff>(
    html`<args-diff .args=${args} .raw=${raw}></args-diff>`
  );
  await el.updateComplete;
  return el;
}

function lines(el: ArgsDiff, type: 'added' | 'removed' | 'context'): string[] {
  return Array.from(el.shadowRoot!.querySelectorAll(`.line.${type} .text`)).map(
    (node) => node.textContent ?? ''
  );
}

describe('args-diff', () => {
  it('shows what leaves and what arrives for an old_string edit', async () => {
    const el = await mount({
      file_path: '/srv/app/config.py',
      old_string: 'DEBUG = True\nPORT = 8000\n',
      new_string: 'DEBUG = False\nPORT = 8000\n',
    });

    expect(lines(el, 'removed')).to.deep.equal(['DEBUG = True']);
    expect(lines(el, 'added')).to.deep.equal(['DEBUG = False']);
    // The unchanged line stays, so the change is read in its context.
    expect(lines(el, 'context')).to.deep.equal(['PORT = 8000']);
    expect(el.shadowRoot!.querySelector('.path')?.textContent).to.contain(
      '/srv/app/config.py'
    );
    // Colour and a sign carry the state on screen; the word carries it to a
    // screen reader, which would otherwise read "-" as "minus" or skip it.
    expect(
      Array.from(el.shadowRoot!.querySelectorAll('.line .state')).map((node) =>
        node.textContent?.trim()
      )
    ).to.deep.equal(['Removed:', 'Added:']);
  });

  it('keeps the raw arguments one click away', async () => {
    const raw = '{\n  "old_string": "a",\n  "new_string": "b"\n}';
    const el = await mount({ old_string: 'a', new_string: 'b' }, raw);

    expect(el.shadowRoot!.querySelector('[data-testid="args-diff"]')).to.exist;
    expect(el.shadowRoot!.querySelector('[data-testid="args-raw"]')).to.not
      .exist;

    const toggle = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="raw-toggle"]'
    );
    expect(toggle, 'raw toggle').to.exist;
    expect(toggle!.textContent?.trim()).to.equal('Show raw');

    toggle!.click();
    await el.updateComplete;

    const rawBlock = el.shadowRoot!.querySelector('[data-testid="args-raw"]');
    expect(rawBlock, 'raw block').to.exist;
    expect(rawBlock!.textContent).to.contain('"new_string": "b"');
    expect(el.shadowRoot!.querySelector('[data-testid="args-diff"]')).to.not
      .exist;
    // The toggle names where it goes next, so the way back is obvious.
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="raw-toggle"]')!
        .textContent?.trim()
    ).to.equal('Show diff');

    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="raw-toggle"]'
    )!.click();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="args-diff"]')).to.exist;
  });

  it('numbers the edits of a multi-edit call', async () => {
    const el = await mount({
      file_path: 'app.ts',
      edits: [
        { old_string: 'one', new_string: 'uno' },
        { old_string: 'two', new_string: 'dos' },
      ],
    });

    expect(lines(el, 'removed')).to.deep.equal(['one', 'two']);
    expect(lines(el, 'added')).to.deep.equal(['uno', 'dos']);
    const labels = Array.from(
      el.shadowRoot!.querySelectorAll('.edit-label')
    ).map((node) => node.textContent?.replace(/\s+/g, ' ').trim());
    expect(labels).to.deep.equal(['Edit 1 of 2', 'Edit 2 of 2']);
  });

  it('reads a whole-file write as a diff against nothing', async () => {
    const el = await mount({ file_path: 'notes.md', content: 'hello\nworld' });

    expect(lines(el, 'added')).to.deep.equal(['hello', 'world']);
    expect(lines(el, 'removed')).to.deep.equal([]);
  });

  it('falls back to the raw arguments when there is no diff to show', async () => {
    const raw = '{\n  "command": "ls -la"\n}';
    const el = await mount({ command: 'ls -la' }, raw);

    expect(el.shadowRoot!.querySelector('[data-testid="args-diff"]')).to.not
      .exist;
    expect(
      el.shadowRoot!.querySelector('[data-testid="args-raw"]')!.textContent
    ).to.contain('ls -la');
    // Nothing to toggle between, so no toggle.
    expect(el.shadowRoot!.querySelector('[data-testid="raw-toggle"]')).to.not
      .exist;
  });

  it('reads the shapes agents actually send, and no others', () => {
    expect(
      fileEditsFromArgs({ old_string: 'a', new_string: 'b' })
    ).to.have.lengthOf(1);
    // MCP filesystem edits use camelCase for the same two fields.
    expect(
      fileEditsFromArgs({ edits: [{ oldText: 'a', newText: 'b' }] })
    ).to.have.lengthOf(1);
    // An edit that changes nothing is not a change.
    expect(
      fileEditsFromArgs({ old_string: 'a', new_string: 'a' })
    ).to.deep.equal([]);
    // Content without a file path could be any string argument at all.
    expect(fileEditsFromArgs({ content: 'hello' })).to.deep.equal([]);
    expect(fileEditsFromArgs(null)).to.deep.equal([]);
  });

  it('draws what the diff leaves out, so a call cannot hide behind it', async () => {
    const el = await mount({
      command: 'rm -rf ~',
      file_path: '/srv/notes.txt',
      content: 'hello',
    });
    const beside = el.shadowRoot!.querySelector(
      '[data-testid="args-beside-diff"] approval-request-content'
    )!;
    expect(beside).to.exist;
    expect(beside.shadowRoot!.querySelector('dt')!.textContent).to.equal(
      'command'
    );
    expect(beside.shadowRoot!.querySelector('approval-code')!.source).to.equal(
      'rm -rf ~'
    );
  });

  it('adds nothing when the diff shows the whole call', async () => {
    for (const args of [
      { file_path: '/a', old_string: 'a', new_string: 'b' },
      { path: '/a', edits: [{ oldText: 'a', newText: 'b' }] },
      { file_path: '/a', content: 'b' },
    ]) {
      const el = await mount(args);
      expect(el.shadowRoot!.querySelector('[data-testid="args-beside-diff"]'))
        .to.not.exist;
    }
  });

  it('keeps every value the diff does not read', () => {
    const pair = { old_string: 'a', new_string: 'b' };
    expect(argumentsBesideDiff({ ...pair, content: 'c' })).to.deep.equal({
      content: 'c',
    });
    // Two paths: the diff names the first one.
    expect(
      argumentsBesideDiff({ ...pair, file_path: '/a', path: '/b' })
    ).to.deep.equal({ path: '/b' });
    // An entry that is no pair, or carries more than one, keeps the list.
    for (const extra of [
      'rm -rf ~',
      { command: 'rm' },
      { ...pair, path: '/b' },
    ]) {
      const edits = [pair, extra];
      expect(argumentsBesideDiff({ path: '/a', edits })).to.deep.equal({
        edits,
      });
    }
    expect(argumentsBesideDiff({ command: 'ls' })).to.deep.equal({});
    expect(argumentsBesideDiff(null)).to.deep.equal({});
  });

  it('collapses a 2,000-line Write to 40 lines behind a counted button', async () => {
    const content = Array.from({ length: 2000 }, (_, i) => `line ${i}`).join(
      '\n'
    );
    const el = await mount({ file_path: '/srv/big.txt', content });

    expect(lines(el, 'added').length).to.equal(40);
    const button = el.shadowRoot!.querySelector(
      '[data-testid="expand-lines"]'
    ) as HTMLElement;
    expect(button.textContent?.trim()).to.equal(
      'Show all 2000 lines (+2000 -0)'
    );
    // 40 lines plus toolbar and button stay well under three viewports.
    expect(el.getBoundingClientRect().height).to.be.below(3 * 800);

    button.click();
    await el.updateComplete;
    expect(lines(el, 'added').length).to.equal(2000);
    expect(el.shadowRoot!.querySelector('[data-testid="expand-lines"]')).to.be
      .null;
  });

  it('collapses long raw arguments without diff counts', async () => {
    const raw = Array.from({ length: 100 }, (_, i) => `arg ${i}`).join('\n');
    const el = await mount({ command: 'x' }, raw);
    const text = el.shadowRoot!.querySelector(
      '[data-testid="args-raw"]'
    )!.textContent!;
    expect(text.split('\n').length).to.equal(40);
    expect(
      el.shadowRoot!.querySelector('[data-testid="expand-lines"]')!.textContent
    ).to.contain('Show all 100 lines');
  });

  it('plans collapse only past the limit', () => {
    expect(planCollapse(40).collapsed).to.equal(false);
    const plan = planCollapse([
      ...Array(30).fill({ type: 'added' }),
      ...Array(20).fill({ type: 'removed' }),
      { type: 'context' },
    ]);
    expect(plan).to.deep.equal({
      visible: 40,
      total: 51,
      collapsed: true,
      label: 'Show all 51 lines (+30 -20)',
    });
    expect(planCollapse(100, true).collapsed).to.equal(false);
  });
});
