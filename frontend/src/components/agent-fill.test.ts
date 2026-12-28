import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import { FILLED_MARK, openForm, startFill, stopFill } from './agent-fill';

/** The controls of a tracker form, as the console names them. */
async function trackerForm(name = ''): Promise<HTMLElement> {
  return fixture<HTMLElement>(
    html`<form data-agent-form="tracker.connect">
      <input data-agent-field="name" .value=${name} />
      <select data-agent-field="provider">
        <option value="">Choose</option>
        <option value="github">GitHub</option>
        <option value="gitlab">GitLab</option>
      </select>
      <input type="password" data-agent-field="token" />
      <button type="submit">Add tracker</button>
    </form>`
  );
}

const mark = (root: ParentNode, field: string): Element | null =>
  root.querySelector(`[data-agent-filled="${field}"]`);
const control = (root: ParentNode, field: string): HTMLInputElement =>
  root.querySelector(`[data-agent-field="${field}"]`)!;
const settle = (): Promise<void> =>
  new Promise((done) => setTimeout(done, 600));

describe('Filling an open form for the person', () => {
  afterEach(() => stopFill());

  it('fills named controls, marks each one and never submits', async () => {
    const root = await trackerForm();
    let sent = 0;
    root.addEventListener('submit', (event) => {
      event.preventDefault();
      sent++;
    });
    startFill('draft.tracker.connect', { provider: 'gitlab', name: 'Support' });
    expect(control(root, 'name').value).to.equal('Support');
    expect(control(root, 'provider').value).to.equal('gitlab');
    for (const field of ['name', 'provider'])
      expect(mark(root, field)!.textContent).to.equal(FILLED_MARK);
    await settle();
    expect(root.querySelectorAll('[data-agent-filled]')).to.have.length(2);
    expect(sent).to.equal(0);
  });

  it('never fills a secret or a field outside the registry', async () => {
    const root = await trackerForm();
    startFill('draft.tracker.connect', {
      token: 'synthetic-secret',
      url: 'https://example.com',
      name: 'Support',
    });
    // Even a registered name on a password control stays empty.
    const secret = control(root, 'token');
    secret.dataset.agentField = 'provider';
    root.querySelector('select')!.remove();
    startFill('draft.tracker.connect', { provider: 'github' });
    await settle();
    expect(secret.value).to.equal('');
    expect(root.textContent).not.to.contain('example.com');
  });

  it('keeps what the person entered before and after, and drops the mark on an edit', async () => {
    const root = await trackerForm('Their name');
    startFill('draft.tracker.connect', { provider: 'github', name: 'Support' });
    expect(control(root, 'name').value).to.equal('Their name');
    expect(mark(root, 'name')).to.equal(null);
    const provider = control(root, 'provider');
    provider.value = 'gitlab';
    provider.dispatchEvent(new Event('change', { bubbles: true }));
    expect(mark(root, 'provider')).to.equal(null);
    // A second step, or opening again, does not take the choice back.
    startFill('draft.tracker.connect', { provider: 'github', name: 'Support' });
    await settle();
    expect(provider.value).to.equal('gitlab');
    expect(mark(root, 'provider')).to.equal(null);
  });

  it('fills a control that a later part of the form shows', async () => {
    const root = await trackerForm();
    control(root, 'name').remove();
    startFill('draft.tracker.connect', { provider: 'github', name: 'Support' });
    const late = document.createElement('input');
    late.dataset.agentField = 'name';
    root.append(late);
    await waitUntil(() => late.value === 'Support');
    expect(mark(root, 'name')!.textContent).to.equal(FILLED_MARK);
  });

  it('gives a value again only to a control that asks for it', async () => {
    const root = await trackerForm();
    startFill('draft.tracker.connect', { name: 'Support' });
    for (const again of [false, true]) {
      const given: string[] = [];
      const later = Object.assign(document.createElement('div'), {
        fillFromAgent: (value: string) => given.push(value) > 0,
      });
      later.dataset.agentField = 'name';
      later.toggleAttribute('data-agent-again', again);
      control(root, 'name').replaceWith(later);
      await settle();
      expect(given).to.deep.equal(again ? ['Support'] : []);
    }
  });

  it('drops the values with the form and never carries them to another', async () => {
    const root = await trackerForm();
    startFill('draft.tracker.connect', { name: 'Support' });
    root.remove();
    await settle();
    const next = await trackerForm();
    await settle();
    expect(control(next, 'name').value).to.equal('');
    const other = await fixture<HTMLElement>(
      html`<form data-agent-form="model.add">
        <input data-agent-field="name" />
      </form>`
    );
    expect(control(other, 'name').value).to.equal('');
  });

  it('looks inside a form that is a component and keeps the mark with its field', async () => {
    const host = await fixture<HTMLElement>(
      html`<div data-agent-form="tracker.connect"></div>`
    );
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `<sl-input label="Name" data-agent-field="name"></sl-input>
      <sl-select label="Provider" data-agent-field="provider">
        <sl-option value="jira">Jira</sl-option></sl-select>`;
    await customElements.whenDefined('sl-select');
    expect(openForm('github.connect')).to.equal(host);
    startFill('draft.tracker.connect', { provider: 'jira', name: 'Support' });
    await waitUntil(() => control(root, 'provider').value === 'jira');
    await waitUntil(() => control(root, 'name').value === 'Support');
    expect((mark(root, 'name') as HTMLElement).slot).to.equal('help-text');
    expect(mark(root, 'name')!.parentElement).to.equal(control(root, 'name'));
  });

  it('chooses by id, never another object of the same name', async () => {
    const root = await fixture<HTMLElement>(
      html`<form data-agent-form="flow.create">
        <select data-agent-field="tracker">
          <option value="">Choose</option>
          <option value="one">Example</option>
          <option value="two">Example</option>
        </select>
      </form>`
    );
    startFill('draft.flow.create', { tracker: 'Example' }, { tracker: 'gone' });
    await settle();
    expect(control(root, 'tracker').value).to.equal('');
    startFill('draft.flow.create', { tracker: 'Example' }, { tracker: 'two' });
    expect(control(root, 'tracker').value).to.equal('two');
    expect(mark(root, 'tracker')!.textContent).to.equal(FILLED_MARK);
  });

  it('fills nothing for a choice the form does not have', async () => {
    const root = await trackerForm();
    startFill('draft.tracker.connect', { provider: 'jira' });
    await settle();
    expect(control(root, 'provider').value).to.equal('');
    expect(mark(root, 'provider')).to.equal(null);
  });
});
