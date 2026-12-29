import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import type { ApprovalEditForm } from '../types';
import {
  dropDraft,
  hasDraft,
  isEditRefusal,
  type ArgumentEditor,
} from './argument-editor';
import './argument-editor';
import './argument-changes';
import { changedLine, type ArgumentChanges } from './argument-changes';

const base: ApprovalEditForm = {
  request_id: 'req-1',
  arguments_version: 0,
  arguments: {
    to: 'all@example.com',
    amount: 240,
    urgent: false,
    tier: 'gold',
    tags: ['a'],
    body: 'Dear all,\nthanks.',
  },
  schema: {
    type: 'object',
    properties: {
      to: { type: 'string', description: 'Who gets it' },
      amount: { type: 'number' },
      urgent: { type: 'boolean' },
      tier: { enum: ['gold', 'silver'] },
      tags: { type: 'array' },
      body: { type: 'string' },
      cc: { type: 'string' },
    },
    required: ['to', 'amount', 'urgent', 'tier', 'tags', 'body'],
  },
};

describe('argument-editor', () => {
  let form: ApprovalEditForm;
  let fetchStub: sinon.SinonStub;
  let status = 200;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    form = structuredClone(base);
    status = 200;
    fetchStub = sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(
          JSON.stringify(status === 200 ? form : { detail: 'No.' }),
          {
            status,
            headers: { 'Content-Type': 'application/json' },
          }
        )
    );
  });

  afterEach(() => {
    fetchStub.restore();
    dropDraft('req-1');
  });

  const mount = async (): Promise<ArgumentEditor> => {
    const el = await fixture<ArgumentEditor>(
      html`<argument-editor request-id="req-1"></argument-editor>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-argument], .foot')
    );
    await el.updateComplete;
    return el;
  };
  const control = (el: ArgumentEditor, name: string) =>
    el.shadowRoot!.querySelector<HTMLInputElement>(
      `[data-argument="${name}"]`
    )!;
  const type = async (el: ArgumentEditor, name: string, value: string) => {
    const field = control(el, name);
    field.value = value;
    field.dispatchEvent(
      new Event(field.tagName === 'SELECT' ? 'change' : 'input')
    );
    await el.updateComplete;
  };
  const text = (el: Element) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim();

  it('shows each argument in a control of its type, with a name', async () => {
    const el = await mount();
    const tag = (name: string) => control(el, name).tagName.toLowerCase();
    expect(tag('to')).to.equal('input');
    expect(control(el, 'amount').inputMode).to.equal('decimal');
    expect(tag('urgent')).to.equal('select');
    expect(tag('tier')).to.equal('select');
    expect(tag('tags')).to.equal('textarea');
    expect(tag('body')).to.equal('textarea');
    for (const name of Object.keys(form.arguments)) {
      const field = control(el, name);
      expect(field.labels![0].textContent).to.equal(name);
    }
    expect(el.correction()).to.equal(null);
    await expect(el).to.be.accessible();
  });

  it('marks a change, shows the original beside it, and takes it back', async () => {
    const el = await mount();
    const seen: number[] = [];
    el.addEventListener('argument-edit', (event) =>
      seen.push((event as CustomEvent).detail.changed)
    );
    await type(el, 'to', 'jane@example.com');
    await type(el, 'urgent', 'true');
    await type(el, 'tags', '["b", {"c": 1}]');
    expect(seen).to.deep.equal([1, 2, 3]);
    const field = control(el, 'to').closest('.field')!;
    expect(field.textContent).to.contain('Changed');
    expect(field.textContent).to.contain('The agent sent');
    const was = control(el, 'to')
      .getAttribute('aria-describedby')!
      .split(' ')
      .map((id) => el.shadowRoot!.getElementById(id)!.textContent)
      .join(' ');
    expect(was).to.contain('all@example.com');
    expect(el.correction()).to.deep.equal({
      arguments_version: 0,
      edited_arguments: {
        to: 'jane@example.com',
        urgent: true,
        tags: ['b', { c: 1 }],
      },
      removed_arguments: [],
    });
    el.shadowRoot!.querySelector<HTMLElement>(
      '[aria-label="Undo the change of to"]'
    )!.click();
    await el.updateComplete;
    expect(control(el, 'to').value).to.equal('all@example.com');
    expect(seen.at(-1)).to.equal(2);
    await expect(el).to.be.accessible();
  });

  it('points at a value it cannot read and sends nothing', async () => {
    const el = await mount();
    await type(el, 'amount', 'a lot');
    expect(text(el)).not.to.contain('Enter a number');
    expect(el.correction()).to.equal(false);
    await waitUntil(
      () => el.shadowRoot!.activeElement === control(el, 'amount')
    );
    expect(control(el, 'amount').getAttribute('aria-invalid')).to.equal('true');
    expect(text(el)).to.contain('Enter a number');
  });

  it('leaves out and adds optional arguments only', async () => {
    form.arguments.cc = 'max@example.com';
    const el = await mount();
    expect(
      el.shadowRoot!.querySelector('[aria-label="Leave out to"]')
    ).to.equal(null);
    el.shadowRoot!.querySelector<HTMLElement>(
      '[aria-label="Leave out cc"]'
    )!.click();
    await el.updateComplete;
    expect(
      (el.correction() as { removed_arguments: string[] }).removed_arguments
    ).to.deep.equal(['cc']);
  });

  it('adds an argument the agent left out', async () => {
    const el = await mount();
    const add = el.shadowRoot!.querySelector<HTMLSelectElement>('[data-add]')!;
    add.value = add.options[1].value;
    add.dispatchEvent(new Event('change'));
    await el.updateComplete;
    await type(el, 'cc', 'jane@example.com');
    expect(
      (el.correction() as { edited_arguments: object }).edited_arguments
    ).to.deep.equal({ cc: 'jane@example.com' });
    expect(text(el)).to.contain('not set');
  });

  it('keeps the text beside the new value when somebody else changed the call', async () => {
    const el = await mount();
    await type(el, 'to', 'jane@example.com');
    form = structuredClone(base);
    form.arguments_version = 1;
    form.arguments.to = 'max@example.com';
    form.changes = [
      { name: 'to', before: 'all@example.com', after: 'max@example.com' },
    ];
    el.version = 1;
    await waitUntil(() => text(el).includes('while you were editing'));
    expect(control(el, 'to').value).to.equal('jane@example.com');
    const pair = control(el, 'to').closest('.field')!.textContent!;
    expect(pair).to.contain('all@example.com');
    expect(pair).to.contain('max@example.com');
    // Whoever pressed Approve at that moment had not read it yet.
    expect(el.correction()).to.equal(false);
    expect(
      (el.correction() as { arguments_version: number }).arguments_version
    ).to.equal(1);
  });

  it('keeps a correction when its row closes, until it is put away', async () => {
    let el = await mount();
    await type(el, 'to', 'jane@example.com');
    el.remove();
    expect(hasDraft('req-1')).to.equal(true);
    el = await mount();
    expect(control(el, 'to').value).to.equal('jane@example.com');
    el.shadowRoot!.querySelector<HTMLElement>('[data-close]')!.click();
    expect(hasDraft('req-1')).to.equal(false);
  });

  it('shows a correction that came too late to read and copy only', async () => {
    const open = await mount();
    await type(open, 'to', 'jane@example.com');
    open.remove();
    const el = await fixture<ArgumentEditor>(
      html`<argument-editor request-id="req-1" late></argument-editor>`
    );
    expect(text(el)).to.contain('They were not sent');
    expect(control(el, 'to').readOnly).to.equal(true);
    expect(control(el, 'to').value).to.equal('jane@example.com');
    expect(el.shadowRoot!.querySelector('[data-close]')).to.equal(null);
  });

  it('puts a refusal on the argument it names', async () => {
    const el = await mount();
    await type(el, 'tier', '1');
    el.refused({
      code: 'invalid_edit',
      argument: 'tier',
      message: 'silver is not for sale.',
    });
    await el.updateComplete;
    expect(control(el, 'tier').getAttribute('aria-invalid')).to.equal('true');
    expect(text(el)).to.contain('silver is not for sale.');
  });

  it('shows what stays, and why', async () => {
    form.arguments = { ref: 9007199254740992 };
    form.schema = { type: 'object', properties: { ref: { type: 'integer' } } };
    form.fixed = { ref: 'This number is too long to edit in a browser.' };
    const el = await mount();
    expect(control(el, 'ref')).to.equal(null);
    expect(text(el)).to.contain('too long to edit');
  });

  it('spells out hidden characters in a text', async () => {
    form.arguments.to = 'jane\u202e@example.com';
    const el = await mount();
    expect(text(el)).to.contain('jane\\u{202E}@example.com');
  });

  it('says why the arguments could not be read', async () => {
    status = 409;
    const el = await fixture<ArgumentEditor>(
      html`<argument-editor request-id="req-1"></argument-editor>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[role="alert"]'));
    expect(text(el)).to.contain('No.');
    expect(text(el)).to.contain('Try again');
  });

  for (const width of [390, 1280])
    it(`fits ${width} px with targets a finger can hit`, async () => {
      await setViewport({ width, height: 844 });
      try {
        form.arguments.to = 'x'.repeat(300);
        const el = await mount();
        await type(el, 'to', 'y'.repeat(300));
        expect(document.documentElement.scrollWidth).to.be.at.most(width);
        if (width < 768)
          for (const target of el.shadowRoot!.querySelectorAll(
            'input, select, button'
          ))
            expect(target.getBoundingClientRect().height).to.be.at.least(44);
      } finally {
        await setViewport({ width: 1280, height: 900 });
      }
    });

  it('knows the refusals that keep a request open', () => {
    expect(isEditRefusal({ code: 'denied_by_rule' })).to.equal(true);
    expect(isEditRefusal({ code: 'item_value_required' })).to.equal(false);
    expect(isEditRefusal(null)).to.equal(false);
  });
});

describe('argument-changes', () => {
  const changes = [
    { name: 'to', before: 'all@example.com', after: 'jane\u202e' },
  ];
  const history = [
    { version: 1, by_name: 'Jane Doe', at: '2026-12-29T10:00:00Z', changes },
  ];

  it('names who changed what, with both values', async () => {
    const el = await fixture<ArgumentChanges>(
      html`<argument-changes
        .changes=${changes}
        .history=${history}
      ></argument-changes>`
    );
    const text = el.shadowRoot!.textContent!;
    expect(text).to.contain('Jane Doe changed to');
    expect(text).to.contain('all@example.com');
    expect(text).to.contain('jane\\u{202E}');
    await expect(el).to.be.accessible();
  });

  it('does not name somebody the reader may not see', () => {
    expect(
      changedLine(changes, [{ version: 1, by_name: null, changes }])
    ).to.equal('An approver changed to');
    expect(changedLine([], history)).to.equal('');
  });
});
