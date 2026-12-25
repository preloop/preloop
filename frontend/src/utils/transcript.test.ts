import { expect } from '@open-wc/testing';
import type { FlowGatewayEvent, RuntimeSessionActivityItem } from '../types';
import {
  buildConversation,
  collectRawToolResultPrefixes,
  hasTruncationMarker,
  isModelGatewayEventType,
  matchInjectedSegment,
} from './transcript';
import { sessionTools } from './session-live';

function gatewayEvent(
  id: string,
  timestamp: string,
  messages: Array<{
    role: string;
    text: string;
    source?: string;
    redacted?: boolean;
    truncated?: boolean;
  }>,
  overrides: Record<string, unknown> = {}
): FlowGatewayEvent {
  return {
    id,
    execution_id: 'exec-1',
    timestamp,
    type: 'model_gateway_call',
    payload: {
      outcome: 'success',
      conversation_preview: {
        messages: messages.map((message) => ({
          source: message.source || 'request',
          role: message.role,
          text: message.text,
          redacted: Boolean(message.redacted),
          truncated: Boolean(message.truncated),
        })),
      },
      ...overrides,
    },
  } as FlowGatewayEvent;
}

describe('matchInjectedSegment', () => {
  it('matches known harness injection conventions', () => {
    expect(
      matchInjectedSegment('[Preloop] Question for the human operator:')?.id
    ).to.equal('preloop_notice');
    expect(
      matchInjectedSegment('before <system-reminder>x</system-reminder>')?.id
    ).to.equal('system_reminder');
    expect(
      matchInjectedSegment('Caveat: The messages below were generated')?.id
    ).to.equal('caveat');
    expect(
      matchInjectedSegment('<command-name>/clear</command-name>')?.id
    ).to.equal('local_command');
    expect(
      matchInjectedSegment(
        'This session is being continued from a previous conversation.'
      )?.id
    ).to.equal('compaction');
    expect(matchInjectedSegment('[Request interrupted by user]')?.id).to.equal(
      'interrupted'
    );
  });

  it('never matches ordinary prompts (when in doubt, keep the prompt)', () => {
    expect(matchInjectedSegment('Fix the login bug please')).to.equal(null);
    expect(matchInjectedSegment('The caveat here is we need tests')).to.equal(
      null
    );
  });
});

describe('collectRawToolResultPrefixes', () => {
  it('returns null without a captured raw body (honest degradation)', () => {
    const event = gatewayEvent('e1', '2026-08-06T10:00:00Z', [
      { role: 'user', text: 'hello' },
    ]);
    expect(collectRawToolResultPrefixes(event).prefixes).to.equal(null);
  });

  it('detects Anthropic tool_result blocks inside user messages', () => {
    const event = gatewayEvent(
      'e1',
      '2026-08-06T10:00:00Z',
      [{ role: 'user', text: 'file contents here' }],
      {
        request: {
          messages: [
            {
              role: 'user',
              content: [
                {
                  type: 'tool_result',
                  tool_use_id: 't1',
                  content: [{ type: 'text', text: 'file contents here' }],
                },
              ],
            },
          ],
        },
      }
    );
    const { prefixes } = collectRawToolResultPrefixes(event);
    expect(prefixes).to.not.equal(null);
    expect(prefixes!.has('file contents here')).to.equal(true);
  });

  it('detects OpenAI tool-role messages and Responses function_call_output', () => {
    const event = gatewayEvent('e1', '2026-08-06T10:00:00Z', [], {
      request: {
        messages: [{ role: 'tool', content: 'exit code 0' }],
        input: [{ type: 'function_call_output', output: 'ls output' }],
      },
    });
    const prefixes = collectRawToolResultPrefixes(event).prefixes!;
    expect(prefixes.has('exit code 0')).to.equal(true);
    expect(prefixes.has('ls output')).to.equal(true);
  });

  it('returns null when tool results exist but yield no matchable text', () => {
    // Unrecognized structure: exact detection would silently misclassify
    // every tool result as a prompt, so this must degrade to "no raw body".
    const event = gatewayEvent('e1', '2026-08-06T10:00:00Z', [], {
      request: {
        messages: [
          {
            role: 'user',
            content: [{ type: 'tool_result', content: [{ weird: true }] }],
          },
        ],
      },
    });
    const scan = collectRawToolResultPrefixes(event);
    expect(scan.prefixes).to.equal(null);
    expect(scan.unusableToolResults).to.equal(1);
  });

  it('returns an empty set when the raw body truly has no tool results', () => {
    const event = gatewayEvent('e1', '2026-08-06T10:00:00Z', [], {
      request: { messages: [{ role: 'user', content: 'plain prompt' }] },
    });
    const scan = collectRawToolResultPrefixes(event);
    expect(scan.prefixes).to.not.equal(null);
    expect(scan.prefixes!.size).to.equal(0);
    expect(scan.unusableToolResults).to.equal(0);
  });

  it('keeps usable prefixes and counts the unusable rest (partial)', () => {
    // One tool result yields text, a sibling does not: exact matching must
    // still work for the extractable one, while the other is disclosed.
    const event = gatewayEvent('e1', '2026-08-06T10:00:00Z', [], {
      request: {
        messages: [
          {
            role: 'user',
            content: [
              {
                type: 'tool_result',
                content: [{ type: 'text', text: 'good output' }],
              },
              { type: 'tool_result', content: [{ weird: true }] },
            ],
          },
        ],
      },
    });
    const scan = collectRawToolResultPrefixes(event);
    expect(scan.prefixes).to.not.equal(null);
    expect(scan.prefixes!.has('good output')).to.equal(true);
    expect(scan.unusableToolResults).to.equal(1);
  });
});

