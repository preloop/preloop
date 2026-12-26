import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './code-protection-preview';
import type { CodeProtectionPreview } from './code-protection-preview';

const choices = {
  subjects: [
    { kind: 'member', id: 'user-1', name: 'Jordan' },
    { kind: 'key', id: 'key-2', name: 'Release key' },
    { kind: 'client', id: 'user-1:client:desktop', name: 'Desktop' },
    { kind: 'agent', id: 'agent-3', name: 'Deploy agent' },
  ],
};
const preview = {
  scope: 'saved',
  outcome: 'approval_required',
  controlling: { key: 'policy', detail: 'Changes need review' },
  stages: [],
  assignments: [{ tool_set_name: 'Production' }],
  credential: {
    upstream: { mode: 'service', auth_type: 'bearer', credential_kind: 'key' },
  },
  approval_route: { workflow_id: 'wf', workflow_name: 'Platform team' },
  rule: { description: 'Review writes', priority: 2 },
  unknowns: [],
};
const held = {
  profile: 'cloudflare',
  complete: true,
  redacted: false,
  reason: '',
  requests: [
    { method: 'GET', path: '/zones', resolved: true },
    { method: 'PUT', path: '/zones/example', resolved: true },
  ],
  preview,
};

async function panel() {
  const el = await fixture<CodeProtectionPreview>(
    html`<code-protection-preview
      .toolId=${'server/execute'}
      .toolName=${'cloudflare_execute'}
      profile="cloudflare"
    ></code-protection-preview>`
  );
  const root = el.shadowRoot!;
  const text = () => root.textContent!.replace(/\s+/g, ' ');
  const open = async () => {
    root.querySelector('summary')!.click();
    await waitUntil(() => !!root.querySelector('select'));
  };
  const select = async (index: number) => {
    const picker = root.querySelector('select')!;
    picker.value = String(index);
    picker.dispatchEvent(new Event('change'));
    await el.updateComplete;
  };
  const script = async (index: number) => {
    root.querySelectorAll<HTMLButtonElement>('.examples button')[index].click();
    await el.updateComplete;
  };
  const edit = async (src: string) => {
    const editor = root.querySelector('textarea')!;
    editor.value = src;
    editor.dispatchEvent(new Event('input'));
    await el.updateComplete;
  };
  const test = () => root.querySelector<HTMLElement>('sl-button')!.click();
  return { el, root, text, open, select, script, edit, test };
}

