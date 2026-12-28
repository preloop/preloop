import { setViewport } from '@web/test-runner-commands';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './session-replay-panel';
import type { SessionReplayPanel } from './session-replay-panel';
import type { FlowGatewayEvent, RuntimeSessionActivityItem } from '../types';

const SESSION = {
  id: 'session-1',
  sourceId: 'hermes-1',
  sourceType: 'hermes',
  title: 'Hermes',
  subtitle: null,
  sessionReference: null,
  runtimePrincipalName: 'Hermes',
  flowName: null,
  flowExecutionId: null,
  status: 'active_now',
  startedAt: '2026-06-07T12:00:00Z',
  lastActivityAt: '2026-06-07T12:05:00Z',
  endedAt: null,
  totalRequests: 0,
  successfulRequests: 0,
  failedRequests: 0,
  tokenUsage: {
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
  },
  estimatedCost: 0,
  latestModelAlias: null,
  latestProviderName: null,
  canLoadEvents: true,
  raw: {},
};

function previewEvent(
  id: string,
  timestamp: string,
  messages: Array<{ role: string; text: string }>,
  overrides: Record<string, unknown> = {}
): FlowGatewayEvent {
  return {
    id,
    execution_id: 'exec-1',
    timestamp,
    type: 'model_gateway_call',
    payload: {
      model_alias: 'gpt-test',
      outcome: 'success',
      total_tokens: 100,
      prompt_tokens: 80,
      completion_tokens: 20,
      estimated_cost: 0.01,
      conversation_preview: { messages },
      ...overrides,
    },
  };
}