describe('isModelGatewayEventType', () => {
  it('prefix-matches gateway event types, not substrings', () => {
    expect(isModelGatewayEventType('model_gateway_call')).to.equal(true);
    expect(isModelGatewayEventType('model_gateway')).to.equal(true);
    expect(isModelGatewayEventType('audit_model_gateway_call')).to.equal(false);
    expect(isModelGatewayEventType('tool_call')).to.equal(false);
  });
});

describe('buildConversation', () => {
  it('expands prompts and final responses; collapses tool results exactly', () => {
    const events = [
      gatewayEvent(
        'e1',
        '2026-08-06T10:00:00Z',
        [
          { role: 'user', text: 'Fix the login bug' },
          { role: 'assistant', text: 'Reading auth.ts', source: 'response' },
        ],
        {}
      ),
      gatewayEvent(
        'e2',
        '2026-08-06T10:01:00Z',
        [
          { role: 'user', text: 'Fix the login bug' },
          { role: 'user', text: 'contents of auth.ts: export const x = 1' },
          {
            role: 'assistant',
            text: 'Fixed it in auth.ts',
            source: 'response',
          },
        ],
        {
          request: {
            messages: [
              { role: 'user', content: 'Fix the login bug' },
              {
                role: 'user',
                content: [
                  {
                    type: 'tool_result',
                    content: 'contents of auth.ts: export const x = 1',
                  },
                ],
              },
            ],
          },
        }
      ),
    ];

    const { items, stats } = buildConversation(events);
    const messages = items.filter((item) => item.type === 'message');
    expect(messages).to.have.length(2);
    expect(messages[0]).to.include({ kind: 'user_prompt' });
    expect(messages[1]).to.include({
      kind: 'agent_response',
      text: 'Fixed it in auth.ts',
    });

    // The tool result (Anthropic user-role shape) and the intermediate
    // response are collapsed steps between prompt and final response.
    const stepGroups = items.filter((item) => item.type === 'steps');
    expect(stepGroups).to.have.length(1);
    const kinds = (
      stepGroups[0] as { steps: Array<{ kind: string }> }
    ).steps.map((step) => step.kind);
    expect(kinds).to.include('tool_result');
    expect(kinds).to.include('intermediate');
    expect(stats.promptCount).to.equal(1);
    expect(stats.responseCount).to.equal(1);
    expect(stats.toolResultCount).to.equal(1);
  });

  it('deduplicates the growing prefix across requests', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'prompt one' },
        { role: 'assistant', text: 'answer one', source: 'response' },
      ]),
      gatewayEvent('e2', '2026-08-06T10:02:00Z', [
        { role: 'user', text: 'prompt one' },
        { role: 'assistant', text: 'answer one' },
        { role: 'user', text: 'prompt two' },
        { role: 'assistant', text: 'answer two', source: 'response' },
      ]),
    ];
    const { items, stats } = buildConversation(events);
    const prompts = items.filter(
      (item) => item.type === 'message' && item.kind === 'user_prompt'
    );
    expect(prompts).to.have.length(2);
    expect(stats.promptCount).to.equal(2);
    // "answer one" replayed as request history collapses to a step, and the
    // final response of each exchange stays expanded.
    const responses = items.filter(
      (item) => item.type === 'message' && item.kind === 'agent_response'
    );
    expect(responses).to.have.length(2);
  });

  it('collapses injected segments and counts them', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: '<system-reminder>plan mode</system-reminder>' },
        { role: 'user', text: 'Real prompt' },
        { role: 'user', text: '[Preloop] Question for the human operator:' },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    const { items, stats } = buildConversation(events);
    expect(stats.injectedCount).to.equal(2);
    const prompts = items.filter(
      (item) => item.type === 'message' && item.kind === 'user_prompt'
    );
    expect(prompts).to.have.length(1);
    expect((prompts[0] as { text: string }).text).to.equal('Real prompt');
  });

  it('folds a harness side request and its answer out of the conversation', () => {
    // Coding-agent harnesses send small side requests of their own (a title
    // or status summariser) through the same gateway. They are not the
    // operator's words and must never render as a "You" bubble.
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'Fix the flaky login test' },
        { role: 'assistant', text: 'On it.', source: 'response' },
      ]),
      gatewayEvent('e2', '2026-08-06T10:00:05Z', [
        {
          role: 'user',
          text: 'Describe your most recent action in 3-5 words using present tense. Good: ... Bad: ...',
        },
        { role: 'assistant', text: 'Fixing login test', source: 'response' },
      ]),
      gatewayEvent('e3', '2026-08-06T10:00:09Z', [
        {
          role: 'user',
          text: 'Please write a 5-10 word title for the following conversation:',
        },
        { role: 'assistant', text: 'Flaky login test fix', source: 'response' },
      ]),
    ];
    const { items, stats } = buildConversation(events);
    const messages = items.filter((item) => item.type === 'message') as Array<{
      kind: string;
      text: string;
    }>;
    expect(messages.map((item) => item.text)).to.deep.equal([
      'Fix the flaky login test',
      'On it.',
    ]);
    expect(stats.promptCount).to.equal(1);
    expect(stats.injectedCount).to.equal(4);
  });

  it('keeps a prompt that merely mentions describing an action', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        {
          role: 'user',
          text: 'Please describe your most recent action in detail',
        },
      ]),
    ];
    const { stats } = buildConversation(events);
    expect(stats.promptCount).to.equal(1);
  });

  it('reports missing raw bodies instead of guessing', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'could be a prompt or a tool result' },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    const { stats } = buildConversation(events);
    expect(stats.eventsWithoutRawBody).to.equal(1);
    expect(stats.totalEvents).to.equal(1);
  });

  it('counts raw bodies with unusable tool-result structure as unavailable', () => {
    // Raw body present but its tool_result blocks yield no matchable text:
    // exact detection is impossible, so the disclosure stat must include it.
    const events = [
      gatewayEvent(
        'e1',
        '2026-08-06T10:00:00Z',
        [
          { role: 'user', text: 'possibly a tool result' },
          { role: 'assistant', text: 'ok', source: 'response' },
        ],
        {
          request: {
            messages: [
              {
                role: 'user',
                content: [{ type: 'tool_result', content: [{ weird: 1 }] }],
              },
            ],
          },
        }
      ),
    ];
    const { stats } = buildConversation(events);
    expect(stats.eventsWithoutRawBody).to.equal(1);
  });

  it('discloses partial tool-result extraction separately', () => {
    // The raw body yields one usable prefix but a second tool result has no
    // extractable text: the event still gets exact matching for the usable
    // one, and the partial-coverage stat discloses the other.
    const events = [
      gatewayEvent(
        'e1',
        '2026-08-06T10:00:00Z',
        [
          { role: 'user', text: 'good output' },
          { role: 'user', text: 'mystery text' },
          { role: 'assistant', text: 'ok', source: 'response' },
        ],
        {
          request: {
            messages: [
              {
                role: 'user',
                content: [
                  {
                    type: 'tool_result',
                    content: [{ type: 'text', text: 'good output' }],
                  },
                  { type: 'tool_result', content: [{ weird: 1 }] },
                ],
              },
            ],
          },
        }
      ),
    ];
    const { stats } = buildConversation(events);
    expect(stats.eventsWithoutRawBody).to.equal(0);
    expect(stats.eventsWithPartialToolResults).to.equal(1);
    // The extractable tool result was still exactly matched.
    expect(stats.toolResultCount).to.equal(1);
  });

  it('keeps identical texts at different conversation positions distinct', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'continue' },
        { role: 'assistant', text: 'step one done', source: 'response' },
      ]),
      gatewayEvent('e2', '2026-08-06T10:01:00Z', [
        { role: 'user', text: 'continue' },
        { role: 'assistant', text: 'step one done' },
        { role: 'user', text: 'continue' },
        { role: 'assistant', text: 'step two done', source: 'response' },
      ]),
    ];
    const { stats } = buildConversation(events);
    // The user saying "continue" twice is two prompts, not one.
    expect(stats.promptCount).to.equal(2);
  });

  it('classifies system messages as collapsed steps', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'system', text: 'You are a helpful agent' },
        { role: 'user', text: 'hi' },
        { role: 'assistant', text: 'hello', source: 'response' },
      ]),
    ];
    const { items } = buildConversation(events);
    const stepGroups = items.filter((item) => item.type === 'steps');
    expect(stepGroups).to.have.length(1);
    expect(
      (stepGroups[0] as { steps: Array<{ kind: string }> }).steps[0].kind
    ).to.equal('system');
  });

  it('interleaves tool_call activity, operator messages and lifecycle dividers', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:01:00Z', [
        { role: 'user', text: 'run the tests' },
        { role: 'assistant', text: 'done', source: 'response' },
      ]),
    ];
    const activity: RuntimeSessionActivityItem[] = [
      {
        activity_type: 'session_started',
        timestamp: '2026-08-06T10:00:00Z',
        title: 'Session started',
        summary: null,
        status: null,
        api_usage_id: null,
        tool_name: null,
        server_name: null,
        auth_subject_type: null,
        api_key_id: null,
        api_key_name: null,
        estimated_cost: null,
        total_tokens: null,
      },
      {
        activity_type: 'tool_call',
        timestamp: '2026-08-06T10:01:30Z',
        title: 'Tool call',
        summary: 'pytest -q',
        status: 'completed',
        api_usage_id: null,
        tool_name: 'run_tests',
        server_name: 'ci',
        auth_subject_type: null,
        api_key_id: null,
        api_key_name: null,
        estimated_cost: null,
        total_tokens: null,
      },
      {
        activity_type: 'agent_control_message',
        timestamp: '2026-08-06T10:02:00Z',
        title: 'Operator message',
        summary: 'please also run lint',
        status: 'delivered',
        api_usage_id: null,
        tool_name: null,
        server_name: null,
        auth_subject_type: null,
        api_key_id: null,
        api_key_name: null,
        estimated_cost: null,
        total_tokens: null,
      },
    ];
    const { items, stats } = buildConversation(events, activity);
    expect(items[0]).to.include({ type: 'divider', label: 'Session started' });
    expect(stats.toolCallCount).to.equal(1);
    const operator = items.find(
      (item) => item.type === 'message' && item.kind === 'operator'
    );
    expect(operator).to.not.equal(undefined);
    expect((operator as { text: string }).text).to.equal(
      'please also run lint'
    );
  });

  it('keeps redacted messages visible with their redaction flag', () => {
    const events = [
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: '', redacted: true },
        { role: 'assistant', text: '', source: 'response', redacted: true },
      ]),
    ];
    const { items } = buildConversation(events);
    const messages = items.filter((item) => item.type === 'message');
    expect(messages.length).to.be.greaterThan(0);
    expect((messages[0] as { redacted?: boolean }).redacted).to.equal(true);
  });

  it('accepts events in newest-first order (observer storage order)', () => {
    const events = [
      gatewayEvent('e2', '2026-08-06T10:05:00Z', [
        { role: 'user', text: 'first prompt' },
        { role: 'user', text: 'second prompt' },
        { role: 'assistant', text: 'second answer', source: 'response' },
      ]),
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'first prompt' },
        { role: 'assistant', text: 'first answer', source: 'response' },
      ]),
    ];
    const { items } = buildConversation(events);
    const messageTexts = items
      .filter((item) => item.type === 'message')
      .map((item) => (item as { text: string }).text);
    expect(messageTexts).to.deep.equal([
      'first prompt',
      'first answer',
      'second prompt',
      'second answer',
    ]);
  });
});

