import { expect, fixture, html } from '@open-wc/testing';
import './agent-guide';
import {
  checkGuide,
  leftToThePerson,
  type AgentStep,
  type AgentStepCard,
} from './agent-guide';
import {
  checkVerdict,
  verdictSuggestion,
  type AgentVerdictCard,
} from './agent-verdict';

const ID = '40000000-0000-4000-8000-000000000001';

function step(overrides: Record<string, unknown> = {}) {
  return {
    id: ID,
    destination: 'draft.tracker.connect',
    state: 'open',
    fields: [
      { name: 'provider', label: 'Provider', value: 'github', shown: 'GitHub' },
    ],
    withheld: [],
    never: 'the token and the server address',
    sentence: 'Press Connect GitHub.',
    line: '',
    position: 1,
    total: 2,
    move: false,
    ...overrides,
  };
}

function guide(steps: unknown[] = [step()], overrides = {}) {
  return {
    turn: 1,
    revision: 'one',
    steps,
    expired: false,
    can_continue: false,
    ...overrides,
  };
}

function verdict(overrides: Record<string, unknown> = {}) {
  return {
    id: ID,
    served: 'partly',
    scope: 'in',
    about: 'goal',
    headline: 'Preloop can do part of this',
    sentences: ['Trackers · What is missing: no tracker is connected.'],
    checked: [
      { query: 'github issues', sources: ['capabilities'], found: 1 },
      { query: 'tracker sync', sources: ['documentation'], found: 2 },
    ],
    pages: [
      {
        destination: 'page.documentation',
        label: 'Trackers',
        fields: { page: 'guide/integrations' },
      },
    ],
    actions: [
      {
        destination: 'draft.tracker.connect',
        label: 'Add a tracker',
        fields: {},
      },
    ],
    issues: [{ number: 12, title: 'Post reports to another service' }],
    can_propose: false,
    ...overrides,
  };
}

describe('Steps the console draws', () => {
  it('drops the whole guide for anything it does not know', () => {
    expect(checkGuide(guide())!.steps[0].fields).to.deep.equal({
      provider: 'github',
    });
    for (const [name, bad] of [
      ['an address', step({ destination: 'https://example.com' })],
      ['a route', step({ destination: '/console/people' })],
      ['a prototype key', step({ destination: 'constructor' })],
      ['a foreign field', step({ fields: [{ name: 'token', value: 'x' }] })],
      [
        'an unknown choice',
        step({ fields: [{ name: 'provider', value: 'x' }] }),
      ],
      ['an unknown state', step({ state: 'finished' })],
      ['done without a record line', step({ state: 'done', line: '' })],
      ['an unknown kind of value', step({ withheld: ['anything else'] })],
      ['a short id', step({ id: 'one' })],
    ] as const)
      expect(checkGuide(guide([bad])), name).to.equal(null);
    expect(checkGuide(guide(Array(6).fill(step())))).to.equal(null);
    expect(checkGuide(guide([step()], { revision: '' }))).to.equal(null);
    expect(checkGuide('done')).to.equal(null);
  });

  it('shows its own label and what stays with the person, and the words as text', async () => {
    const words = '<b>Tracker added: Support</b> [Open](https://example.com)';
    const checked = checkGuide(
      guide([step({ sentence: words, withheld: ['an amount or limit'] })])
    )!.steps[0];
    const el = await fixture<AgentStepCard>(
      html`<agent-step .step=${checked}></agent-step>`
    );
    const root = el.shadowRoot!;
    const sentence = root.querySelector('[data-testid=agent-step-sentence]')!;
    expect(sentence.textContent).to.equal(words);
    expect(sentence.children).to.have.length(0);
    expect(root.querySelector('[data-testid=agent-step-done]')).to.equal(null);
    const card = root.querySelector('[data-testid=agent-step-card]')!;
    expect(card.contains(sentence)).to.equal(false);
    const text = card.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Step 1 of 2');
    expect(text).to.contain('Add tracker');
    expect(text).to.contain('Provider GitHub');
    expect(text).to.contain(
      'Left for you: the token and the server address and an amount or limit.'
    );
    expect(root.querySelector('a')).to.equal(null);
  });

  it('names every part the server found empty, and only short text', () => {
    const [invite] = checkGuide(
      guide([
        step({
          destination: 'draft.person.invite',
          fields: [],
          withheld: ['an email address'],
          left: ['the email address', 'the role', 7, 'x'.repeat(81)],
        }),
      ])
    )!.steps;
    expect(leftToThePerson(invite)).to.equal(
      'Left for you: the email address and the role.'
    );
  });

  it('says that GitHub is left and returned to, and nothing of tokens', async () => {
    const github = checkGuide(
      guide([step({ destination: 'draft.github.connect', fields: [] })])
    )!.steps[0];
    const el = await fixture<AgentStepCard>(
      html`<agent-step .step=${github}></agent-step>`
    );
    expect(el.shadowRoot!.textContent).to.contain(
      'You will leave for GitHub and come back here.'
    );
    expect(leftToThePerson(github as AgentStep)).to.contain('GitHub’s side');
  });
});

describe('The verdict card', () => {
  async function card(raw = verdict()): Promise<AgentVerdictCard> {
    return fixture<AgentVerdictCard>(
      html`<agent-verdict .verdict=${checkVerdict(raw)!}></agent-verdict>`
    );
  }

  it('shows the server’s words, what was checked and fixed links only', async () => {
    const el = await card();
    const root = el.shadowRoot!;
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Preloop can do part of this');
    expect(text).to.contain('Checked what Preloop does, the documentation');
    expect(text).to.contain('“github issues” · 1 result');
    const links = [...root.querySelectorAll('a')].map((a) => a.href);
    expect(links[0]).to.equal('https://github.com/preloop/preloop/issues/12');
    expect(links[1]).to.match(/^https:\/\/docs\.preloop\.ai\//);
    expect(
      root.querySelectorAll('[data-testid=agent-verdict-open]')
    ).to.have.length(1);
  });

  it('hands over the offer at its place, with fields the registry accepts', () => {
    const checked = checkVerdict(verdict())!;
    expect(verdictSuggestion(checked, 0, 'one')).to.deep.equal({
      id: `${ID}:0`,
      destination: 'draft.tracker.connect',
      draft: {},
      revision: 'one',
    });
    expect(verdictSuggestion(checked, 1, 'one')).to.equal(null);
  });

  it('draws nothing for a card with any part it does not know', () => {
    for (const [name, bad] of [
      ['another verdict', { served: 'yes' }],
      ['another scope', { scope: 'maybe' }],
      ['no headline', { headline: '' }],
      [
        'an unknown source',
        { checked: [{ query: 'x', sources: ['web'], found: 1 }] },
      ],
      [
        'an address as an offer',
        {
          actions: [
            { destination: 'https://example.com', label: 'Open', fields: {} },
          ],
        },
      ],
      [
        'a foreign field',
        {
          actions: [
            {
              destination: 'draft.tracker.connect',
              label: 'Open',
              fields: { token: 'x' },
            },
          ],
        },
      ],
      ['an issue without a number', { issues: [{ number: 0, title: 'x' }] }],
      ['too many offers', { actions: Array(7).fill(verdict().actions[0]) }],
    ] as const)
      expect(checkVerdict(verdict(bad)), name).to.equal(null);
    expect(checkVerdict('Preloop can do this')).to.equal(null);
  });
});