describe('SessionReplayPanel', () => {
  it('labels pushed tool roles without calling them user messages', async () => {
    const element = await fixture<SessionReplayPanel>(
      html`<session-replay-panel></session-replay-panel>`
    );
    expect(
      (element as any).getActivityTurnLabel({
        source: 'transcript',
        role: 'tool',
      })
    ).to.equal('Tool result');
    expect(
      (element as any).getActivityTurnLabel({
        source: 'transcript',
        role: 'tool_use',
      })
    ).to.equal('Tool call');
  });

  it('renders pushed transcript messages in the selected newest-first order', async () => {
    const activity = [2, 0, 1].map((index) => ({
      activity_id: `pushed-${index}`,
      activity_type: 'transcript_message',
      timestamp: '2026-11-25T10:00:00Z',
      title: 'Message',
      summary: `Example ${index}`,
      metadata: {
        role: index === 0 ? 'user' : 'assistant',
        external_id: 'batch',
        message_index: index,
      },
    })) as RuntimeSessionActivityItem[];
    const element = await fixture<SessionReplayPanel>(
      html` <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .activity=${activity}
        .focusEventId=${'pushed-1'}
      ></session-replay-panel>`
    );
    await waitUntil(() =>
      Boolean(element.shadowRoot!.querySelector('.jump-highlight'))
    );
    expect(
      [...element.shadowRoot!.querySelectorAll('[data-activity-id]')].map(
        (row) => row.getAttribute('data-activity-id')
      )
    ).to.deep.equal(['pushed-2', 'pushed-1', 'pushed-0']);
    expect(
      element.shadowRoot!.querySelector('.jump-highlight')!.textContent
    ).to.contain('Example 1');
  });

  it('keeps the player and the messages within a phone page', async () => {
    const page = await fixture(
      html`<div style="width: 358px">
        <session-replay-panel
          replayMode="replay"
          .session=${SESSION}
          .events=${[
            previewEvent('one', '2026-06-07T12:00:00Z', [
              { role: 'user', text: 'Compare the example catalogue' },
              {
                role: 'assistant',
                text: 'example-'.repeat(40) + '\n\n```\n' + 'x'.repeat(300),
              },
            ]),
          ]}
        ></session-replay-panel>
      </div>`
    );
    const root = page.querySelector('session-replay-panel')!.shadowRoot!;
    await waitUntil(() => root.querySelector('.replay-message'));
    const right = page.getBoundingClientRect().right;
    for (const part of [
      '.replay-controls',
      '.transport-button:last-child',
      '.reverse-button',
      '.timeline-wrap',
      '.replay-scrollport',
      '.replay-message',
    ])
      for (const el of root.querySelectorAll(part))
        expect(el.getBoundingClientRect().right, part).to.be.at.most(right + 1);
    const port = root.querySelector('.replay-scrollport')!;
    expect(port.scrollWidth).to.be.at.most(port.clientWidth + 1);
  });

  it('tells the case header when there is nothing to replay, and says it once', async () => {
    const told: boolean[] = [];
    const element = await fixture<SessionReplayPanel>(
      html`<session-replay-panel
        headerTransport
        replayMode="replay"
        .session=${{ ...SESSION, endedAt: '2026-11-25T10:00:00Z' }}
        @replay-available=${(e: CustomEvent) => told.push(e.detail.replayable)}
      ></session-replay-panel>`
    );
    expect(told).to.deep.equal([false]);
    const root = element.shadowRoot!;
    expect(root.querySelector('.empty')!.textContent!.trim()).to.equal(
      'No messages to replay.'
    );
    // The header has the state already; a waiting call brings the strip back.
    const strip = root.querySelector('session-live-activity')!.parentElement!;
    expect(strip.hidden).to.equal(true);
    strip.firstElementChild!.dispatchEvent(
      new CustomEvent('session-approvals-changed', {
        detail: {
          requests: [{ id: 'a', status: 'pending' }],
          canDecide: false,
          author: '',
          now: 0,
        },
      })
    );
    await element.updateComplete;
    expect(strip.hidden).to.equal(false);
  });

  it('names both optimization scope sliders distinctly', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="optimize"
        .optimizationEnabled=${true}
        .optimizationResult=${{ generated_by: 'local', suggestions: [] }}
        .session=${SESSION}
        .events=${[previewEvent('scope', '2026-10-02T10:00:00Z', [{ role: 'user', text: 'Hello' }])]}
      ></session-replay-panel>
    `);
    const sliders = Array.from(
      element.shadowRoot!.querySelectorAll('.optimize-range input')
    );
    expect(
      sliders.map((slider) => slider.getAttribute('aria-label'))
    ).to.deep.equal([
      'Optimization scope range start',
      'Optimization scope range end',
    ]);
    expect(sliders.every((slider) => !slider.closest('label'))).to.equal(true);
  });

  it('renders correlated tool results once while retaining uncorrelated legacy bubbles', async () => {
    const event = previewEvent('tool-example', '2026-10-02T10:00:00Z', [], {
      tools: [
        {
          kind: 'result',
          call_id: 'call-example',
          name: 'terminal',
          text: 'Captured result',
        },
      ],
      conversation_preview: {
        messages: [
          {
            role: 'tool',
            source: 'request',
            text: 'Captured result',
            tool_call_ids: ['call-example'],
          },
          { role: 'tool', source: 'request', text: 'Legacy result' },
        ],
      },
    });
    const element = await fixture<SessionReplayPanel>(
      html`<session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[event]}
      ></session-replay-panel>`
    );
    expect(
      element.shadowRoot!.querySelectorAll('session-tool-card')
    ).to.have.length(1);
    expect(element.shadowRoot!.textContent).not.to.include('Captured result');
    expect(element.shadowRoot!.textContent).to.include('Legacy result');
  });
  it('marks mapped model turns and tool rows as recording scroll targets', async () => {
    const tool: RuntimeSessionActivityItem = {
      activity_id: 'tool-activity',
      activity_type: 'tool_call',
      timestamp: '2026-06-07T12:02:00Z',
      title: 'read_file',
      summary: null,
      status: 'success',
      api_usage_id: null,
      tool_name: 'read_file',
      server_name: null,
      auth_subject_type: null,
      api_key_id: null,
      api_key_name: null,
      estimated_cost: null,
      total_tokens: null,
      metadata: { tool_call_id: 'call-1' },
    };
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[
          previewEvent('usage-1', '2026-06-07T12:01:00Z', [
            { role: 'assistant', text: 'MAPPED_REPLY' },
          ]),
        ]}
        .activity=${[tool]}
        .recordingSync=${{
          artifact_id: 'recording',
          skew_ms: 0,
          unmapped_activity_ids: [],
          mappings: [
            {
              activity_id: 'model-activity',
              activity_type: 'model_gateway_call',
              api_usage_id: 'usage-1',
              offset_ms: 1000,
              rule: 'server_skew',
              approximate: false,
            },
            {
              activity_id: 'tool-activity',
              activity_type: 'tool_call',
              offset_ms: 2000,
              rule: 'server_skew',
              approximate: false,
            },
          ],
        }}
        .recordingActivityId=${'tool-activity'}
        recordingEnabled
      ></session-replay-panel>
    `);

    const root = element.shadowRoot!;
    const turn = root.querySelector(
      '[data-recording-activity="model-activity"]'
    );
    expect(turn?.classList.contains('chat-turn')).to.equal(true);
    expect(turn?.classList.contains('recording-current')).to.equal(false);
    const row = root.querySelector('[data-recording-activity="tool-activity"]');
    expect(row?.querySelector('session-tool-card')).to.exist;
    expect(row?.classList.contains('recording-current')).to.equal(true);
  });

  it('renders agent control messages in chat mode', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[]}
        .activity=${[
          {
            activity_type: 'agent_control_message',
            timestamp: '2026-06-07T12:05:00Z',
            title: 'Operator message',
            summary: 'Please inspect the failing test.',
            status: 'delivered',
            api_usage_id: null,
            tool_name: null,
            server_name: null,
            auth_subject_type: null,
            api_key_id: null,
            api_key_name: null,
            estimated_cost: null,
            total_tokens: null,
            metadata: { source_metadata: { source: 'web' } },
          },
        ]}
      ></session-replay-panel>
    `);

    const text = element.shadowRoot?.textContent || '';
    expect(text).to.include('Please inspect the failing test.');
    expect(text).to.not.include('No conversation preview captured.');
  });

  it('deduplicates re-sent messages across turns (delta model)', async () => {
    // Request 2 re-sends request 1's message plus a new tail. The shared
    // message must appear exactly once across the whole thread.
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_USER_MESSAGE' },
        { role: 'assistant', text: 'FIRST_ASSISTANT_REPLY' },
      ]),
      previewEvent('e2', '2026-06-07T12:01:00Z', [
        { role: 'user', text: 'FIRST_USER_MESSAGE' },
        { role: 'assistant', text: 'FIRST_ASSISTANT_REPLY' },
        { role: 'user', text: 'SECOND_USER_MESSAGE' },
        { role: 'assistant', text: 'SECOND_ASSISTANT_REPLY' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const text = element.shadowRoot?.textContent || '';
    const occurrences = (text.match(/FIRST_USER_MESSAGE/g) || []).length;
    expect(occurrences, 'shared message rendered once').to.equal(1);
    expect(text).to.include('SECOND_USER_MESSAGE');
  });

  it('does not total an unknown request as zero or reuse a price after refusal', async () => {
    const event = previewEvent(
      'one',
      '2026-06-07T12:00:00Z',
      [{ role: 'user', text: 'A request about $20' }],
      { estimated_cost: null }
    );
    const panel = await fixture<SessionReplayPanel>(
      html` <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${[event]}
      ></session-replay-panel>`
    );
    const root = panel.shadowRoot!;
    expect(root.querySelector('.chat-summary-bar')!.textContent).to.contain(
      'Unknown'
    );
    expect(root.textContent).not.to.contain('$0.00');
    panel.session = { ...panel.session!, raw: { cost_withheld: true } };
    panel.events = [
      { ...event, payload: { ...event.payload, estimated_cost: 8.76 } },
    ];
    await panel.updateComplete;
    expect(root.textContent).not.to.contain('$8.76');
    expect(root.textContent).to.contain('A request about $20');
    expect(root.querySelector('option[value="costliest"]')).not.to.exist;
  });

  it('never prints one timeline time over another, and shows only the ends on a phone', async () => {
    const events = Array.from({ length: 57 }, (_, i) =>
      previewEvent(
        `e${i}`,
        new Date(Date.UTC(2026, 5, 7, 12, i)).toISOString(),
        [{ role: i % 2 ? 'assistant' : 'user', text: `Turn ${i}` }]
      )
    );
    const holder = await fixture<HTMLElement>(
      html`<div style="width: 430px">
        <session-replay-panel
          replayMode="replay"
          .session=${SESSION}
          .events=${events}
        ></session-replay-panel>
      </div>`
    );
    const root = holder.querySelector('session-replay-panel')!.shadowRoot!;
    const shown = () =>
      [
        ...root.querySelectorAll<HTMLElement>('.timeline-datetime-label'),
      ].filter((label) => label.checkVisibility());
    const apart = () => {
      const boxes = shown().map((label) => label.getBoundingClientRect());
      return boxes.every((box, i) => !i || box.left > boxes[i - 1].right);
    };
    try {
      await setViewport({ width: 1280, height: 800 });
      await waitUntil(() => shown().length >= 2);
      expect(apart()).to.equal(true);
      // Room for more appears when the bar gets wider, without a render.
      holder.style.width = '1100px';
      await waitUntil(() => shown().length > 2);
      expect(apart()).to.equal(true);
      await setViewport({ width: 390, height: 844 });
      holder.style.width = '380px';
      await waitUntil(() => shown().length === 2);
      expect(apart()).to.equal(true);
      expect(
        getComputedStyle(root.querySelector('.speed-select-native')!).appearance
      ).to.equal('none');
    } finally {
      await setViewport({ width: 800, height: 600 });
    }
  });

  it('renders a per-turn cost/token/tool header for every turn', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'Hello' },
        { role: 'tool', text: 'tool call payload' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const text = (element.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.include('tok');
    expect(text).to.include('$');
    expect(text).to.match(/1 tool/);
  });

  it('reorders turns when sort changes (newest first)', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'OLDEST_TURN' },
      ]),
      previewEvent('e2', '2026-06-07T12:05:00Z', [
        { role: 'user', text: 'NEWEST_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    // Newest-first is the default: the latest turn renders before older ones.
    const oldestIndex =
      element.shadowRoot?.textContent?.indexOf('OLDEST_TURN') ?? -1;
    const newestIndex =
      element.shadowRoot?.textContent?.indexOf('NEWEST_TURN') ?? -1;
    expect(newestIndex).to.be.lessThan(oldestIndex);

    const select = element.shadowRoot?.querySelector(
      'select[aria-label="Sort turns"]'
    ) as HTMLSelectElement;
    select.value = 'oldest';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;

    const text = element.shadowRoot?.textContent || '';
    expect(text.indexOf('OLDEST_TURN')).to.be.lessThan(
      text.indexOf('NEWEST_TURN')
    );
  });

  it('orders messages inside a turn to match the turn sort', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'TURN_PROMPT' },
        { role: 'assistant', text: 'TURN_REPLY' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    // Newest-first (default): the latest message of the turn renders first.
    let text = element.shadowRoot?.textContent || '';
    expect(text.indexOf('TURN_REPLY')).to.be.lessThan(
      text.indexOf('TURN_PROMPT')
    );

    // Oldest-first restores natural conversation order.
    const select = element.shadowRoot?.querySelector(
      'select[aria-label="Sort turns"]'
    ) as HTMLSelectElement;
    select.value = 'oldest';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;
    text = element.shadowRoot?.textContent || '';
    expect(text.indexOf('TURN_PROMPT')).to.be.lessThan(
      text.indexOf('TURN_REPLY')
    );
  });

  it('collapses the re-sent (cached) prefix inside full request context', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'EARLIER_TURN_MESSAGE' },
      ]),
      previewEvent(
        'e2',
        '2026-06-07T12:01:00Z',
        [
          { role: 'user', text: 'EARLIER_TURN_MESSAGE' },
          { role: 'user', text: 'FRESH_TAIL_MESSAGE' },
        ],
        { usage_details: { prompt_tokens_details: { cached_tokens: 640 } } }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    // Expand the SECOND turn's full context (its request re-sends turn 1).
    element.eventDetails = {
      e2: {
        ...events[1],
        payload: {
          ...events[1].payload,
          request: {
            messages: [
              { role: 'system', content: 'CACHED_SYSTEM_PROMPT' },
              { role: 'user', content: 'EARLIER_TURN_MESSAGE' },
              { role: 'user', content: 'FRESH_TAIL_MESSAGE' },
            ],
          },
        },
      },
    };
    const expandButtons = Array.from(
      element.shadowRoot?.querySelectorAll('sl-button') || []
    ).filter((button) =>
      (button.textContent || '').includes('Expand full context')
    ) as HTMLElement[];
    // Newest-first: the first expand button belongs to the newest turn (e2).
    expandButtons[0].click();
    await element.updateComplete;
    await waitUntil(() =>
      element.shadowRoot?.querySelector('.cached-prefix-details')
    );

    const prefix = element.shadowRoot?.querySelector(
      '.cached-prefix-details'
    ) as HTMLElement & { open?: boolean };
    expect(prefix, 'cached prefix container present').to.exist;
    // Collapsed by default, labelled with the count and cache annotation.
    expect(Boolean(prefix.open)).to.equal(false);
    const summaryText = (
      prefix.querySelector('[slot="summary"]')?.textContent || ''
    ).replace(/\s+/g, ' ');
    expect(summaryText).to.contain('re-sent from previous turns');
    expect(summaryText).to.contain('640');
    // The prefix holds ONLY the re-sent context; the fresh tail stays outside.
    expect(prefix.textContent).to.contain('CACHED_SYSTEM_PROMPT');
    expect(prefix.textContent).to.contain('EARLIER_TURN_MESSAGE');
    expect(prefix.textContent).to.not.contain('FRESH_TAIL_MESSAGE');
  });

  it('shows the full context unsplit when no delta message matches', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'PREVIEW_ONLY_TEXT' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    // The raw request text differs from the preview (e.g. truncation), so no
    // signature matches: nothing must be hidden as "cached".
    element.eventDetails = {
      e1: {
        ...events[0],
        payload: {
          ...events[0].payload,
          request: {
            messages: [
              { role: 'system', content: 'RAW_SYSTEM_PROMPT' },
              { role: 'user', content: 'RAW_DIVERGENT_TEXT' },
            ],
          },
        },
      },
    };
    const expandButton = Array.from(
      element.shadowRoot?.querySelectorAll('sl-button') || []
    ).find((button) =>
      (button.textContent || '').includes('Expand full context')
    ) as HTMLElement;
    expandButton.click();
    await element.updateComplete;
    await waitUntil(() =>
      (element.shadowRoot?.textContent || '').includes('RAW_SYSTEM_PROMPT')
    );
    expect(element.shadowRoot?.querySelector('.cached-prefix-details')).to.not
      .exist;
  });

  it('hides turns below the token threshold', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'CHEAP_TURN' }],
        { total_tokens: 10, estimated_cost: 0.001 }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:05:00Z',
        [{ role: 'user', text: 'EXPENSIVE_TURN' }],
        { total_tokens: 5000, estimated_cost: 1.5 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    expect(element.shadowRoot?.textContent || '').to.include('CHEAP_TURN');

    const input = element.shadowRoot?.querySelector(
      'input[aria-label="Threshold"]'
    ) as HTMLInputElement;
    input.value = '1000';
    input.dispatchEvent(new Event('input'));
    await element.updateComplete;

    const text = element.shadowRoot?.textContent || '';
    expect(text).to.include('EXPENSIVE_TURN');
    expect(text).to.not.include('CHEAP_TURN');
  });

  it('filters by event type (tool calls only)', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'PLAIN_MESSAGE_TURN' },
      ]),
      previewEvent('e2', '2026-06-07T12:05:00Z', [
        { role: 'tool', text: 'TOOL_CALL_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const select = element.shadowRoot?.querySelector(
      'select[aria-label="Filter by type"]'
    ) as HTMLSelectElement;
    select.value = 'tools';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;

    const text = element.shadowRoot?.textContent || '';
    expect(text).to.include('TOOL_CALL_TURN');
    expect(text).to.not.include('PLAIN_MESSAGE_TURN');
  });

  it('expands a turn to show full request context, requesting detail', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'EXPAND_ME' },
      ]),
    ];
    let requestedEventId: string | null = null;
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        @session-event-detail-requested=${(event: CustomEvent) => {
          requestedEventId = event.detail.eventId;
        }}
      ></session-replay-panel>
    `);
    const expandButton = Array.from(
      element.shadowRoot?.querySelectorAll('sl-button') || []
    ).find((button) =>
      (button.textContent || '').includes('Expand full context')
    ) as HTMLElement;
    expect(expandButton, 'expand button present').to.exist;
    expandButton.click();
    await element.updateComplete;
    expect(requestedEventId).to.equal('e1');

    // Provide the lazily-loaded detail; the full context message list renders.
    element.eventDetails = {
      e1: {
        ...events[0],
        payload: {
          ...events[0].payload,
          request: {
            messages: [
              { role: 'system', content: 'FULL_CONTEXT_SYSTEM_PROMPT' },
              { role: 'user', content: 'EXPAND_ME' },
            ],
          },
          upstream_request_id: 'gen-example',
          upstream_parameters: {
            model: 'example/model',
            output_format: { type: 'json_object' },
            schema_in_instructions: true,
          },
        },
      },
    };
    await element.updateComplete;
    await waitUntil(() =>
      (element.shadowRoot?.textContent || '').includes(
        'FULL_CONTEXT_SYSTEM_PROMPT'
      )
    );
    expect(element.shadowRoot?.textContent || '').to.include(
      'FULL_CONTEXT_SYSTEM_PROMPT'
    );
    expect(element.shadowRoot?.textContent || '').to.include('gen-example');
    expect(element.shadowRoot?.textContent || '').to.include(
      'Served by: Not reported'
    );
    expect(
      element.shadowRoot?.querySelector(
        'sl-details[summary="Effective upstream request"]'
      )?.textContent
    ).to.include('json_object');
  });

  it('says what a request did in words, not the stored enum', async () => {
    // The Replay view's per-message metric pill is the badge that printed the
    // gateway's stored `outcome` verbatim. Drive the real render path.
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'OUTCOME_ME' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="replay"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    await waitUntil(
      () => Boolean(element.shadowRoot?.querySelector('.message-metrics')),
      'request metrics did not render'
    );

    const pill = element.shadowRoot?.querySelector(
      '.message-metrics .metric-pill'
    ) as HTMLElement;
    const pillText = (pill.textContent || '').replace(/\s+/g, ' ').trim();
    expect(pillText).to.include('Succeeded');
    expect(pillText).to.not.include('success');
    expect(pill.classList.contains('success')).to.be.true;
  });

  // --- Fix 1: per-message "show full message" toggle ------------------------

  it('expands and collapses a single long message per-message', async () => {
    const longA = 'A'.repeat(2500);
    const longB = 'B'.repeat(2500);
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'system', text: longA },
        { role: 'user', text: longB },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const lengths = () =>
      Array.from(element.shadowRoot!.querySelectorAll('.message-text')).map(
        (node) => (node.textContent || '').length
      );
    const toggleButtons = () =>
      Array.from(element.shadowRoot!.querySelectorAll('sl-button')).filter(
        (button) => (button.textContent || '').includes('Show full message')
      ) as HTMLElement[];

    const before = lengths();
    expect(before.length, 'two truncated bubbles').to.equal(2);
    expect(before[0]).to.be.lessThan(2000);
    expect(before[1]).to.be.lessThan(2000);
    expect(toggleButtons().length).to.equal(2);

    // Expand ONLY the second message.
    toggleButtons()[1].click();
    await element.updateComplete;
    const afterExpand = lengths();
    expect(afterExpand[0], 'first stays collapsed').to.equal(before[0]);
    expect(afterExpand[1], 'second expands').to.equal(2500);

    // The expanded message now offers a Collapse control; collapse it again.
    const collapseButton = Array.from(
      element.shadowRoot!.querySelectorAll('sl-button')
    ).find((button) =>
      (button.textContent || '').includes('Collapse message')
    ) as HTMLElement;
    expect(collapseButton, 'collapse button present').to.exist;
    collapseButton.click();
    await element.updateComplete;
    const afterCollapse = lengths();
    expect(afterCollapse[1], 'second collapses again').to.equal(before[1]);
    expect(afterCollapse[0], 'first untouched').to.equal(before[0]);
  });

  // --- Fix 2: activity (operator) turns labelled correctly, no stat zeros ---

  it('labels operator activity turns and suppresses 0 stats', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[]}
        .activity=${[
          {
            activity_type: 'agent_control_message',
            timestamp: '2026-06-07T12:05:00Z',
            title: 'Operator message',
            summary: 'Please inspect the failing test.',
            status: 'delivered',
            api_usage_id: null,
            tool_name: null,
            server_name: null,
            auth_subject_type: null,
            api_key_id: null,
            api_key_name: null,
            estimated_cost: null,
            total_tokens: null,
            metadata: { role: 'user' },
          },
        ]}
      ></session-replay-panel>
    `);
    const title = element.shadowRoot?.querySelector('.chat-turn-title');
    expect(title?.textContent || '').to.contain('Operator message');
    expect(title?.textContent || '').to.not.contain('Developer message');

    // The activity turn must NOT show the meaningless 0-stat header pills.
    const turn = element.shadowRoot?.querySelector('.chat-turn');
    const header = turn?.querySelector('.chat-turn-header');
    const headerText = (header?.textContent || '').replace(/\s+/g, ' ');
    expect(headerText).to.not.contain('0 tok');
    expect(headerText).to.not.contain('$0.00');
    expect(headerText).to.not.contain('0 tools');
    expect(turn?.querySelectorAll('.chat-turn-stat').length).to.equal(0);
  });

  // --- Fix 3: cached tokens surfaced when present, omitted when absent ------

  it('shows cached tokens in the turn header when present', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'Hello cached' }],
        {
          total_tokens: 15463,
          usage_details: { prompt_tokens_details: { cached_tokens: 14210 } },
        }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const text = (
      element.shadowRoot?.querySelector('.chat-turn-header')?.textContent || ''
    ).replace(/\s+/g, ' ');
    expect(text).to.contain('cached');
    expect(text).to.contain('14.2k cached');
  });

  it('reads Anthropic cache_read_input_tokens too', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'Hello anthropic' }],
        { total_tokens: 9000, cache_read_input_tokens: 512 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const text = (
      element.shadowRoot?.querySelector('.chat-turn-header')?.textContent || ''
    ).replace(/\s+/g, ' ');
    expect(text).to.contain('512 cached');
  });

  it('omits the cached annotation when no cache fields are present', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'No cache here' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const text =
      element.shadowRoot?.querySelector('.chat-turn-header')?.textContent || '';
    expect(text).to.not.contain('cached');
  });

  // --- Fix 4: slider <-> number input stay in sync --------------------------

  it('keeps the threshold slider and number input in sync', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'CHEAP_TURN' }],
        { total_tokens: 100, estimated_cost: 0.001 }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:05:00Z',
        [{ role: 'user', text: 'EXPENSIVE_TURN' }],
        { total_tokens: 8000, estimated_cost: 2 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const slider = element.shadowRoot?.querySelector(
      'sl-range[aria-label="Threshold slider"]'
    ) as HTMLInputElement & { value: number };
    const input = element.shadowRoot?.querySelector(
      'input[aria-label="Threshold"]'
    ) as HTMLInputElement;
    expect(slider, 'slider present').to.exist;

    // Move the slider -> number input + filtering update.
    slider.value = 5000;
    slider.dispatchEvent(new Event('sl-input'));
    await element.updateComplete;
    expect(Number(input.value)).to.equal(5000);
    let text = element.shadowRoot?.textContent || '';
    expect(text).to.include('EXPENSIVE_TURN');
    expect(text).to.not.include('CHEAP_TURN');

    // Type into the number input -> slider follows.
    input.value = '50';
    input.dispatchEvent(new Event('input'));
    await element.updateComplete;
    expect(Number(slider.value)).to.equal(50);
    text = element.shadowRoot?.textContent || '';
    expect(text).to.include('CHEAP_TURN');
    expect(text).to.include('EXPENSIVE_TURN');
  });

  // --- Win 1: whole-session cost-summary bar --------------------------------

  it('renders an aggregated session cost-summary bar', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [
          { role: 'user', text: 'First request' },
          { role: 'tool', text: 'tool call one' },
        ],
        {
          total_tokens: 1000,
          prompt_tokens: 800,
          completion_tokens: 200,
          estimated_cost: 0.25,
          usage_details: { prompt_tokens_details: { cached_tokens: 400 } },
        }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:01:00Z',
        [
          { role: 'user', text: 'Second request' },
          { role: 'tool', text: 'tool call two' },
        ],
        {
          total_tokens: 2000,
          prompt_tokens: 1200,
          completion_tokens: 800,
          estimated_cost: 0.75,
          outcome: 'error',
          status_code: 500,
          usage_details: { prompt_tokens_details: { cached_tokens: 200 } },
        }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const bar = element.shadowRoot?.querySelector('.chat-summary-bar');
    expect(bar, 'summary bar present').to.exist;
    const text = (bar?.textContent || '').replace(/\s+/g, ' ');
    // Total cost = 0.25 + 0.75 = 1.00.
    expect(text).to.contain('$1.00');
    // Total tokens = 1000 + 2000 = 3000.
    expect(text).to.contain('3,000');
    // Cached tokens = 400 + 200 = 600; prompt tokens = 2000 -> 30%.
    expect(text).to.contain('600 cached');
    expect(text).to.contain('30%');
    // Tool calls = 1 + 1 = 2; requests = 2; outcome 1 ok / 1 failed.
    expect(text).to.contain('1 ok / 1 failed');
    expect(text).to.match(/Requests\s*2/i);
  });

  it('omits the summary bar when there are no request turns', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[]}
      ></session-replay-panel>
    `);
    expect(element.shadowRoot?.querySelector('.chat-summary-bar')).to.not.exist;
  });

  // --- Win 2: highlight the single most-expensive turn ----------------------

  it('marks only the single most-expensive request turn', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'CHEAP_TURN' }],
        { estimated_cost: 0.01 }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:01:00Z',
        [{ role: 'user', text: 'PRICEY_TURN' }],
        { estimated_cost: 2.5 }
      ),
      previewEvent(
        'e3',
        '2026-06-07T12:02:00Z',
        [{ role: 'user', text: 'MID_TURN' }],
        { estimated_cost: 0.5 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const marked = element.shadowRoot?.querySelectorAll(
      '.chat-turn.most-expensive'
    );
    expect(marked?.length, 'exactly one turn marked').to.equal(1);
    expect(marked?.[0].textContent || '').to.contain('PRICEY_TURN');
    expect(marked?.[0].textContent || '').to.contain('Most expensive');
  });

  it('does not mark a most-expensive turn with a single request', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'ONLY_TURN' }],
        { estimated_cost: 2.5 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    expect(
      element.shadowRoot?.querySelectorAll('.chat-turn.most-expensive').length
    ).to.equal(0);
  });

  it('does not mark a most-expensive turn when all costs are zero', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'FREE_ONE' }],
        { estimated_cost: 0 }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:01:00Z',
        [{ role: 'user', text: 'FREE_TWO' }],
        { estimated_cost: 0 }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    expect(
      element.shadowRoot?.querySelectorAll('.chat-turn.most-expensive').length
    ).to.equal(0);
  });

  // --- UX: relative timestamps with absolute on hover -----------------------

  it('shows a relative turn timestamp with the absolute time on hover', async () => {
    // Mid-minute anchor: even if fixture setup takes a few seconds, the
    // elapsed time stays within the "5m ago" minute, keeping the assertion
    // deterministic without faking the clock.
    const fiveAndAHalfMinutesAgo = new Date(
      Date.now() - 5.5 * 60 * 1000
    ).toISOString();
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', fiveAndAHalfMinutesAgo, [
        { role: 'user', text: 'RECENT_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const time = element.shadowRoot?.querySelector(
      '.chat-turn-time'
    ) as HTMLElement;
    expect(time, 'turn time present').to.exist;
    expect(time.textContent || '').to.match(/5m ago/);
    // The precise timestamp stays one hover away.
    expect(time.getAttribute('title') || '').to.not.equal('');
  });

  // --- UX: clickable summary-bar stats jump to turns -------------------------

  it('jumps to the most-expensive turn from the Cost summary stat', async () => {
    // jsdom-less browsers in the test runner may lack scrollIntoView on some
    // elements; stub it so the click handler can run end to end.
    const originalScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = () => {};
    try {
      const events: FlowGatewayEvent[] = [
        previewEvent(
          'e1',
          '2026-06-07T12:00:00Z',
          [{ role: 'user', text: 'CHEAP_TURN' }],
          { estimated_cost: 0.01 }
        ),
        previewEvent(
          'e2',
          '2026-06-07T12:01:00Z',
          [{ role: 'user', text: 'PRICEY_TURN' }],
          { estimated_cost: 2.5 }
        ),
      ];
      const element = await fixture<SessionReplayPanel>(html`
        <session-replay-panel
          replayMode="chat"
          .session=${SESSION}
          .events=${events}
        ></session-replay-panel>
      `);
      const costLink = Array.from(
        element.shadowRoot?.querySelectorAll('button.chat-summary-link') || []
      ).find((button) =>
        (button.textContent || '').includes('Cost')
      ) as HTMLElement;
      expect(costLink, 'clickable Cost stat present').to.exist;
      costLink.click();
      await element.updateComplete;
      const highlighted = element.shadowRoot?.querySelector(
        '.chat-turn.jump-highlight'
      );
      expect(highlighted, 'a turn is highlighted').to.exist;
      expect(highlighted?.getAttribute('data-event-id')).to.equal('e2');
    } finally {
      Element.prototype.scrollIntoView = originalScrollIntoView;
    }
  });

  it('jumps to the first failed turn from the Outcome summary stat', async () => {
    const originalScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = () => {};
    try {
      const events: FlowGatewayEvent[] = [
        previewEvent('e1', '2026-06-07T12:00:00Z', [
          { role: 'user', text: 'OK_TURN' },
        ]),
        previewEvent(
          'e2',
          '2026-06-07T12:01:00Z',
          [{ role: 'user', text: 'FAILED_TURN' }],
          { outcome: 'error', status_code: 500 }
        ),
      ];
      const element = await fixture<SessionReplayPanel>(html`
        <session-replay-panel
          replayMode="chat"
          .session=${SESSION}
          .events=${events}
        ></session-replay-panel>
      `);
      const outcomeLink = Array.from(
        element.shadowRoot?.querySelectorAll('button.chat-summary-link') || []
      ).find((button) =>
        (button.textContent || '').includes('Outcome')
      ) as HTMLElement;
      expect(outcomeLink, 'clickable Outcome stat present').to.exist;
      outcomeLink.click();
      await element.updateComplete;
      const highlighted = element.shadowRoot?.querySelector(
        '.chat-turn.jump-highlight'
      );
      expect(highlighted, 'a turn is highlighted').to.exist;
      expect(highlighted?.getAttribute('data-event-id')).to.equal('e2');
      expect(highlighted?.textContent || '').to.contain('FAILED_TURN');
    } finally {
      Element.prototype.scrollIntoView = originalScrollIntoView;
    }
  });

  // --- UX: keyboard navigation over the chat thread --------------------------

  it('navigates turns with j/k and expands with Enter', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
      previewEvent('e2', '2026-06-07T12:01:00Z', [
        { role: 'user', text: 'SECOND_TURN' },
      ]),
    ];
    let requestedEventId: string | null = null;
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
        @session-event-detail-requested=${(event: CustomEvent) => {
          requestedEventId = event.detail.eventId;
        }}
      ></session-replay-panel>
    `);
    const turns = Array.from(
      element.shadowRoot?.querySelectorAll('.chat-turn') || []
    ) as HTMLElement[];
    expect(turns.length).to.equal(2);
    turns[0].focus();
    expect(element.shadowRoot?.activeElement).to.equal(turns[0]);

    // j moves focus to the next turn in DOM order.
    turns[0].dispatchEvent(
      new KeyboardEvent('keydown', { key: 'j', bubbles: true, composed: true })
    );
    await element.updateComplete;
    expect(element.shadowRoot?.activeElement).to.equal(turns[1]);

    // Enter toggles full-context expansion of the focused turn, which lazily
    // requests the event detail (same contract as clicking the expand button).
    turns[1].dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Enter',
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    expect(requestedEventId).to.equal(turns[1].getAttribute('data-event-id'));

    // k moves focus back to the previous turn.
    turns[1].dispatchEvent(
      new KeyboardEvent('keydown', { key: 'k', bubbles: true, composed: true })
    );
    await element.updateComplete;
    expect(element.shadowRoot?.activeElement).to.equal(turns[0]);
  });

  it('supports arrow keys, Home/End, and o for expansion', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'TURN_ONE' },
      ]),
      previewEvent('e2', '2026-06-07T12:01:00Z', [
        { role: 'user', text: 'TURN_TWO' },
      ]),
      previewEvent('e3', '2026-06-07T12:02:00Z', [
        { role: 'user', text: 'TURN_THREE' },
      ]),
    ];
    let requestedEventId: string | null = null;
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
        @session-event-detail-requested=${(event: CustomEvent) => {
          requestedEventId = event.detail.eventId;
        }}
      ></session-replay-panel>
    `);
    const turns = Array.from(
      element.shadowRoot?.querySelectorAll('.chat-turn') || []
    ) as HTMLElement[];
    expect(turns.length).to.equal(3);
    const press = (target: HTMLElement, key: string) =>
      target.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, composed: true })
      );

    turns[0].focus();
    press(turns[0], 'ArrowDown');
    expect(element.shadowRoot?.activeElement).to.equal(turns[1]);
    press(turns[1], 'ArrowUp');
    expect(element.shadowRoot?.activeElement).to.equal(turns[0]);
    press(turns[0], 'End');
    expect(element.shadowRoot?.activeElement).to.equal(turns[2]);
    press(turns[2], 'Home');
    expect(element.shadowRoot?.activeElement).to.equal(turns[0]);

    // o expands the focused turn, same as Enter.
    press(turns[0], 'o');
    await element.updateComplete;
    expect(requestedEventId).to.equal(turns[0].getAttribute('data-event-id'));
  });

  it('ignores navigation keys originating from interactive controls', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'TURN_ONE' },
      ]),
      previewEvent('e2', '2026-06-07T12:01:00Z', [
        { role: 'user', text: 'TURN_TWO' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
      ></session-replay-panel>
    `);
    const turns = Array.from(
      element.shadowRoot?.querySelectorAll('.chat-turn') || []
    ) as HTMLElement[];
    turns[0].focus();
    // Simulate a keystroke whose composedPath starts at a button inside the
    // turn (e.g. the expand button): navigation must not steal it.
    const button = turns[0].querySelector('sl-button') as HTMLElement;
    expect(button, 'a button exists inside the turn').to.exist;
    button.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'j', bubbles: true, composed: true })
    );
    await element.updateComplete;
    // Focus did not move: the keystroke belonged to the control.
    expect(element.shadowRoot?.activeElement).to.equal(turns[0]);
  });

  it('annotates turns with measured idle cache expiry from optimize profile', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'TURN_ONE' },
      ]),
      previewEvent('e2', '2026-06-07T12:11:00Z', [
        { role: 'user', text: 'TURN_TWO' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${events}
        .optimizationResult=${{
          generated_by: 'local',
          suggestions: [],
          context_profile: {
            session_id: 'session-1',
            analyzed_event_count: 2,
            total_prompt_tokens: 1000,
            total_completion_tokens: 100,
            cache_profile: {
              idle_expiry_events: [
                {
                  event_id: 'e2',
                  previous_event_id: 'e1',
                  idle_seconds: 660,
                  rewritten_tokens: 8000,
                  measured_extra_cost_usd: 0.0276,
                },
              ],
            },
          },
        }}
      ></session-replay-panel>
    `);
    await element.updateComplete;
    const notes = Array.from(
      element.shadowRoot?.querySelectorAll(
        '[data-testid="idle-cache-expiry"]'
      ) || []
    );
    expect(notes.length).to.equal(1);
    const text = (notes[0].textContent || '').replace(/\s+/g, ' ');
    expect(text).to.include('idle 11m');
    expect(text).to.include('cache expired');
    expect(text).to.include('extra');
    expect(text).to.include('8,000');
  });
  it('jumps to a deep linked turn named by its api usage id', async () => {
    // A search snippet names the turn by the api usage id the corpus stores,
    // and the transcript keys turns by event id, so the payload bridges them.
    const events: FlowGatewayEvent[] = [
      previewEvent(
        'e1',
        '2026-06-07T12:00:00Z',
        [{ role: 'user', text: 'FIRST_TURN' }],
        { api_usage_id: 'usage-1' }
      ),
      previewEvent(
        'e2',
        '2026-06-07T12:01:00Z',
        [{ role: 'user', text: 'SECOND_TURN' }],
        { api_usage_id: 'usage-2' }
      ),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .focusEventId=${'usage-2'}
      ></session-replay-panel>
    `);
    await waitUntil(
      () =>
        Boolean(element.shadowRoot?.querySelector('.chat-turn.jump-highlight')),
      'The deep linked turn was never jumped to'
    );
    const highlighted = element.shadowRoot!.querySelector(
      '.chat-turn.jump-highlight'
    )!;
    expect(highlighted.getAttribute('data-event-id')).to.equal('e2');
  });

  it('jumps to a delivered note named by its note id', async () => {
    // A note is a timeline row with no gateway twin: the Notes tab links
    // to it by note id, and the activity row carries that id.
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
    ];
    const activity = [
      {
        activity_type: 'agent_control_message',
        timestamp: '2026-06-07T12:00:30Z',
        title: 'Operator message',
        summary: 'rebase first',
        status: 'delivered',
        metadata: { kind: 'operator_note', note_id: 'note-7', role: 'user' },
      },
    ] as unknown as RuntimeSessionActivityItem[];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .activity=${activity}
        .focusEventId=${'note-7'}
      ></session-replay-panel>
    `);
    await waitUntil(
      () =>
        Boolean(element.shadowRoot?.querySelector('.chat-turn.jump-highlight')),
      'The linked note was never jumped to'
    );
    const highlighted = element.shadowRoot!.querySelector(
      '.chat-turn.jump-highlight'
    )!;
    expect(highlighted.getAttribute('data-note-id')).to.equal('note-7');
    expect(highlighted.textContent).to.contain('rebase first');
  });

  it('jumps to a linked note whose activity arrives after the focus', async () => {
    // A second note linked in a loaded session: the focus moves first, the
    // events search gives up, and the note arrives with the next read.
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .hasMoreEvents=${false}
        .focusEventId=${'note-9'}
      ></session-replay-panel>
    `);
    await element.updateComplete;
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('.chat-turn.jump-highlight')).to.be
      .null;
    element.activity = [
      {
        activity_type: 'agent_control_message',
        timestamp: '2026-06-07T12:00:30Z',
        title: 'Operator message',
        summary: 'late note',
        status: 'delivered',
        metadata: { kind: 'operator_note', note_id: 'note-9', role: 'user' },
      },
    ] as unknown as RuntimeSessionActivityItem[];
    await waitUntil(
      () =>
        Boolean(element.shadowRoot?.querySelector('.chat-turn.jump-highlight')),
      'The late note was never jumped to'
    );
    expect(
      element
        .shadowRoot!.querySelector('.chat-turn.jump-highlight')!
        .getAttribute('data-note-id')
    ).to.equal('note-9');
  });

  it('lands on a note again after the focus moved away and back', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
    ];
    const activity = [
      {
        activity_type: 'agent_control_message',
        timestamp: '2026-06-07T12:00:30Z',
        title: 'Operator message',
        summary: 'rebase first',
        status: 'delivered',
        metadata: { kind: 'operator_note', note_id: 'note-7', role: 'user' },
      },
    ] as unknown as RuntimeSessionActivityItem[];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .activity=${activity}
        .focusEventId=${'note-7'}
      ></session-replay-panel>
    `);
    const highlighted = () =>
      element.shadowRoot?.querySelector('.chat-turn.jump-highlight') || null;
    await waitUntil(() => highlighted(), 'first jump');
    highlighted()!.classList.remove('jump-highlight');
    element.focusEventId = 'e1';
    await waitUntil(
      () => highlighted()?.getAttribute('data-event-id') === 'e1',
      'jump to the event'
    );
    highlighted()!.classList.remove('jump-highlight');
    element.focusEventId = 'note-7';
    await waitUntil(
      () => highlighted()?.getAttribute('data-note-id') === 'note-7',
      'Returning to the note did not land again'
    );
  });

  it('jumps to a deep linked turn named by its event id', async () => {
    // A tool_call snippet names the activity row id, which is also the
    // gateway event id the transcript already keys turns by.
    const events: FlowGatewayEvent[] = [
      previewEvent('tool-7', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
      previewEvent('tool-8', '2026-06-07T12:01:00Z', [
        { role: 'user', text: 'SECOND_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .focusEventId=${'tool-7'}
      ></session-replay-panel>
    `);
    await waitUntil(
      () =>
        Boolean(element.shadowRoot?.querySelector('.chat-turn.jump-highlight')),
      'The tool-call turn was never jumped to'
    );
    const highlighted = element.shadowRoot!.querySelector(
      '.chat-turn.jump-highlight'
    )!;
    expect(highlighted.getAttribute('data-event-id')).to.equal('tool-7');
  });

  it('stops looking once events have loaded without a matching turn', async () => {
    const events: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'ONLY_TURN' },
      ]),
    ];
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events}
        .focusEventId=${'runtime-session-1'}
      ></session-replay-panel>
    `);
    await element.updateComplete;
    expect((element as any).jumpedFocusEventId).to.equal('runtime-session-1');
    expect(
      element.shadowRoot?.querySelector('.chat-turn.jump-highlight')
    ).to.equal(null);
    expect(
      element.shadowRoot?.querySelector('[data-testid="focus-jump-hint"]')
        ?.textContent
    ).to.contain('not in the loaded transcript');

    element.events = [
      ...events,
      previewEvent('e2', '2026-06-07T12:02:00Z', [
        { role: 'user', text: 'LATER' },
      ]),
    ];
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('.chat-turn.jump-highlight')
    ).to.equal(null);
  });

  it('pages forward when the focused turn is not on the first page', async () => {
    // The transcript only holds one page. A search hit past that page used
    // to land at the top with no hint and no further request.
    const firstPage: FlowGatewayEvent[] = [
      previewEvent('e1', '2026-06-07T12:00:00Z', [
        { role: 'user', text: 'FIRST_TURN' },
      ]),
    ];
    const later = previewEvent(
      'e-late',
      '2026-06-07T12:40:00Z',
      [{ role: 'user', text: 'LATER_TURN' }],
      { api_usage_id: 'usage-late' }
    );
    let pageRequests = 0;
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${firstPage}
        .hasMoreEvents=${true}
        .focusEventId=${'usage-late'}
        @session-events-page-requested=${() => {
          pageRequests += 1;
        }}
      ></session-replay-panel>
    `);
    await waitUntil(
      () => pageRequests > 0,
      'The panel never asked for the next page of events'
    );
    expect(
      element.shadowRoot?.querySelector('.chat-turn.jump-highlight')
    ).to.equal(null);
    await waitUntil(
      () =>
        Boolean(
          element.shadowRoot?.querySelector('[data-testid="focus-jump-hint"]')
        ),
      'The not-yet-loaded hint never appeared'
    );
    const hint = element.shadowRoot!.querySelector(
      '[data-testid="focus-jump-hint"]'
    )!;
    expect(hint.textContent).to.contain('Loading earlier turns');

    element.events = [...firstPage, later];
    element.hasMoreEvents = false;
    await element.updateComplete;
    await waitUntil(
      () =>
        Boolean(element.shadowRoot?.querySelector('.chat-turn.jump-highlight')),
      'The paged-in turn was never jumped to'
    );
    const highlighted = element.shadowRoot!.querySelector(
      '.chat-turn.jump-highlight'
    )!;
    expect(highlighted.getAttribute('data-event-id')).to.equal('e-late');
    expect(
      element.shadowRoot?.querySelector('[data-testid="focus-jump-hint"]')
    ).to.equal(null);
  });
});