describe('buildConversation tool rows', () => {
  const TOOL_CALL = {
    id: 'call_1',
    stable_id: true,
    direction: 'call',
    name: 'terminal',
    dialect: 'openai_chat',
    arguments: '{"command": "pytest -q"}',
    result: null,
    is_error: null,
    redacted: false,
    truncated: false,
  };

  function toolEvent(
    id: string,
    timestamp: string,
    entries: Array<Record<string, unknown>>
  ): FlowGatewayEvent {
    return {
      id,
      execution_id: 'exec-1',
      timestamp,
      type: 'model_gateway_call',
      payload: { outcome: 'success', tool_activity: { entries } },
    } as FlowGatewayEvent;
  }

  it('keeps gateway tool calls visible without opening a step group', () => {
    const { items, stats } = buildConversation([
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'run the tests' },
      ]),
      toolEvent('e2', '2026-08-06T10:00:05Z', [TOOL_CALL]),
    ]);

    const tools = items.filter((item) => item.type === 'tool');
    expect(tools).to.have.length(1);
    expect(stats.toolCallCount).to.equal(1);
    expect(
      items.filter((item) => item.type === 'steps'),
      'a tool call must not be folded into an anonymous group'
    ).to.have.length(0);
  });

  it('orders the tool row between the prompt and the answer that followed', () => {
    const { items } = buildConversation([
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'run the tests' },
      ]),
      toolEvent('e2', '2026-08-06T10:00:05Z', [
        TOOL_CALL,
        {
          ...TOOL_CALL,
          direction: 'result',
          arguments: null,
          result: '42 passed',
        },
      ]),
      gatewayEvent('e3', '2026-08-06T10:00:12Z', [
        { role: 'assistant', text: 'All green.', source: 'response' },
      ]),
    ]);

    expect(items.map((item) => item.type)).to.deep.equal([
      'message',
      'tool',
      'message',
    ]);
    const tool = items[1] as { call: { state: string; name: string } };
    expect(tool.call.state).to.equal('completed');
    expect(tool.call.name).to.equal('terminal');
  });

  it('still counts a native tool_call row as a tool', () => {
    const { items, stats } = buildConversation(
      [],
      [
        {
          activity_type: 'tool_call',
          timestamp: '2026-08-06T10:01:30Z',
          title: 'Tool call',
          summary: 'pytest -q',
          status: 'success',
          api_usage_id: null,
          tool_name: 'run_tests',
          server_name: 'ci',
          auth_subject_type: null,
          api_key_id: null,
          api_key_name: null,
          estimated_cost: null,
          total_tokens: null,
        } as RuntimeSessionActivityItem,
      ]
    );

    expect(stats.toolCallCount).to.equal(1);
    const tools = items.filter((item) => item.type === 'tool');
    expect(tools).to.have.length(1);
    expect((tools[0] as { call: { name: string } }).call.name).to.equal(
      'run_tests'
    );
  });

  it('leaves a legacy gateway-only record readable instead of inventing tools', () => {
    const { items } = buildConversation([
      gatewayEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'run the tests' },
        { role: 'assistant', text: 'All green.', source: 'response' },
      ]),
    ]);

    expect(items.filter((item) => item.type === 'tool')).to.have.length(0);
    expect(items.filter((item) => item.type === 'message')).to.have.length(2);
  });

  it('records a tool_activity collection that was truncated', () => {
    const { stats } = buildConversation([
      toolEvent('e1', '2026-10-02T10:00:05Z', [TOOL_CALL]),
    ]);
    expect(stats.toolActivityTruncated).to.equal(false);

    const truncated = buildConversation([
      {
        id: 'e2',
        execution_id: 'exec-1',
        timestamp: '2026-10-02T10:00:06Z',
        type: 'model_gateway_call',
        payload: {
          outcome: 'success',
          tool_activity: { entries: [TOOL_CALL], truncated: true },
        },
      } as FlowGatewayEvent,
    ]);
    expect(truncated.stats.toolActivityTruncated).to.equal(true);
  });
});

