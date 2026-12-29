import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type { SlButton, SlDialog, SlTextarea } from '@shoelace-style/shoelace';
import sinon from 'sinon';
import './connection-note';
import type { ConnectionNote } from './connection-note';

const PATH = '/account/connection-note';

describe('Note for agents', () => {
  let saved = '';
  let writes: unknown[] = [];
  let reads = 0;
  let fail = false;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    saved = 'Search Archive for meeting notes.';
    writes = [];
    reads = 0;
    fail = false;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (!url.includes(PATH)) return Response.json({});
      if (fail) return new Response('{}', { status: 500 });
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body));
        writes.push(body);
        saved = body.note.trim();
      } else reads++;
      return Response.json({ note: saved, max_length: 2000 });
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  const root = (node: ConnectionNote) => node.shadowRoot!;
  const field = (node: ConnectionNote) =>
    root(node).querySelector<SlTextarea>('sl-textarea');
  const saveButton = (node: ConnectionNote) =>
    root(node).querySelector<SlButton>('sl-button[variant="primary"]')!;
  const text = (node: ConnectionNote) =>
    root(node).querySelector('sl-dialog')!.textContent!.replace(/\s+/g, ' ');
  const type = async (node: ConnectionNote, value: string) => {
    field(node)!.value = value;
    field(node)!.dispatchEvent(new CustomEvent('sl-input'));
    await node.updateComplete;
  };
  const opened = async () => {
    const node = await fixture<ConnectionNote>(
      html`<connection-note></connection-note>`
    );
    expect(reads).to.equal(0);
    root(node).querySelector('sl-button')!.click();
    return node;
  };

  it('shows the note, its limit, an example and who can read it', async () => {
    const node = await opened();
    await waitUntil(() => field(node));
    expect(field(node)!.value).to.equal(saved);
    expect(field(node)!.maxlength).to.equal(2000);
    expect(text(node)).to.contain('33 of 2,000 characters');
    expect(text(node)).to.contain('Example:');
    expect(text(node)).to.contain('when they reconnect');
    expect(text(node)).to.contain('do not put secrets in it');
    expect(saveButton(node).disabled).to.be.true;
  });

  it('saves an edit and keeps it after a failure', async () => {
    const node = await opened();
    await waitUntil(() => field(node));
    await type(node, 'Use Recorder. ');
    fail = true;
    saveButton(node).click();
    await waitUntil(() => text(node).includes('Could not save the note'));
    expect(field(node)!.value).to.equal('Use Recorder. ');
    fail = false;
    saveButton(node).click();
    await waitUntil(() => text(node).includes('Saved.'));
    expect(writes).to.deep.equal([{ note: 'Use Recorder. ' }]);
    expect(field(node)!.value).to.equal('Use Recorder.');
    await type(node, '');
    saveButton(node).click();
    await waitUntil(() => text(node).includes('Note removed.'));
  });

  it('offers a retry instead of an empty editor when loading fails', async () => {
    fail = true;
    const node = await opened();
    await waitUntil(() => text(node).includes('Could not load the note'));
    expect(field(node)).to.be.null;
    fail = false;
    root(node).querySelector<SlButton>('[role="alert"] sl-button')!.click();
    await waitUntil(() => field(node)?.value === saved);
  });

  it('keeps an unsaved note when the backdrop is clicked', async () => {
    const node = await opened();
    await waitUntil(() => field(node));
    const dialog = root(node).querySelector<SlDialog>('sl-dialog')!;
    const close = () =>
      dialog.dispatchEvent(
        new CustomEvent('sl-request-close', {
          cancelable: true,
          detail: { source: 'overlay' },
        })
      );
    expect(close()).to.be.true;
    await type(node, 'Draft');
    expect(close()).to.be.false;
  });
});