describe('SessionReplayPanel Requests summary and replay start', () => {
  function summaryText(element: SessionReplayPanel): string {
    return (
      element.shadowRoot?.querySelector('.chat-summary-bar')?.textContent || ''
    ).replace(/\s+/g, ' ');
  }

  it('token total equals the session header total', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .sessionTotalTokens=${21631}
        .events=${[
          previewEvent(
            'e1',
            '2026-06-07T12:00:00Z',
            [{ role: 'user', text: 'go' }],
            {
              total_tokens: 500,
              prompt_tokens: 100,
              completion_tokens: 400,
              usage_details: { prompt_tokens_details: { cached_tokens: 9000 } },
            }
          ),
        ]}
      ></session-replay-panel>
    `);
    const text = summaryText(element);
    expect(text).to.match(/Tokens\s*21,631/);
    // A cached share above 100% is impossible.
    const pct = /(\d+)%/.exec(text);
    expect(pct).to.not.equal(null);
    expect(Number(pct![1])).to.be.at.most(100);
    // The share names its denominator (#2591).
    expect(text).to.contain('% of prompt');
    const sub = element.shadowRoot?.querySelector(
      '[data-testid="chat-summary-cached"]'
    );
    expect(sub?.getAttribute('title')).to.contain('cache writes');
  });

  it('tools count comes from tool rows', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${[
          previewEvent(
            'e1',
            '2026-06-07T12:00:00Z',
            [{ role: 'user', text: 'run it' }],
            {
              tools: [
                {
                  kind: 'call',
                  call_id: 'c1',
                  name: 'exec_command',
                  text: '{"cmd": "ls"}',
                },
                { kind: 'result', call_id: 'c1', text: 'a' },
                {
                  kind: 'call',
                  call_id: 'c2',
                  name: 'exec_command',
                  text: '{"cmd": "pwd"}',
                },
              ],
            }
          ),
        ]}
        .activity=${[
          {
            activity_type: 'tool_call',
            timestamp: '2026-06-07T12:00:01Z',
            title: 'Bash',
            summary: 'ls',
            status: 'completed',
            api_usage_id: null,
            tool_name: 'Bash',
            server_name: null,
            auth_subject_type: null,
            api_key_id: null,
            api_key_name: null,
            estimated_cost: null,
            total_tokens: null,
          } as RuntimeSessionActivityItem,
        ]}
      ></session-replay-panel>
    `);
    // Two calls; the hook row for `ls` merges into its gateway row.
    expect(summaryText(element)).to.match(/Tools\s*2\b/);
  });

  it('replay starts at the first real prompt', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="replay"
        .session=${SESSION}
        .events=${[
          previewEvent('e1', '2026-06-07T12:00:00Z', [
            { role: 'system', text: 'You are Codex, a coding agent.' },
            {
              role: 'user',
              text: '# AGENTS.md instructions for /repo\nUse ruff.',
            },
            { role: 'user', text: 'Move the Columns button' },
            { role: 'assistant', text: 'Looking' },
          ]),
          previewEvent('e2', '2026-06-07T12:01:00Z', [
            { role: 'assistant', text: 'Done' },
          ]),
        ]}
      ></session-replay-panel>
    `);
    await element.updateComplete;
    const internals = element as unknown as {
      replayIndex: number;
      getVisibleReplayMessages(): Array<{ text: string | null }>;
    };
    const controls = element.shadowRoot!.querySelectorAll('.transport-button');
    expect(
      Array.from(controls, (button) => button.getAttribute('aria-label'))
    ).to.deep.equal([
      'Jump to start',
      'Previous event',
      'Play',
      'Next event',
      'Jump to end',
    ]);
    const messages = internals.getVisibleReplayMessages();
    expect(messages[internals.replayIndex]?.text).to.equal(
      'Move the Columns button'
    );
  });
});

describe('SessionReplayPanel Requests search and copy', () => {
  const events = () => [
    previewEvent(
      'e1',
      '2026-06-07T12:00:00Z',
      [{ role: 'user', text: 'Review the patch' }],
      { model_alias: 'model-a', total_tokens: 1234 }
    ),
    previewEvent(
      'e2',
      '2026-06-07T12:01:00Z',
      [{ role: 'assistant', text: 'Looks good' }],
      { model_alias: 'model-b', total_tokens: 42 }
    ),
  ];

  async function search(element: SessionReplayPanel, query: string) {
    const input = element.shadowRoot!.querySelector<HTMLInputElement>(
      'input[aria-label="Search requests"]'
    )!;
    input.value = query;
    input.dispatchEvent(new Event('input'));
    await element.updateComplete;
  }

  const turns = (element: SessionReplayPanel) =>
    [...element.shadowRoot!.querySelectorAll('.chat-turn')].map((turn) =>
      turn.getAttribute('data-event-id')
    );
  const count = (element: SessionReplayPanel) =>
    element
      .shadowRoot!.querySelector('.chat-search-count')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim() ?? null;

  it('filters rows by model and message text, case-insensitively', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${events()}
      ></session-replay-panel>
    `);
    expect(turns(element)).to.deep.equal(['e2', 'e1']);
    expect(count(element)).to.equal(null);

    await search(element, 'MODEL-A');
    expect(turns(element)).to.deep.equal(['e1']);
    expect(count(element)).to.equal('1 of 2');

    await search(element, 'looks');
    expect(turns(element)).to.deep.equal(['e2']);

    await search(element, 'nothing like this');
    expect(turns(element)).to.deep.equal([]);
    expect(count(element)).to.equal('0 of 2');
    expect(element.shadowRoot!.querySelector('.empty')?.textContent).to.include(
      'No requests match'
    );

    await search(element, '');
    expect(turns(element)).to.deep.equal(['e2', 'e1']);
    expect(count(element)).to.equal(null);
  });

  it('copies the shown rows as plain text blocks', async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const copied: string[] = [];
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: async (value: string) => void copied.push(value) },
    });
    try {
      const element = await fixture<SessionReplayPanel>(html`
        <session-replay-panel
          replayMode="timeline"
          .session=${SESSION}
          .events=${events()}
        ></session-replay-panel>
      `);
      const copy = [...element.shadowRoot!.querySelectorAll('sl-button')].find(
        (button) => button.textContent?.includes('Copy as text')
      )!;
      const time = (iso: string) => new Date(iso).toLocaleString();
      const blockA = `Time: ${time('2026-06-07T12:00:00Z')}\nModel: model-a\nTokens: 1,234\nuser: Review the patch`;
      const blockB = `Time: ${time('2026-06-07T12:01:00Z')}\nModel: model-b\nTokens: 42\nassistant: Looks good`;

      copy.click();
      await waitUntil(() => copied.length === 1);
      expect(copied[0]).to.equal(`${blockB}\n\n${blockA}`);
      await element.updateComplete;
      expect(
        element.shadowRoot!.querySelector('[role="status"]')?.textContent
      ).to.include('Copied');

      await search(element, 'patch');
      copy.click();
      await waitUntil(() => copied.length === 2);
      expect(copied[1]).to.equal(blockA);
    } finally {
      if (original) Object.defineProperty(navigator, 'clipboard', original);
      else delete (navigator as { clipboard?: Clipboard }).clipboard;
    }
  });

  it('builds tool and approval row text from what the row shows', async () => {
    const element = await fixture<SessionReplayPanel>(html`
      <session-replay-panel
        replayMode="timeline"
        .session=${SESSION}
        .events=${[]}
      ></session-replay-panel>
    `);
    const internals = element as unknown as {
      approvalState: { now: number };
      chatRowText(row: unknown): { header: string[]; body: string[] };
      chatRowMatches(row: unknown, query: string): boolean;
    };
    const now = Date.parse('2026-06-07T13:00:00Z');
    internals.approvalState = { ...internals.approvalState, now };
    const tool = {
      id: 't1',
      timestamp: '2026-06-07T12:00:00Z',
      tool: { name: 'Bash', arguments: 'ls -la', result: 'README.md' },
    };
    const time = `Time: ${new Date('2026-06-07T12:00:00Z').toLocaleString()}`;
    expect(internals.chatRowText(tool)).to.deep.equal({
      header: [time, 'Tool: Bash'],
      body: ['Arguments: ls -la', 'Result: README.md'],
    });
    expect(internals.chatRowMatches(tool, 'readme')).to.equal(true);

    const approval = (status: string, expires_at?: string) => ({
      id: 'a1',
      timestamp: '2026-06-07T12:00:00Z',
      request: { tool_name: 'write_file', status, expires_at },
    });
    expect(internals.chatRowText(approval('declined')).body).to.deep.equal([
      'Denied',
    ]);
    // A pending request past its expiry reads as not answered, as on the card.
    const expired = approval('pending', '2026-06-07T12:30:00Z');
    expect(internals.chatRowText(expired).body).to.deep.equal(['Not answered']);
    expect(internals.chatRowMatches(expired, 'not answered')).to.equal(true);
    expect(internals.chatRowMatches(approval('declined'), 'denied')).to.equal(
      true
    );
  });

  it('disables copy when nothing matches and reports a failed copy', async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async () => {
          throw new Error('denied');
        },
      },
    });
    const toasts: string[] = [];
    const listener = (event: Event) =>
      toasts.push((event as CustomEvent<{ message: string }>).detail.message);
    window.addEventListener('show-toast', listener);
    const consoleError = console.error;
    console.error = () => {};
    try {
      const element = await fixture<SessionReplayPanel>(html`
        <session-replay-panel
          replayMode="timeline"
          .session=${SESSION}
          .events=${events()}
        ></session-replay-panel>
      `);
      const copy = () =>
        [...element.shadowRoot!.querySelectorAll('sl-button')].find((button) =>
          button.textContent?.includes('Copy as text')
        )!;

      copy().click();
      await waitUntil(() => toasts.length === 1);
      expect(toasts[0]).to.equal(
        'Could not copy the requests to the clipboard.'
      );
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('[role="status"]')).to.equal(
        null
      );

      await search(element, 'nothing like this');
      expect(copy().hasAttribute('disabled')).to.equal(true);

      // A type filter that leaves no rows, with no query: nothing to copy.
      await search(element, '');
      expect(copy().hasAttribute('disabled')).to.equal(false);
      (element as unknown as { chatTypeFilter: string }).chatTypeFilter =
        'tools';
      await element.updateComplete;
      expect(
        element.shadowRoot!.querySelectorAll('.chat-turn').length
      ).to.equal(0);
      expect(copy().hasAttribute('disabled')).to.equal(true);
    } finally {
      console.error = consoleError;
      window.removeEventListener('show-toast', listener);
      if (original) Object.defineProperty(navigator, 'clipboard', original);
      else delete (navigator as { clipboard?: Clipboard }).clipboard;
    }
  });
});