describe('buildConversation browser steps', () => {
  function browserStepActivity(
    timestamp: string,
    metadata: Record<string, unknown>
  ): RuntimeSessionActivityItem {
    return {
      activity_type: 'browser_step',
      timestamp,
      title: 'navigate',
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
      metadata,
    };
  }

  it('keeps a browser_step as its own row and counts it', () => {
    const metadata = {
      source: 'playwright_mcp',
      source_step_id: 'call-1',
      step_index: 1,
      action: 'click',
      url: 'https://claims.example.test/form',
      target: 'button "Submit claim"',
      reasoning: 'The form is complete, so submit it.',
      screenshot: {
        artifact_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
        availability: 'available',
        content_type: 'image/png',
      },
    };
    const { items, stats } = buildConversation(
      [],
      [browserStepActivity('2026-10-02T10:00:01Z', metadata)]
    );

    expect(stats.browserStepCount).to.equal(1);
    // No model/tool turns: only the browser step atom is left.
    const row = items.find((item) => item.type === 'browser_step');
    expect(row).to.not.equal(undefined);
    const activityItem = (row as { activity: RuntimeSessionActivityItem })
      .activity;
    expect(activityItem.activity_type).to.equal('browser_step');
    expect(activityItem.metadata).to.include({
      action: 'click',
      url: 'https://claims.example.test/form',
      target: 'button "Submit claim"',
    });
  });

  it('does not count other activity rows as browser steps', () => {
    const { stats } = buildConversation(
      [],
      [
        {
          activity_type: 'session_started',
          timestamp: '2026-10-02T10:00:00Z',
          title: 'Session started',
          summary: null,
          status: null,
          api_usage_id: null,
          tool_name: null,
          server_name: null,
          auth_subject_type: null,
          api_key_id: null,
          api_key_name: null,
          estimated_cost: null,
          total_tokens: null,
        },
      ]
    );
    expect(stats.browserStepCount).to.equal(0);
  });
});

