import { expect } from '@open-wc/testing';
import {
  continueWith,
  effectLabel,
  planLine,
  planOf,
  planSummary,
  receiptIsNews,
  receiptLine,
  receiptOf,
  sameWay,
  wayLabel,
  waysOf,
  type ContinuationReceipt,
  type IfDecided,
} from './continuation';
import { formatLocalDateTime } from './date';

const UNTIL = '2026-12-27T14:05:00+00:00';

const plan = (extra: Partial<IfDecided> = {}): IfDecided => ({
  action: 'resume',
  session_id: 'session-1',
  name: 'docs',
  host: 'example-host',
  reason: 'The session that asked has ended and is resumed.',
  until: null,
  alternatives: [
    { action: 'start', session_id: null, name: 'Example agent' },
    { action: 'hold', session_id: null, name: 'Record only' },
  ],
  ...extra,
});

const receipt = (
  extra: Partial<ContinuationReceipt> = {}
): ContinuationReceipt => ({
  action: 'resume',
  session_id: 'session-1',
  name: 'docs',
  host: 'example-host',
  state: 'started',
  reason: null,
  fallback_from: [],
  until: null,
  command_id: 'command-1',
  ...extra,
});

describe('what a decision does next', () => {
  it('reads no plan from a server that sends none, or one it cannot read', () => {
    expect(planOf({})).to.equal(null);
    expect(planOf({ if_decided: null })).to.equal(null);
    expect(planOf({ if_decided: { action: 'teleport' } })).to.equal(null);
    expect(planOf(null)).to.equal(null);
    const read = planOf({
      if_decided: { action: 'start', alternatives: [{ action: 'x' }] },
    })!;
    expect(read.action).to.equal('start');
    expect(read.alternatives).to.deep.equal([]);
    expect(read.name).to.equal(null);
  });

  it('lists the default first and Record only last, once', () => {
    const ways = waysOf(plan());
    expect(ways.map(wayLabel)).to.deep.equal([
      'Resume docs',
      'Start a new session',
      'Record only',
    ]);
    expect(ways.map((way) => way.preset)).to.deep.equal([true, false, false]);
    // An older plan that left it out still offers it.
    expect(waysOf(plan({ alternatives: [] })).map(wayLabel)).to.deep.equal([
      'Resume docs',
      'Record only',
    ]);
    // A kept decision is not "record only": that is the alternative.
    const kept = waysOf(plan({ action: 'hold', alternatives: [] }));
    expect(kept.map(wayLabel)).to.deep.equal(['Keep for docs', 'Record only']);
    expect(
      waysOf(plan({ action: 'reply' }))
        .concat(waysOf(plan({ action: 'prompt_parent' })))
        .filter((way) => way.preset)
        .map(wayLabel)
    ).to.deep.equal(['Reply to docs', 'Send to docs']);
  });

  it('sends nothing for the default and the listed way for another', () => {
    const [preset, start, record] = waysOf(plan());
    expect(continueWith(preset)).to.equal(null);
    expect(continueWith(null)).to.equal(null);
    expect(continueWith(start)).to.deep.equal({
      action: 'start',
      session_id: null,
    });
    expect(continueWith(record)).to.deep.equal({ action: 'hold' });
  });

  it('names the effect on the button for every action', () => {
    const way = (action: IfDecided['action']) => waysOf(plan({ action }))[0];
    const labels = (action: IfDecided['action']) =>
      (['Approve', 'Deny', 'Send'] as const).map((verb) =>
        effectLabel(verb, way(action), verb === 'Send' ? 'Send answer' : verb)
      );
    expect(labels('reply')).to.deep.equal(['Approve', 'Deny', 'Send answer']);
    expect(labels('prompt_parent')).to.deep.equal([
      'Approve',
      'Deny',
      'Send to docs',
    ]);
    expect(labels('resume')).to.deep.equal([
      'Approve and resume',
      'Deny and resume',
      'Send and resume',
    ]);
    expect(labels('start')).to.deep.equal([
      'Approve and start a new session',
      'Deny and start a new session',
      'Send and start a new session',
    ]);
    expect(labels('hold')).to.deep.equal([
      'Approve and keep',
      'Deny and keep',
      'Send and keep',
    ]);
    const record = waysOf(plan()).at(-1)!;
    expect(
      (['Approve', 'Deny', 'Send'] as const).map((verb) =>
        effectLabel(verb, record)
      )
    ).to.deep.equal(['Record approval', 'Record denial', 'Record answer']);
    // A long session title does not make a long button.
    const long = waysOf(
      plan({ action: 'prompt_parent', name: 'Release conductor '.repeat(4) })
    )[0];
    expect(effectLabel('Send', long).length).to.be.at.most(36);
  });

  it('names the session, the machine and the reason under the buttons', () => {
    const ways = waysOf(plan());
    expect(planLine(plan(), ways[0])).to.equal(
      'docs on example-host · The session that asked has ended and is resumed.'
    );
    expect(planLine(plan(), ways[1])).to.equal(
      'Starts a new session of Example agent in the same directory.'
    );
    expect(planLine(plan(), ways[2])).to.equal(
      'Nothing is resumed or started. Your decision is recorded with the item.'
    );
    const kept = plan({
      action: 'hold',
      reason:
        'The worker ran on other-host, and this agent runs on example-host.',
      until: UNTIL,
      alternatives: [],
    });
    expect(planLine(kept, waysOf(kept)[0])).to.equal(
      'docs on example-host · The worker ran on other-host, and this agent runs on example-host.' +
        ` Kept until ${formatLocalDateTime(UNTIL)}.`
    );
    // Without a session to name, the reason stands alone.
    const bare = plan({ action: 'hold', name: null, host: null, until: null });
    expect(planLine(bare, waysOf(bare)[0])).to.equal(
      'The session that asked has ended and is resumed.'
    );
  });

  it('says the machine once when the name of the session already has it', () => {
    // An agent is named after its machine by default, and a session
    // without a name of its own is called by its agent.
    const started = plan({
      action: 'start',
      session_id: null,
      name: 'Example agent on example-host',
      reason: 'A new session starts in the same directory.',
      alternatives: [],
    });
    expect(planLine(started, waysOf(started)[0])).to.equal(
      'Example agent on example-host · A new session starts in the same directory.'
    );
    expect(
      planSummary(
        plan({
          action: 'prompt_parent',
          name: 'Example agent on Example-Host',
        }),
        'answer'
      )
    ).to.equal('Your answer goes to Example agent on Example-Host');
    expect(
      receiptLine(receipt({ name: 'Example agent on example-host' }))
    ).to.equal('Resumed Example agent on example-host');
    // A name that only contains the machine's name still gets it.
    expect(receiptLine(receipt({ name: 'example-host cleanup' }))).to.equal(
      'Resumed example-host cleanup on example-host'
    );
  });

  it('tells the chosen way from the others by what it does', () => {
    const [preset, start, record] = waysOf(plan());
    const again = waysOf(plan());
    expect(sameWay(preset, again[0])).to.equal(true);
    expect(sameWay(start, again[1])).to.equal(true);
    expect(sameWay(record, again[2])).to.equal(true);
    expect(sameWay(preset, again[1])).to.equal(false);
    expect(sameWay(preset, null)).to.equal(false);
    // The default kept for a later session is not "Record only".
    const kept = waysOf(plan({ action: 'hold', alternatives: [] }));
    expect(sameWay(kept[0], kept[1])).to.equal(false);
  });

  it('says on a closed row what a decision does, and nothing while the agent waits', () => {
    expect(planSummary(plan({ action: 'reply' }), 'decision')).to.equal('');
    expect(planSummary(plan(), 'decision')).to.equal(
      'Your decision resumes docs on example-host'
    );
    expect(planSummary(plan({ action: 'start' }), 'answer')).to.equal(
      'Your answer starts a new session on example-host'
    );
    expect(planSummary(plan({ action: 'prompt_parent' }), 'answer')).to.equal(
      'Your answer goes to docs on example-host'
    );
    expect(planSummary(plan({ action: 'hold' }), 'decision')).to.equal(
      'Your decision is kept, no session starts now'
    );
  });

  it('says what a decision did next', () => {
    expect(receiptLine(receipt())).to.equal('Resumed docs on example-host');
    expect(receiptLine(receipt({ state: 'queued' }))).to.equal(
      'Queued to resume docs on example-host'
    );
    expect(
      receiptLine(receipt({ action: 'start', name: 'Example agent' }))
    ).to.equal('Started a new session on example-host');
    expect(
      receiptLine(receipt({ action: 'start', state: 'queued', host: null }))
    ).to.equal('Queued a new session');
    expect(
      receiptLine(
        receipt({ action: 'prompt_parent', state: 'sent', host: null })
      )
    ).to.equal('Sent to docs');
    expect(
      receiptLine(receipt({ action: 'reply', state: 'queued', host: null }))
    ).to.equal('Queued for docs');
    expect(
      receiptLine(receipt({ action: 'hold', state: 'queued', until: UNTIL }))
    ).to.equal(`Kept until ${formatLocalDateTime(UNTIL)} for docs`);
    expect(
      receiptLine(
        receipt({
          action: 'hold',
          state: 'queued',
          name: null,
          host: null,
          reason: 'Recorded. Nothing was started.',
        })
      )
    ).to.equal('Recorded. Nothing was started');
  });

  it('says what failed first, and what happened instead', () => {
    expect(
      receiptLine(receipt({ action: 'start', fallback_from: ['resume'] }))
    ).to.equal(
      'Could not resume, started a new session on example-host instead'
    );
    expect(
      receiptLine(
        receipt({ action: 'start', host: null, fallback_from: ['resume'] })
      )
    ).to.equal('Could not resume, started a new session instead');
    expect(
      receiptLine(
        receipt({
          action: 'hold',
          state: 'queued',
          until: UNTIL,
          fallback_from: ['resume', 'start'],
        })
      )
    ).to.equal(
      `Could not resume or start a new session, kept until ${formatLocalDateTime(UNTIL)} for docs`
    );
    expect(
      receiptLine(
        receipt({
          action: 'hold',
          state: 'failed',
          reason: 'The machine is offline.',
          fallback_from: ['resume', 'start'],
        })
      )
    ).to.equal(
      'Could not resume or start a new session: The machine is offline'
    );
    expect(receiptLine(receipt({ state: 'failed', reason: null }))).to.equal(
      'Could not continue the work'
    );
  });

  it('reads a receipt only when it is one', () => {
    expect(receiptOf(null)).to.equal(null);
    expect(receiptOf({ state: 'sent' })).to.equal(null);
    expect(receiptOf({ action: 'resume', state: 'odd' })!.state).to.equal(
      'sent'
    );
    expect(receiptIsNews(null)).to.equal(false);
    // The waiting agent has it: today's line already says so.
    expect(receiptIsNews(receipt({ action: 'reply', state: 'sent' }))).to.equal(
      false
    );
    expect(receiptIsNews(receipt())).to.equal(true);
  });
});

it('distinguishes a prompt from a polling reply', () => {
  const planned = planOf({ if_decided: plan({ action: 'prompt' }) })!;
  expect(effectLabel('Approve', waysOf(planned)[0])).to.equal(
    'Approve and wake'
  );
  const sent = receiptOf({ action: 'prompt', state: 'sent' })!;
  expect(receiptIsNews(sent)).to.equal(true);
  expect(receiptLine(sent)).to.equal('The session was told');
});