describe('SessionReplayPanel bounded request windows', () => {
  const makeEvent = (index: number) =>
    previewEvent(
      `window-${index}`,
      new Date(Date.UTC(2026, 0, 1) + index * 10000).toISOString(),
      [{ role: 'user', text: `Unique historical message ${index}.` }]
    );
  async function mount(count = 205) {
    return fixture<SessionReplayPanel>(
      html`<session-replay-panel
        replayMode="chat"
        .session=${SESSION}
        .events=${Array.from({ length: count }, (_, i) => makeEvent(i))}
      ></session-replay-panel>`
    );
  }
  const rows = (element: SessionReplayPanel) =>
    Array.from(
      element.renderRoot.querySelectorAll<HTMLElement>('[data-chat-row-id]')
    );
  const ids = (element: SessionReplayPanel) =>
    rows(element).map((row) => row.dataset.chatRowId);
  async function page(element: SessionReplayPanel, label: string) {
    const button = Array.from(
      element.renderRoot.querySelectorAll<HTMLElement>(
        '.chat-window-controls sl-button'
      )
    ).find((button) => button.textContent?.trim() === label)!;
    button.click();
    await element.updateComplete;
  }
  it('bounds the DOM and exposes every row in order through keyboard-accessible pages', async () => {
    const element = await mount();
    expect(rows(element)).to.have.length(100);
    expect(rows(element)[0].getAttribute('aria-setsize')).to.equal('205');
    const seen = [...ids(element)];
    await page(element, 'Next');
    seen.push(...ids(element));
    expect(element.renderRoot.querySelector('.chat-turn')).to.equal(
      element.shadowRoot?.activeElement
    );
    expect(rows(element)[0].getAttribute('aria-posinset')).to.equal('101');
    await page(element, 'Last');
    seen.push(...ids(element));
    expect(seen).to.deep.equal(
      Array.from({ length: 205 }, (_, i) => `window-${204 - i}`)
    );
    await page(element, 'Previous');
    expect(ids(element)[0]).to.equal('window-104');
    await page(element, 'First');
    expect(ids(element)[0]).to.equal('window-204');
  });
  it('keeps a historical reading anchor through live appends and older pages, then resets filters', async () => {
    const element = await mount();
    await page(element, 'Next');
    const before = ids(element);
    element.events = [...element.events, makeEvent(205)];
    await element.updateComplete;
    expect(ids(element)).to.deep.equal(before);
    element.events = [makeEvent(-1), ...element.events];
    await element.updateComplete;
    expect(ids(element)).to.deep.equal(before);
    const input = element.renderRoot.querySelector<HTMLInputElement>(
      'input[aria-label="Search requests"]'
    )!;
    input.value = 'message 0.';
    input.dispatchEvent(new Event('input'));
    await element.updateComplete;
    expect(ids(element)).to.deep.equal(['window-0']);
    input.value = '';
    input.dispatchEvent(new Event('input'));
    await element.updateComplete;
    expect(ids(element)[0]).to.equal('window-205');
  });
  it('copies all matching loaded rows independently of the visible window', async () => {
    const element = await mount();
    const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    let copied = '';
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          copied = text;
        },
      },
    });
    try {
      await page(element, 'Next');
      const button = Array.from(
        element.renderRoot.querySelectorAll<HTMLElement>('sl-button')
      ).find((button) => button.textContent?.includes('Copy as text'))!;
      button.click();
      await waitUntil(() => Boolean(copied));
      const expected = Array.from({ length: 205 }, (_, i) => 204 - i)
        .map(
          (i) =>
            `Time: ${new Date(makeEvent(i).timestamp!).toLocaleString()}\nModel: gpt-test\nTokens: 100\nuser: Unique historical message ${i}.`
        )
        .join('\n\n');
      expect(copied).to.equal(expected);
    } finally {
      if (original) Object.defineProperty(navigator, 'clipboard', original);
      else delete (navigator as { clipboard?: Clipboard }).clipboard;
    }
  });
  it('navigates across window boundaries and Home/End without losing keyboard focus', async () => {
    const element = await mount();
    const press = async (key: string) => {
      element.shadowRoot!.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, composed: true })
      );
      await element.updateComplete;
    };
    rows(element)[99].querySelector<HTMLElement>('.chat-turn')!.focus();
    await press('ArrowDown');
    expect(
      element.shadowRoot!.activeElement!.getAttribute('data-event-id')
    ).to.equal('window-104');
    await press('ArrowUp');
    expect(
      element.shadowRoot!.activeElement!.getAttribute('data-event-id')
    ).to.equal('window-105');
    await press('End');
    expect(
      element.shadowRoot!.activeElement!.getAttribute('data-event-id')
    ).to.equal('window-0');
    await press('Home');
    expect(
      element.shadowRoot!.activeElement!.getAttribute('data-event-id')
    ).to.equal('window-204');
  });
  it('reveals focused requests outside the window and only pages the server at the loaded boundary', async () => {
    const element = await mount();
    element.hasMoreEvents = true;
    element.focusEventId = 'window-0';
    await element.updateComplete;
    await waitUntil(
      () => !!element.renderRoot.querySelector('.jump-highlight')
    );
    expect(
      element.renderRoot
        .querySelector('.jump-highlight')
        ?.getAttribute('data-event-id')
    ).to.equal('window-0');
    expect(rows(element).length).to.equal(5);
    expect(!!element.renderRoot.querySelector('.event-page-sentinel')).to.equal(
      true
    );
    await page(element, 'First');
    expect(!!element.renderRoot.querySelector('.event-page-sentinel')).to.equal(
      false
    );
  });
  it('updates derived turn content on detail and event changes', async () => {
    const element = await mount(1);
    element.eventDetails = { 'window-0': makeEvent(0) };
    element.eventDetails['window-0'].payload.conversation_preview = {
      messages: [{ role: 'assistant', text: 'Changed detail' }],
    };
    await element.updateComplete;
    expect(element.renderRoot.textContent).to.include('Changed detail');
    element.events = [makeEvent(1)];
    element.eventDetails = {};
    await element.updateComplete;
    expect(element.renderRoot.textContent).to.include(
      'Unique historical message 1.'
    );
    expect(element.renderRoot.textContent).not.to.include('Changed detail');
  });
  it('preserves recording and browser-step jumps outside the rendered window', async () => {
    const element = await mount();
    element.recordingSync = {
      artifact_id: 'recording',
      skew_ms: 0,
      unmapped_activity_ids: [],
      mappings: [
        {
          activity_id: 'model-0',
          activity_type: 'model_gateway_call',
          api_usage_id: 'window-0',
          offset_ms: 1000,
          rule: 'server_skew',
          approximate: false,
        },
      ],
    };
    element.recordingActivityId = 'model-0';
    await element.updateComplete;
    expect(element.scrollToRecordingActivity('model-0')).to.equal(true);
    await element.updateComplete;
    expect(
      element.renderRoot
        .querySelector('.recording-current')
        ?.getAttribute('data-event-id')
    ).to.equal('window-0');
    await page(element, 'First');
    element.activity = [
      {
        activity_type: 'browser_step',
        activity_id: 'step-0',
        timestamp: '2025-12-31T23:00:00Z',
        title: 'Navigate',
        summary: null,
        status: 'success',
        api_usage_id: null,
        tool_name: 'navigate',
        server_name: null,
        auth_subject_type: null,
        api_key_id: null,
        api_key_name: null,
        estimated_cost: null,
        total_tokens: null,
        metadata: {
          source: 'playwright_mcp',
          source_step_id: 'step-0',
          step_index: 0,
          action: 'navigate',
        },
      },
    ];
    await element.updateComplete;
    expect(
      element.scrollToBrowserStep('browser-step-playwright_mcp-step-0')
    ).to.equal(true);
    await element.updateComplete;
    expect(
      element.shadowRoot!.activeElement?.getAttribute('data-browser-step-key')
    ).to.equal('browser-step-playwright_mcp-step-0');
    expect(element.scrollToRecordingActivity('missing')).to.equal(false);
  });

  it('deduplicates cumulative messages against history outside the window', async () => {
    const element = await mount();
    const last = makeEvent(205);
    last.payload.conversation_preview = {
      messages: [
        { role: 'user', text: 'Unique historical message 0.' },
        { role: 'assistant', text: 'New response' },
      ],
    };
    element.events = [...element.events, last];
    await element.updateComplete;
    expect(rows(element)[0].textContent).to.include('New response');
    expect(rows(element)[0].textContent).not.to.include(
      'Unique historical message 0.'
    );
    await page(element, 'Last');
    expect(element.renderRoot.textContent).to.include(
      'Unique historical message 0.'
    );
  });
  it('keeps the last focused row of the first window mounted on live append', async () => {
    const element = await mount();
    const last = rows(element)[99].querySelector<HTMLElement>('.chat-turn')!;
    last.focus();
    element.events = [...element.events, makeEvent(205)];
    await element.updateComplete;
    expect(element.shadowRoot!.activeElement).to.equal(last);
    expect(ids(element)[0]).to.equal('window-204');
    expect(ids(element)[99]).to.equal('window-105');
    expect(rows(element)).to.have.length(100);
  });
  it('resets the reading window when the mounted panel switches sessions', async () => {
    const element = await mount();
    await page(element, 'Last');
    element.session = { ...SESSION, id: 'session-2' };
    element.events = Array.from({ length: 205 }, (_, i) => makeEvent(i + 300));
    await element.updateComplete;
    expect(ids(element)[0]).to.equal('window-504');
    expect(rows(element)[0].getAttribute('aria-posinset')).to.equal('1');
    expect(rows(element)).to.have.length(100);
  });
  it('continues rendering new arrivals after First without dropping keyboard focus', async () => {
    const element = await mount();
    await page(element, 'Last');
    await page(element, 'First');
    const focused = element.shadowRoot!.activeElement;
    expect(focused?.getAttribute('data-event-id')).to.equal('window-204');
    for (const index of [205, 206]) {
      element.events = [...element.events, makeEvent(index)];
      await element.updateComplete;
      expect(ids(element)[0]).to.equal(`window-${index}`);
      expect(rows(element)[0].getAttribute('aria-posinset')).to.equal('1');
      expect(element.shadowRoot!.activeElement).to.equal(focused);
    }
    // Once following would evict keyboard focus, pause the window explicitly
    // (its range/First control reflects the historical position).
    element.events = [
      ...element.events,
      ...Array.from({ length: 100 }, (_, i) => makeEvent(i + 207)),
    ];
    await element.updateComplete;
    expect(ids(element)).to.include('window-204');
    expect(element.shadowRoot!.activeElement).to.equal(focused);
    expect(rows(element)[0].getAttribute('aria-posinset')).not.to.equal('1');
    expect(rows(element)).to.have.length(100);
  });

  it('names the two page controls separately and announces their range once', async () => {
    const element = await mount();
    const controls = Array.from(
      element.renderRoot.querySelectorAll('.chat-window-controls')
    );
    expect(
      new Set(controls.map((control) => control.getAttribute('aria-label')))
        .size
    ).to.equal(2);
    expect(
      element.renderRoot.querySelectorAll(
        '.chat-window-controls [role="status"]'
      )
    ).to.have.length(1);
    await page(element, 'Next');
    expect(
      element.renderRoot.querySelector('.chat-window-controls [role="status"]')
        ?.textContent
    ).to.include('101–200');
  });

  it('reveals and focuses an artifact beyond the first 100 loaded rows', async () => {
    const element = await mount();
    element.activity = [
      {
        activity_type: 'artifact',
        timestamp: '2025-12-31T23:00:00Z',
        title: 'Result file',
        summary: null,
        status: 'success',
        api_usage_id: null,
        tool_name: null,
        server_name: null,
        auth_subject_type: null,
        api_key_id: null,
        api_key_name: null,
        estimated_cost: null,
        total_tokens: null,
        metadata: {
          artifact: {
            id: 'historical-result',
            kind: 'file',
            name: 'result.txt',
            content_type: 'text/plain',
            size_bytes: 10,
          },
        },
      },
    ];
    await element.updateComplete;
    expect(element.renderRoot.querySelector('session-artifact-row')).to.equal(
      null
    );
    expect(element.scrollToArtifact('historical-result')).to.equal(true);
    await element.updateComplete;
    const artifact = element.renderRoot.querySelector('session-artifact-row');
    expect(artifact).not.to.equal(null);
    expect(element.shadowRoot!.activeElement).to.equal(artifact);
    expect(ids(element)).to.include('artifact-historical-result');
    expect(rows(element).length).to.be.at.most(100);
  });
  it('keeps keyboard focus when cost sorting inserts a row inside the window', async () => {
    const element = await mount();
    (element as any).chatSort = 'costliest';
    element.events = element.events.map((event, index) => ({
      ...event,
      payload: { ...event.payload, estimated_cost: 1000 - index },
    }));
    await element.updateComplete;
    const focused = rows(element)[99].querySelector<HTMLElement>('.chat-turn')!;
    focused.focus();
    const readingTop = focused.getBoundingClientRect().top;
    for (const index of [205, 206]) {
      const inserted = makeEvent(index);
      inserted.payload.estimated_cost = 950.5;
      element.events = [...element.events, inserted];
      await element.updateComplete;
      expect(element.shadowRoot!.activeElement === focused).to.equal(true);
      expect(ids(element)).to.include('window-99');
      expect(rows(element)).to.have.length(100);
      expect(rows(element)[0].getAttribute('aria-posinset')).to.equal(
        String(index - 203)
      );
      expect(
        Math.abs(focused.getBoundingClientRect().top - readingTop)
      ).to.be.at.most(1);
      expect(element.isUpdatePending).to.equal(false);
    }
  });
});