describe('transient live coverage', () => {
  it('does not count request-start signals as missing conversation capture', () => {
    const started: FlowGatewayEvent = {
      id: 'start-example',
      execution_id: 'exec-example',
      timestamp: '2026-10-02T10:00:00Z',
      type: 'model_gateway_request_started',
      payload: { request_id: 'request-example' },
    };
    expect(
      buildConversation([started], []).stats.eventsWithoutRawBody
    ).to.equal(0);
  });
});

describe('buildConversation with a history=delta page (#1586)', () => {
  // Three calls; each request replays the whole conversation so far.
  const prompt = { role: 'user', text: 'Fix the test' };
  const full = [
    gatewayEvent('e1', '2026-10-13T10:00:00Z', [
      prompt,
      { role: 'assistant', source: 'response', text: 'Looking' },
    ]),
    gatewayEvent('e2', '2026-10-13T10:01:00Z', [
      prompt,
      { role: 'assistant', text: 'Looking' },
      { role: 'user', text: 'continue' },
      { role: 'assistant', source: 'response', text: 'Done' },
    ]),
    gatewayEvent('e3', '2026-10-13T10:02:00Z', [
      prompt,
      { role: 'assistant', text: 'Looking' },
      { role: 'user', text: 'continue' },
      { role: 'assistant', text: 'Done' },
      { role: 'user', text: 'continue' },
      { role: 'assistant', source: 'response', text: 'Really done' },
    ]),
  ];
  // What the server returns for the same page with history=delta: replayed
  // messages left out, kept ones carrying their original position, and the
  // last user message of each event kept.
  const keep = (event: FlowGatewayEvent, positions: number[]) => {
    const messages = event.payload!.conversation_preview!.messages!;
    return {
      ...event,
      payload: {
        ...event.payload,
        conversation_preview: {
          messages: positions.map((position) => ({
            ...messages[position],
            position,
          })),
        },
      },
    } as FlowGatewayEvent;
  };
  const delta = [
    keep(full[0], [0, 1]),
    keep(full[1], [2, 3]),
    keep(full[2], [4, 5]),
  ];
  // Items and stats: the parity claim covers both.
  const texts = (events: FlowGatewayEvent[]) => {
    const result = buildConversation(events);
    return JSON.stringify(
      { items: result.items, stats: result.stats },
      (key, value) => (key === 'event' || key === 'key' ? undefined : value)
    );
  };

  it('renders the same transcript as the full page', () => {
    expect(texts(delta)).to.equal(texts(full));
  });

  it('derives the same tools when accumulated tools are left out', () => {
    // The gateway stores the tools accumulated so far on every call; the
    // delta page keeps only the ones an older event did not carry.
    const call = (id: string) => ({
      kind: 'call',
      call_id: id,
      name: 'run_tests',
      text: `{"n":"${id}"}`,
    });
    const result = (id: string) => ({
      kind: 'result',
      call_id: id,
      text: `ok ${id}`,
    });
    const withTools = (events: FlowGatewayEvent[], tools: unknown[][]) =>
      events.map(
        (event, index) =>
          ({
            ...event,
            payload: { ...event.payload, tools: tools[index] },
          }) as FlowGatewayEvent
      );
    const fullTools = withTools(full, [
      [call('c1')],
      [call('c1'), result('c1'), call('c2')],
      [call('c1'), result('c1'), call('c2'), result('c2')],
    ]);
    const deltaTools = withTools(delta, [
      [call('c1')],
      [result('c1'), call('c2')],
      [result('c2')],
    ]);
    const strip = (events: FlowGatewayEvent[]) =>
      JSON.stringify(sessionTools(events));
    const fromFull = sessionTools(fullTools);
    expect(fromFull).to.have.length(2);
    expect(strip(deltaTools)).to.equal(strip(fullTools));
  });

  it('still keeps "continue" said twice at two positions', () => {
    const rendered = texts(delta);
    expect(rendered.split('"continue"').length - 1).to.equal(2);
  });
});