describe('upstream code protection preview', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'sample-token'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('tests the original upstream tool only on request, with the public key identifier', async () => {
    const request = sinon.stub(window, 'fetch');
    request.onFirstCall().resolves(Response.json(choices));
    request.onSecondCall().resolves(Response.json(held));
    const p = await panel();
    expect(request.called).to.be.false;
    await p.open();
    await p.select(1);
    await p.script(2);
    expect(request.callCount).to.equal(1);
    expect(String(request.firstCall.args[0])).to.include(
      'include_keys=true&subjects_only=true'
    );
    const source = p.root.querySelector('textarea')!.value;
    expect(source).to.contain('cloudflare.request');
    expect(source).to.contain('PUT');
    p.test();
    await waitUntil(() => p.text().includes('Needs approval'));
    const [url, init] = request.secondCall.args;
    expect(String(url)).to.equal('/api/v1/effective-access/inspect');
    expect(init?.method).to.equal('POST');
    expect(JSON.parse(String(init?.body))).to.deep.equal({
      tool_id: 'server/execute',
      subject: { kind: 'key', id: 'key-2' },
      source,
    });
    for (const phrase of [
      'Release key',
      'whole script waits',
      'Review writes',
      'dedicated bearer token',
      'Platform team',
      'Production',
      'Detected in source',
      'PUT /zones/example',
    ])
      expect(p.text()).to.contain(phrase);
    await p.select(0);
    expect(p.text()).not.to.contain('Platform team');
    expect(request.callCount).to.equal(2);
  });

  it('ignores a superseded result and discards pasted source on a tool change', async () => {
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const request = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json(choices));
    request.onSecondCall().returns(pending);
    const p = await panel();
    await p.open();
    await p.select(2);
    await p.edit('async () => 1');
    p.test();
    await waitUntil(() => request.callCount === 2);
    expect(
      JSON.parse(String(request.secondCall.args[1]?.body)).subject.id
    ).to.equal('user-1:client:desktop');
    await p.edit('async () => 2');
    expect(request.secondCall.args[1]?.signal?.aborted).to.be.true;
    finish(Response.json(held));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(p.text()).not.to.contain('Needs approval');
    p.el.toolId = 'next/execute';
    await waitUntil(
      () => request.callCount === 3 && !!p.root.querySelector('textarea')
    );
    expect(p.root.querySelector('textarea')!.value).to.equal('');
    expect(p.root.querySelector('select')!.value).to.equal('-1');
  });

  it('distinguishes hidden evidence, limited coverage and an unconfirmed approval route', async () => {
    const request = sinon.stub(window, 'fetch');
    request.onFirstCall().resolves(Response.json(choices));
    request.onSecondCall().resolves(
      Response.json({
        ...held,
        redacted: true,
        preview: { ...preview, approval_route: null },
      })
    );
    request.onThirdCall().resolves(
      Response.json({
        ...held,
        profile: 'unsupported',
        preview: {
          ...preview,
          outcome: 'blocked',
          controlling: { key: 'credential', detail: 'Missing sign-in' },
        },
      })
    );
    const p = await panel();
    await p.open();
    await p.select(3);
    await p.script(4);
    p.test();
    await waitUntil(() => p.text().includes('hidden by policy'));
    expect(p.text()).not.to.contain('/zones/example');
    expect(p.text()).to.contain('Approval route unconfirmed');
    await p.script(3);
    p.test();
    await waitUntil(() => p.text().includes('Whole script only'));
    expect(p.text()).to.contain('Missing sign-in');
    expect(p.text()).not.to.contain('Detected in source');
  });

  it('warns when the saved policy allows incomplete inspection and clears on logout', async () => {
    const request = sinon.stub(window, 'fetch');
    request.onFirstCall().resolves(Response.json(choices));
    request.onSecondCall().resolves(
      Response.json({
        ...held,
        requests: [],
        complete: false,
        reason: 'Unknown HTTP method',
        preview: { ...preview, outcome: 'allowed', controlling: null },
      })
    );
    const p = await panel();
    await p.open();
    await p.select(0);
    await p.script(4);
    p.test();
    await waitUntil(() => p.text().includes('Unknown HTTP method'));
    expect(p.text()).to.contain('unverified code');
    window.dispatchEvent(new CustomEvent('auth-change'));
    await p.el.updateComplete;
    expect(p.root.querySelector('textarea')).to.equal(null);
    expect(p.text()).not.to.contain('Jordan');
  });

  it('does not silently truncate large scripts or echo error bodies', async () => {
    const request = sinon.stub(window, 'fetch');
    request.onFirstCall().resolves(Response.json(choices));
    request
      .onSecondCall()
      .resolves(new Response('private-error', { status: 422 }));
    const p = await panel();
    await p.open();
    await p.select(0);
    await p.edit('x'.repeat(8193));
    expect(p.text()).to.contain('8,192');
    expect(
      p.root.querySelector('sl-button')!.hasAttribute('disabled')
    ).to.equal(true);
    expect(request.callCount).to.equal(1);
    await p.edit('async () => 1');
    p.test();
    await waitUntil(() => p.text().includes('remove any secrets'));
    expect(p.text()).not.to.contain('private-error');
  });
  it('handles a changed tool and removes all caller data when access is revoked', async () => {
    const request = sinon.stub(window, 'fetch');
    request.onFirstCall().resolves(Response.json(choices));
    request.onSecondCall().resolves(new Response('internal', { status: 409 }));
    request.onThirdCall().resolves(new Response('denied', { status: 403 }));
    const p = await panel();
    await p.open();
    await p.select(0);
    await p.script(1);
    p.test();
    await waitUntil(() => p.text().includes('tool inputs changed'));
    expect(p.text()).not.to.contain('internal');
    p.test();
    await waitUntil(() => p.text().includes('administrator'));
    expect(p.root.querySelector('textarea')).to.equal(null);
    expect(p.text()).not.to.contain('Jordan');
    expect(request.callCount).to.equal(3);
  });
});
