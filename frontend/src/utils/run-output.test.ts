import { expect } from '@open-wc/testing';
import { readRunOutput } from './run-output';

const lines = (...events: unknown[]): string =>
  events
    .map((event) => (typeof event === 'string' ? event : JSON.stringify(event)))
    .join('\n');

describe('readRunOutput', () => {
  it('keeps plain output, and JSON that is not an event log', () => {
    for (const text of ['Done.\n\n- one', '{"total": 3}', '{"type":"report"}'])
      expect(readRunOutput(text)).to.eql({ text, events: 0 });
    expect(readRunOutput(null)).to.eql({ text: '', events: 0 });
  });

  it('finds the last message of each harness', () => {
    const part = (text: string) => ({ type: 'text', part: { text } });
    const item = (text: string) => ({
      type: 'item.completed',
      item: { type: 'agent_message', text },
    });
    const claude = (text: string) => ({
      type: 'assistant',
      message: { content: [{ type: 'tool_use' }, { type: 'text', text }] },
    });
    for (const event of [part, item, claude])
      expect(
        readRunOutput(lines(event('first'), event('last'), { type: 'user' }))
      ).to.eql({ text: 'last', events: 3 });
    expect(
      readRunOutput(lines(claude('draft'), { type: 'result', result: 'final' }))
        .text
    ).to.equal('final');
  });

  it('does not take an error result for a report', () => {
    expect(
      readRunOutput(
        lines({ type: 'result', is_error: true, result: 'refused' })
      )
    ).to.eql({ text: '', events: 1 });
  });

  it('uses the plain message when its event is no longer kept', () => {
    expect(
      readRunOutput(
        lines({ type: 'turn.completed' }, 'All good.', 'tokens used', '41,900')
      ).text
    ).to.equal('All good.');
  });

  it('counts a cut event without showing it', () => {
    expect(
      readRunOutput(lines('{"type": "item.completed", "item": {"te', 'Done'))
    ).to.eql({ text: 'Done', events: 1 });
  });

  it('leaves an event inside a code block alone', () => {
    const text = 'Example:\n```\n{"type":"text","part":{"text":"x"}}\n```';
    expect(readRunOutput(text)).to.eql({ text, events: 0 });
  });
});
