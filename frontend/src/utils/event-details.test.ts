import { expect } from '@open-wc/testing';
import type { FlowGatewayEvent } from '../types';
import {
  EventDetails,
  eventsWithShortenedTool,
  isShortenedFormOf,
  withFullContent,
} from './event-details';
import { sessionTools } from './session-live';

const CUT = 'ab\n[... truncated 6 chars ...]\nij';
const event = (id: string, payload: Record<string, unknown>) =>
  ({
    id,
    execution_id: 'run-1',
    timestamp: '2026-01-01T10:00:00Z',
    type: 'model_gateway_call',
    payload,
  }) as unknown as FlowGatewayEvent;

describe('event details', () => {
  const page = event('e1', {
    total_tokens: 5,
    conversation_preview: {
      messages: [{ position: 7, role: 'user', text: CUT, truncated: true }],
    },
    tools: [
      { kind: 'call', call_id: 'c1', name: 'Read', text: '{}' },
      { kind: 'result', call_id: 'c1', name: 'Read', text: CUT },
    ],
    tool_activity: {
      entries: [{ direction: 'result', id: 'c1', result: CUT }],
    },
  });
  const full = event('e1', {
    total_tokens: 99,
    conversation_preview: {
      messages: [
        { position: 6, role: 'assistant', text: 'earlier' },
        {
          position: 7,
          role: 'user',
          text: 'the whole message with nothing left out, abcdefghij',
        },
      ],
    },
    tools: [
      {
        kind: 'result',
        call_id: 'c1',
        text: 'the whole tool result with nothing left out, abcdefghij',
      },
    ],
    tool_activity: {
      entries: [
        {
          direction: 'result',
          id: 'c1',
          result: 'the whole tool result with nothing left out, abcdefghij',
        },
      ],
    },
  });

  it('puts full texts back and changes nothing else', () => {
    const [result] = withFullContent([page], { e1: full });
    const messages = result.payload.conversation_preview!.messages!;
    expect(messages).to.deep.equal([
      {
        position: 7,
        role: 'user',
        text: 'the whole message with nothing left out, abcdefghij',
        truncated: false,
      },
    ]);
    expect(result.payload.total_tokens).to.equal(5);
    const [tool] = sessionTools([result]);
    expect(tool).to.include({
      name: 'Read',
      arguments: '{}',
      result: 'the whole tool result with nothing left out, abcdefghij',
      truncated: false,
    });
    expect(page.payload.conversation_preview!.messages![0].text).to.equal(CUT);
  });

  it('returns the same list when no detail was read', () => {
    const events = [page];
    expect(withFullContent(events, {})).to.equal(events);
  });

  it('finds the events that hold a shortened tool text', () => {
    const whole = event('e2', {
      tools: [{ kind: 'result', call_id: 'c1', text: 'short' }],
    });
    expect(eventsWithShortenedTool([page, whole], 'c1')).to.deep.equal(['e1']);
    expect(eventsWithShortenedTool([page, whole], 'c2')).to.deep.equal([]);
  });

  it('recognises the older tail cut', () => {
    expect(isShortenedFormOf('abc... [truncated 90 bytes]', 'abc'.repeat(31)))
      .to.be.true;
    expect(isShortenedFormOf('abd... [truncated 90 bytes]', 'abc'.repeat(31)))
      .to.be.false;
  });

  it('reads an event once, retries a failure and drops a late answer', async () => {
    let updates = 0;
    const reads: Array<{
      resolve: (value: FlowGatewayEvent) => void;
      reject: (error: Error) => void;
    }> = [];
    const details = new EventDetails(
      {
        addController: () => {},
        removeController: () => {},
        requestUpdate: () => (updates += 1),
        updateComplete: Promise.resolve(true),
      },
      () =>
        new Promise((resolve, reject) => {
          reads.push({ resolve, reject });
        })
    );
    const first = details.load('e1');
    void details.load('e1');
    expect(reads).to.have.length(1);
    reads[0].reject(new Error('offline'));
    await first;
    const second = details.load('e1');
    reads[1].resolve(full);
    await second;
    expect(details.byId.e1).to.equal(full);
    expect(updates).to.equal(1);

    details.clear();
    const late = details.load('e1');
    details.clear();
    reads[2].resolve(full);
    await late;
    expect(details.byId).to.deep.equal({});
  });
});