describe('hasTruncationMarker', () => {
  it('detects the middle cut and the older tail cut', () => {
    expect(
      hasTruncationMarker('head\n[... truncated 4096 chars ...]\ntail')
    ).to.equal(true);
    expect(hasTruncationMarker('head... [truncated 120 bytes]')).to.equal(true);
    expect(hasTruncationMarker('an ordinary [...] ellipsis')).to.equal(false);
    expect(hasTruncationMarker(undefined)).to.equal(false);
  });

  it('marks a stored message cut in the middle as truncated', () => {
    const cut = 'Here is the plan\n[... truncated 9000 chars ...]\nDone.';
    const { items } = buildConversation([
      gatewayEvent(
        'e1',
        '2026-10-29T10:00:00Z',
        [
          { role: 'user', text: 'Plan the refactor' },
          { role: 'assistant', text: cut, source: 'response' },
        ],
        {}
      ),
    ]);
    const response = items.find(
      (item) => item.type === 'message' && item.kind === 'agent_response'
    );
    expect(response).to.include({ text: cut, truncated: true });
  });
});

describe('remote-control rows render by role', () => {
  const row = (
    minute: number,
    summary: string,
    metadata: Record<string, unknown>,
    status = 'completed'
  ): RuntimeSessionActivityItem =>
    ({
      activity_type: 'agent_control_message',
      timestamp: `2026-12-06T10:0${minute}:00Z`,
      title: 'Operator message',
      summary,
      status,
      metadata,
    }) as unknown as RuntimeSessionActivityItem;

  it('shows a reply once, on the agent side, without the summary line', () => {
    const { items } = buildConversation(
      [],
      [
        row(0, 'Say hi', { command_id: 'c1', kind: 'operator_command' }),
        row(1, 'Hi there.', {
          command_id: 'c1',
          role: 'assistant',
          source: 'agent_control_progress',
        }),
        row(2, 'Turn completed in 5515ms; tokens: 15', {
          command_id: 'c1',
          role: 'assistant',
          source: 'agent_control_progress',
        }),
        row(3, 'Hi there.', {
          command_id: 'c1',
          role: 'assistant',
          source: 'agent_control_result',
        }),
      ]
    );
    const messages = items.filter((item) => item.type === 'message') as {
      kind: string;
      text: string;
    }[];
    expect(messages.map((m) => [m.kind, m.text])).to.deep.equal([
      ['operator', 'Say hi'],
      ['agent_response', 'Hi there.'],
    ]);
  });

  it('renders an interrupt as one divider, not two bubbles', () => {
    const { items } = buildConversation(
      [],
      [
        row(0, 'interrupt', { command_id: 'c2', kind: 'interrupt' }),
        row(1, 'interrupted', {
          command_id: 'c2',
          role: 'assistant',
          source: 'agent_control_result',
        }),
      ]
    );
    expect(items.filter((item) => item.type === 'message')).to.have.length(0);
    expect(
      items.filter(
        (item) =>
          item.type === 'divider' &&
          (item as { label: string }).label === 'Interrupted'
      )
    ).to.have.length(1);
  });

  it('exposes the command id and image attachments of a prompt', () => {
    const { items } = buildConversation(
      [],
      [
        row(
          0,
          'What is in this picture?',
          {
            command_id: 'c3',
            prompt_delivery: 'queued',
            attachments: [
              {
                filename: 'shot.png',
                content_type: 'image/png',
                preview_url: '/api/v1/agents/a/control/attachments/x/preview',
              },
            ],
          },
          'queued'
        ),
      ]
    );
    const prompt = items.find((item) => item.type === 'message') as {
      commandId: string;
      attachments: { filename: string }[];
      promptDelivery: string;
    };
    expect(prompt.commandId).to.equal('c3');
    expect(prompt.promptDelivery).to.equal('queued');
    expect(prompt.attachments[0].filename).to.equal('shot.png');
  });
});

