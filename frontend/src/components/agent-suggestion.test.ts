import { expect, fixture, html } from '@open-wc/testing';
import {
  DRAFT_WAIT_MS,
  SUGGESTION_OPEN_EVENT,
  DESTINATIONS,
  checkSuggestion,
  clearDraft,
  formInProgress,
  offerDraft,
  requestOpen,
  takeDraft,
  type AgentSuggestion,
  hrefFor,
} from './agent-suggestion';
import './agent-suggestion';
import sinon from 'sinon';

const ID = 'a'.repeat(32);

function raw(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: ID,
    destination: 'draft.review.setup',
    draft: { repository: 'example-org/web', trigger: 'updates' },
    revision: 'r1',
    ...overrides,
  };
}

describe('Agent suggestions', () => {
  afterEach(() => clearDraft());

  it('accepts only typed destinations and the named fields of that form', () => {
    expect(checkSuggestion(raw())).to.deep.equal(raw());
    expect(
      checkSuggestion(raw({ destination: 'page.audit', draft: {} }))
    ).to.include({ destination: 'page.audit' });
    expect(
      checkSuggestion(
        raw({
          destination: 'draft.person.invite',
          draft: { email: 'jane.doe@example.com' },
        })
      )
    ).to.not.equal(null);
  });

  it('opens an invitation without an address, for the person to type', () => {
    const invite = checkSuggestion(
      raw({ destination: 'draft.person.invite', draft: {} })
    )!;
    expect(invite.draft).to.deep.equal({});
    expect(hrefFor(invite)).to.equal(DESTINATIONS['draft.person.invite'].href);
  });

  it('puts chosen ids, and nothing else, into its own route', () => {
    const flow = checkSuggestion(
      raw({
        destination: 'draft.flow.create',
        draft: {
          preset: 'Security audit',
          tracker: 'Example GitHub',
          repository: 'example-org/web',
          name: 'Audit',
        },
        chosen: {
          preset: '40000000-0000-4000-8000-000000000001',
          tracker: '40000000-0000-4000-8000-000000000002',
          repository: '40000000-0000-4000-8000-000000000003',
        },
        opens: true,
      })
    )!;
    expect(flow.opens).to.equal(true);
    expect(hrefFor(flow)).to.equal(
      '/console/flows/new?preset_id=40000000-0000-4000-8000-000000000001&trackerId=40000000-0000-4000-8000-000000000002&project=40000000-0000-4000-8000-000000000003'
    );
    const budget = {
      destination: 'draft.budget.edit' as const,
      chosen: { budget: '40000000-0000-4000-8000-000000000004' },
    };
    expect(hrefFor(budget)).to.equal(
      '/console/spend/budgets?dialog=set&policy=40000000-0000-4000-8000-000000000004'
    );
    // Without the budget there is nothing to edit.
    expect(hrefFor({ destination: 'draft.budget.edit' })).to.equal(null);
  });

  for (const [name, value] of [
    ['an arbitrary URL', raw({ destination: 'https://example.net' })],
    ['a route string', raw({ destination: '/console/settings/account' })],
    ['a prototype key', raw({ destination: '__proto__' })],
    ['an extra key', { ...raw(), href: '/console/people' }],
    ['a foreign field', raw({ draft: { role: 'admin' } })],
    ['a sensitive field', raw({ draft: { api_key: 'x' } })],
    ['an identifier', raw({ draft: { tracker_id: 'other-account' } })],
    ['markup', raw({ draft: { repository: '<img src=x>' } })],
    ['a path escape', raw({ draft: { repository: 'a/../../b' } })],
    ['an unknown trigger', raw({ draft: { trigger: 'always' } })],
    [
      'a role on an invitation',
      raw({
        destination: 'draft.person.invite',
        draft: { email: 'jane.doe@example.com', role: 'owner' },
      }),
    ],
    [
      'an id for a field that names nothing',
      raw({ chosen: { trigger: '40000000-0000-4000-8000-000000000001' } }),
    ],
    [
      'an id with no value to show for it',
      raw({ chosen: { tracker: '40000000-0000-4000-8000-000000000001' } }),
    ],
    ['an id that is not one', raw({ chosen: { repository: '../people' } })],
    [
      'a script address',
      raw({
        destination: 'draft.person.invite',
        draft: { email: 'javascript:alert(1)' },
      }),
    ],
    ['a short id', raw({ id: 'abc' })],
    ['no revision', raw({ revision: '' })],
    ['an array', [raw()]],
    ['text', 'Open approvals'],
  ] as const) {
    it(`drops ${name} as a whole`, () => {
      expect(checkSuggestion(value)).to.equal(null);
    });
  }

  it('hands a draft once, only to its form in the same scope, while recent', () => {
    const scope = {};
    offerDraft('review.setup', scope, { repository: 'web' });
    expect(takeDraft('person.invite', scope)).to.equal(null);
    expect(takeDraft('review.setup', {})).to.equal(null);
    expect(takeDraft('review.setup', scope)).to.equal(null);
    offerDraft('review.setup', scope, { repository: 'web' });
    expect(takeDraft('review.setup', scope)).to.deep.equal({
      repository: 'web',
    });
    expect(takeDraft('review.setup', scope)).to.equal(null);
    const clock = sinon.useFakeTimers({ now: Date.now() });
    try {
      offerDraft('review.setup', scope, { repository: 'web' });
      clock.tick(DRAFT_WAIT_MS + 1);
      expect(takeDraft('review.setup', scope)).to.equal(null);
    } finally {
      clock.restore();
    }
  });

  it('sees an open dialog inside shadow roots as a form in progress', async () => {
    expect(formInProgress()).to.equal(false);
    const host = await fixture<HTMLDivElement>(html`<div></div>`);
    const root = host.attachShadow({ mode: 'open' });
    const dialog = document.createElement('sl-dialog') as HTMLElement & {
      open?: boolean;
    };
    dialog.open = true;
    root.append(dialog);
    expect(formInProgress()).to.equal(true);
    dialog.open = false;
    expect(formInProgress()).to.equal(false);
  });

  it('fails without a shell and never opens anything itself', async () => {
    const suggestion = checkSuggestion(raw()) as AgentSuggestion;
    expect(await requestOpen(suggestion, 'scope')).to.equal('failed');
    const take = (event: Event) => {
      event.preventDefault();
      (event as CustomEvent).detail.respond('denied');
    };
    window.addEventListener(SUGGESTION_OPEN_EVENT, take);
    try {
      expect(await requestOpen(suggestion, 'scope')).to.equal('denied');
    } finally {
      window.removeEventListener(SUGGESTION_OPEN_EVENT, take);
    }
  });

  it('shows the values in plain text and a keyboard reachable button', async () => {
    const card = await fixture(
      html`<agent-suggestion
        .suggestion=${checkSuggestion(raw()) as AgentSuggestion}
      ></agent-suggestion>`
    );
    const text = card.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Repository example-org/web');
    expect(text).to.contain('Review Every update');
    expect(text).to.contain('Nothing is saved or sent');
    const button = card.shadowRoot!.querySelector('button')!;
    expect(button.textContent!.trim()).to.equal('Open draft: Set up review');
    const opened = sinon.spy();
    card.addEventListener('suggestion-open', opened);
    button.focus();
    expect(card.shadowRoot!.activeElement).to.equal(button);
    button.click();
    expect(opened.calledOnce).to.equal(true);
  });
});