describe('buildConversation with shortened list texts', () => {
  const cut = (text: string, keep: number) =>
    `${text.slice(0, keep)}\n[... truncated ${text.length - 2 * keep} chars ...]\n${text.slice(-keep)}`;
  const long = `Start ${'a sentence of the report. '.repeat(200)}End`;
  const texts = (events: FlowGatewayEvent[]) =>
    buildConversation(events).items.flatMap((item) =>
      item.type === 'message' ? [item.text] : []
    );

  it('shows a message once when only one call has it whole', () => {
    const whole = gatewayEvent('e1', '2026-01-01T10:00:00Z', [
      { role: 'user', text: long },
    ]);
    const short = gatewayEvent('e2', '2026-01-01T10:01:00Z', [
      { role: 'user', text: cut(long, 900), truncated: true },
      { role: 'assistant', text: 'Done', source: 'response' },
    ]);
    expect(texts([whole, short])).to.deep.equal([long, 'Done']);

    const early = { ...short, timestamp: '2026-01-01T09:00:00Z' };
    const { items } = buildConversation([early, whole]);
    const prompts = items.filter(
      (item) => item.type === 'message' && item.kind === 'user_prompt'
    );
    expect(prompts).to.have.length(1);
    expect(prompts[0]).to.include({ text: long, truncated: false });
  });

  it('joins two different cuts of one message', () => {
    const events = [900, 400].map((keep, index) =>
      gatewayEvent(`e${index}`, `2026-01-01T10:0${index}:00Z`, [
        { role: 'user', text: cut(long, keep), truncated: true },
      ])
    );
    expect(texts(events)).to.deep.equal([cut(long, 900)]);
  });

  it('keeps two messages that only start and end alike', () => {
    const other = long.replace('report. ', `report. ${'More. '.repeat(20)}`);
    const events = [
      gatewayEvent('e1', '2026-01-01T10:00:00Z', [
        { role: 'user', text: long },
      ]),
      gatewayEvent('e2', '2026-01-01T10:01:00Z', [
        { role: 'user', text: cut(other, 10), truncated: true },
      ]),
    ];
    expect(texts(events)).to.have.length(2);
  });

  it('still folds a reminder whose tag the cut removed', () => {
    const event = gatewayEvent('e1', '2026-01-01T10:00:00Z', [
      { role: 'user', text: cut(long, 900), truncated: true },
    ]);
    event.payload.conversation_preview!.messages![0].typed_text = 'Fix it';
    expect(texts([event])).to.deep.equal([]);
    expect(buildConversation([event]).stats.injectedCount).to.equal(1);
  });
});
