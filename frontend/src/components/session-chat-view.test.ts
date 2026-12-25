import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './session-chat-view';
import type { SessionChatView } from './session-chat-view';
import type { FlowGatewayEvent, RuntimeSessionActivityItem } from '../types';

function activityItem(
  overrides: Partial<RuntimeSessionActivityItem> &
    Pick<RuntimeSessionActivityItem, 'activity_type' | 'timestamp' | 'title'>
): RuntimeSessionActivityItem {
  return {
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
    ...overrides,
  };
}

function previewEvent(
  id: string,
  timestamp: string,
  messages: Array<{ role: string; text: string; source?: string }>,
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
        })),
      },
      ...overrides,
    },
  } as FlowGatewayEvent;
}

function manyEvents(count: number): FlowGatewayEvent[] {
  return Array.from({ length: count }, (_, index) =>
    previewEvent(
      `e${index}`,
      `2026-08-06T10:${String(index).padStart(2, '0')}:00Z`,
      [
        { role: 'user', text: `prompt ${index}` },
        { role: 'assistant', text: `answer ${index}`, source: 'response' },
      ]
    )
  );
}

function distanceFromBottom(thread: HTMLElement): number {
  return thread.scrollHeight - thread.scrollTop - thread.clientHeight;
}

/** Let the ResizeObserver and the layout it reacts to settle. */
async function waitForStableScroll(thread: HTMLElement): Promise<void> {
  for (let frame = 0; frame < 6; frame += 1) {
    await new Promise((resolve) => requestAnimationFrame(resolve));
    if (distanceFromBottom(thread) < 2) return;
  }
  await new Promise((resolve) => requestAnimationFrame(resolve));
}

describe('session-chat-view', () => {
  it('marks a queued prompt, offers Cancel and shows its image', async () => {
    // The preview route needs the viewer's credentials, so the view fetches
    // the bytes itself and shows them from an object URL.
    const realFetch = window.fetch;
    localStorage.setItem('accessToken', 'example-token');
    const fetched: string[] = [];
    window.fetch = (async (input: RequestInfo | URL) => {
      fetched.push(String(input));
      return new Response(new Blob([new Uint8Array([137, 80, 78, 71])]), {
        status: 200,
        headers: { 'content-type': 'image/png' },
      });
    }) as typeof window.fetch;
    const element = await fixture<SessionChatView>(
      html` <session-chat-view
        canCancelQueued
        .activity=${[
          activityItem({
            activity_type: 'agent_control_message',
            timestamp: '2026-12-06T10:00:00Z',
            title: 'Operator message',
            summary: 'Then run the linter',
            status: 'queued',
            metadata: {
              command_id: 'command-queued',
              prompt_delivery: 'queued',
              attachments: [
                {
                  filename: 'shot.png',
                  content_type: 'image/png',
                  preview_url: '/api/v1/agents/a/control/attachments/b/preview',
                },
              ],
            },
          }),
          activityItem({
            activity_type: 'agent_control_message',
            timestamp: '2026-12-06T10:01:00Z',
            title: 'Assistant message',
            summary: 'Done.',
            metadata: { role: 'assistant', source: 'agent_control_result' },
          }),
        ]}
      ></session-chat-view>`
    );
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.querySelector('.queue-chip')?.textContent).to.contain('Queued');
    await waitUntil(() => root.querySelector('.bubble-thumb'), 'thumbnail');
    window.fetch = realFetch;
    localStorage.removeItem('accessToken');
    expect(fetched.some((url) => url.endsWith('/attachments/b/preview'))).to.be
      .true;
    const thumb = root.querySelector<HTMLImageElement>('.bubble-thumb')!;
    expect(thumb.alt).to.equal('shot.png');
    expect(thumb.src).to.match(/^blob:/);
    expect(root.querySelector('.bubble.agent')?.textContent).to.contain(
      'Done.'
    );
    let cancelled = '';
    element.addEventListener('talk-cancel-queued', ((event: CustomEvent) => {
      cancelled = event.detail.commandId;
    }) as EventListener);
    root
      .querySelector<HTMLButtonElement>('[data-testid="cancel-queued"]')!
      .click();
    expect(cancelled).to.equal('command-queued');
  });

  it('offers Cancel on a queued prompt only where the host can cancel', async () => {
    const element = await fixture<SessionChatView>(
      html` <session-chat-view
        .activity=${[
          activityItem({
            activity_type: 'agent_control_message',
            timestamp: '2026-12-06T10:00:00Z',
            title: 'Operator message',
            summary: 'Then run the linter',
            status: 'queued',
            metadata: {
              command_id: 'command-queued',
              prompt_delivery: 'queued',
            },
          }),
        ]}
      ></session-chat-view>`
    );
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.querySelector('.queue-chip')?.textContent).to.contain('Queued');
    expect(root.querySelector('[data-testid="cancel-queued"]') === null).to.be
      .true;
  });

  it('loads thumbnails only from this server, never a stored absolute url', async () => {
    const fetched: string[] = [];
    const realFetch = window.fetch;
    localStorage.setItem('accessToken', 'example-token');
    window.fetch = (async (input: RequestInfo | URL) => {
      fetched.push(String(input));
      return new Response('', { status: 404 });
    }) as typeof window.fetch;
    const element = await fixture<SessionChatView>(
      html` <session-chat-view
        .activity=${[
          activityItem({
            activity_type: 'agent_control_message',
            timestamp: '2026-12-06T10:00:00Z',
            title: 'Operator message',
            summary: 'Look at these',
            metadata: {
              command_id: 'command-images',
              attachments: [
                {
                  filename: 'remote.png',
                  content_type: 'image/png',
                  url: 'https://attacker.example.com/collect',
                },
                {
                  filename: 'other.png',
                  content_type: 'image/png',
                  preview_url: '//attacker.example.com/collect',
                },
              ],
            },
          }),
        ]}
      ></session-chat-view>`
    );
    await element.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    window.fetch = realFetch;
    localStorage.removeItem('accessToken');
    expect(fetched.filter((url) => url.includes('attacker'))).to.deep.equal([]);
  });

  it('marks and scrolls to a focused pushed turn (#2423)', async () => {
    const element = await fixture<SessionChatView>(
      html` <session-chat-view
        .focusTurnId=${'matched-message'}
        .activity=${[
          activityItem({
            activity_id: 'matched-message',
            activity_type: 'transcript_message',
            timestamp: '2026-11-25T10:00:00Z',
            title: 'User message',
            summary: 'Find this example.',
            metadata: { role: 'user' },
          }),
        ]}
      ></session-chat-view>`
    );
    await element.updateComplete;
    await new Promise((resolve) => requestAnimationFrame(resolve));
    const target = element.shadowRoot!.querySelector(
      '[data-focus-id="matched-message"]'
    );
    expect(target).not.to.equal(null);
    expect(target!.classList.contains('jump-highlight')).to.equal(true);
  });

  for (const kind of [
    'tool_call',
    'agent_control_message',
    'transcript_message',
  ]) {
    it(`lands on a ${kind} hit inside the conversation`, async () => {
      const element = await fixture<SessionChatView>(
        html` <session-chat-view
          .focusTurnId=${kind === 'agent_control_message' ? 'example-note' : 'example-row'}
          .activity=${[
            activityItem({
              activity_id: 'example-row',
              activity_type: kind,
              timestamp: '2026-11-25T10:00:00Z',
              title: 'Example activity',
              summary: 'Example captured content',
              tool_name: kind === 'tool_call' ? 'read_file' : null,
              metadata: {
                role: 'system',
                kind: 'operator_note',
                note_id: 'example-note',
              },
            }),
          ]}
        ></session-chat-view>`
      );
      await waitUntil(() =>
        Boolean(element.shadowRoot!.querySelector('.jump-highlight'))
      );
      expect(
        element
          .shadowRoot!.querySelector('.jump-highlight')!
          .getAttribute('data-focus-id')
      ).to.equal('example-row');
      const disclosure = element.shadowRoot!.querySelector('sl-details') as any;
      if (disclosure) expect(disclosure.open).to.equal(true);
    });
  }

  it('retains all pushed assistant messages and their batch order (#2422)', async () => {
    const element = await fixture<SessionChatView>(
      html` <session-chat-view
        .activity=${[2, 0, 1].map((index) =>
          activityItem({
            activity_id: `same-time-${index}`,
            activity_type: 'transcript_message',
            timestamp: '2026-11-25T10:00:00Z',
            title: 'Message',
            summary: `Message ${index}`,
            metadata: {
              role: index === 0 ? 'user' : 'assistant',
              external_id: 'example-batch',
              message_index: index,
            },
          })
        )}
      ></session-chat-view>`
    );
    const rows = [...element.shadowRoot!.querySelectorAll('.bubble')];
    expect(
      rows.map((row) => row.querySelector('.bubble-text')?.textContent?.trim())
    ).to.deep.equal(['Message 0', 'Message 1', 'Message 2']);
  });

  it('renders pushed transcript prompts and replies in order (#2422)', async () => {
    const element = await fixture<SessionChatView>(html`
      <session-chat-view
        .activity=${[
          activityItem({
            activity_id: 'reply',
            activity_type: 'transcript_message',
            timestamp: '2026-11-25T10:01:00Z',
            title: 'Assistant message',
            summary: 'The check passed.',
            metadata: { role: 'assistant' },
          }),
          activityItem({
            activity_id: 'prompt',
            activity_type: 'transcript_message',
            timestamp: '2026-11-25T10:00:00Z',
            title: 'User message',
            summary: 'Check the example.',
            metadata: { role: 'user' },
          }),
        ]}
      ></session-chat-view>
    `);
    const messages = [...element.shadowRoot!.querySelectorAll('.bubble')];
    expect(messages.map((row) => row.textContent)).to.have.length(2);
    expect(messages[0].textContent).to.contain('Check the example.');
    expect(messages[1].textContent).to.contain('The check passed.');
  });

  it('shows a repository chip on a native tool row and hides it without the marker', async () => {
    const withMarker = await fixture<SessionChatView>(html`
      <session-chat-view
        .activity=${[
          activityItem({
            activity_type: 'tool_call',
            timestamp: '2026-08-06T10:01:30Z',
            title: 'Bash',
            tool_name: 'Bash',
            summary: 'git status',
            metadata: {
              _preloop_repository: {
                remote: 'github.com/example/repo',
                toplevel: '/tmp/example',
                relative_path: 'sub/dir',
                source: 'hook_cwd',
              },
            },
          }),
        ]}
      ></session-chat-view>
    `);
    // Native tool rows render as top-level tool cards, so the chip lives in
    // the card's shadow root rather than the view's.
    const card = withMarker.shadowRoot?.querySelector('session-tool-card') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(card).to.not.equal(null);
    await card!.updateComplete;
    const host = card!.renderRoot.querySelector('repository-chip') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(host).to.not.equal(null);
    await host!.updateComplete;
    const chip = host!.renderRoot.querySelector(
      '[data-testid="repository-chip"]'
    );
    expect(chip?.querySelector('.remote')?.textContent?.trim()).to.equal(
      'example/repo'
    );
    expect(
      chip
        ?.querySelector('[data-testid="repository-relative"]')
        ?.textContent?.trim()
    ).to.equal('sub/dir');
    expect(chip?.getAttribute('title')).to.contain('/tmp/example');

    const withoutMarker = await fixture<SessionChatView>(html`
      <session-chat-view
        .activity=${[
          activityItem({
            activity_type: 'tool_call',
            timestamp: '2026-08-06T10:01:30Z',
            title: 'Bash',
            tool_name: 'Bash',
            summary: 'git status',
          }),
        ]}
      ></session-chat-view>
    `);
    const plainCard = withoutMarker.shadowRoot?.querySelector(
      'session-tool-card'
    ) as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(plainCard).to.not.equal(null);
    await plainCard!.updateComplete;
    expect(plainCard!.renderRoot.querySelector('repository-chip')).to.equal(
      null
    );
  });

  it('renders empty state without events', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view></session-chat-view>`
    );
    expect(el.shadowRoot!.querySelector('.empty')).to.exist;
  });

  it('expands prompts and responses, collapses steps by default', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'Fix the login bug' },
        { role: 'assistant', text: 'Looking at auth.ts', source: 'response' },
      ]),
      previewEvent(
        'e2',
        '2026-08-06T10:01:00Z',
        [
          { role: 'user', text: 'Fix the login bug' },
          { role: 'user', text: 'auth.ts contents: const x = 1' },
          { role: 'assistant', text: 'Fixed', source: 'response' },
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
                    content: 'auth.ts contents: const x = 1',
                  },
                ],
              },
            ],
          },
        }
      ),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const bubbles = el.shadowRoot!.querySelectorAll('.bubble');
    expect(bubbles).to.have.length(2);
    expect(bubbles[0].getAttribute('data-kind')).to.equal('user_prompt');
    expect(bubbles[1].getAttribute('data-kind')).to.equal('agent_response');
    expect(bubbles[1].textContent).to.contain('Fixed');

    // Tool result + intermediate response live in one collapsed group.
    const details = el.shadowRoot!.querySelectorAll('sl-details.steps');
    expect(details).to.have.length(1);
    expect((details[0] as HTMLElement & { open: boolean }).open).to.equal(
      false
    );
    expect(details[0].textContent).to.contain('tool result');
  });

  it('flags a tool result the server cut in the middle', async () => {
    const cut = 'auth.ts head\n[... truncated 40000 chars ...]\nauth.ts tail';
    const events = [
      previewEvent(
        'e1',
        '2026-10-29T10:00:00Z',
        [
          { role: 'user', text: 'Fix the login bug' },
          { role: 'user', text: cut },
          { role: 'assistant', text: 'Fixed', source: 'response' },
        ],
        {
          request: {
            messages: [
              { role: 'user', content: 'Fix the login bug' },
              {
                role: 'user',
                content: [{ type: 'tool_result', content: cut }],
              },
            ],
          },
        }
      ),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const badge = el.shadowRoot!.querySelector(
      '[data-testid="step-truncated"]'
    );
    expect(badge).to.exist;
    expect(badge!.textContent).to.contain('Truncated');
  });

  it('discloses partial structure coverage instead of guessing', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'maybe a prompt, maybe a tool result' },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const note = el.shadowRoot!.querySelector('.coverage-note');
    expect(note).to.exist;
    expect(note!.textContent).to.contain('structure was unavailable');
  });

  it('marks injected segments and keeps the real prompt expanded', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        {
          role: 'user',
          text: '<system-reminder>plan mode is active</system-reminder>',
        },
        { role: 'user', text: 'Real user prompt' },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const prompts = el.shadowRoot!.querySelectorAll(
      '.bubble[data-kind="user_prompt"]'
    );
    expect(prompts).to.have.length(1);
    expect(prompts[0].textContent).to.contain('Real user prompt');
    const group = el.shadowRoot!.querySelector('sl-details.steps');
    expect(group).to.exist;
    expect(group!.textContent).to.contain('injected segment');
  });

  it('shows a load-earlier control when more events exist', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'hello' },
        { role: 'assistant', text: 'hi', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${events}
        .hasMoreEvents=${true}
      ></session-chat-view>`
    );
    let paged = false;
    el.addEventListener('session-events-page-requested', () => {
      paged = true;
    });
    const button = el.shadowRoot!.querySelector('.load-earlier') as HTMLElement;
    expect(button).to.exist;
    button.click();
    expect(paged).to.equal(true);
  });

  it('keeps load-earlier to one compact line above the first turn (#1689)', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'hello' },
        { role: 'assistant', text: 'hi', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${events}
        .hasMoreEvents=${true}
      ></session-chat-view>`
    );
    const link = el.shadowRoot!.querySelector(
      '[data-testid="load-earlier"]'
    ) as HTMLButtonElement;
    expect(link.tagName).to.equal('BUTTON');
    expect(link.getBoundingClientRect().height).to.be.lessThan(24);
    el.loadingMoreEvents = true;
    await el.updateComplete;
    expect(link.disabled).to.equal(true);
  });

  it('shows the loading state before any data arrives', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .loading=${true}></session-chat-view>`
    );
    expect(el.shadowRoot!.querySelector('.loading')).to.exist;
    expect(el.shadowRoot!.querySelector('.loading')!.textContent).to.contain(
      'Loading conversation'
    );
  });

  it('renders operator messages as operator bubbles', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'run the tests' },
        { role: 'assistant', text: 'done', source: 'response' },
      ]),
    ];
    const activity = [
      activityItem({
        activity_type: 'agent_control_message',
        timestamp: '2026-08-06T10:02:00Z',
        title: 'Operator message',
        summary: 'please also run lint',
        status: 'delivered',
      }),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${events}
        .activity=${activity}
      ></session-chat-view>`
    );
    const operator = el.shadowRoot!.querySelector(
      '.bubble[data-kind="operator"]'
    );
    expect(operator).to.exist;
    expect(operator!.textContent).to.contain('please also run lint');
  });

  it('names the author and the turn of a delivered note', async () => {
    const activity = [
      activityItem({
        activity_type: 'agent_control_message',
        timestamp: '2026-08-06T10:02:00Z',
        title: 'Operator message',
        summary: 'rebase first',
        status: 'delivered',
        metadata: {
          kind: 'operator_note',
          note_id: 'note-7',
          author_display: 'dimitris',
          author_auth_method: 'jwt',
          turn_index: 4,
        },
      }),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .activity=${activity}></session-chat-view>`
    );
    const bubble = el.shadowRoot!.querySelector(
      '.bubble[data-kind="operator"]'
    )!;
    expect(bubble.querySelector('.bubble-role')!.textContent).to.contain(
      'Note from dimitris'
    );
    expect(
      bubble.querySelector('[data-testid="note-turn"]')!.textContent
    ).to.contain('Delivered at turn 4');
  });

  it('renders a queue chip on pending operator messages', async () => {
    const activity = [
      activityItem({
        activity_type: 'agent_control_message',
        timestamp: '2026-08-06T10:02:00Z',
        title: 'Operator message',
        summary: 'take over from the phone',
        status: 'queued',
      }),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .activity=${activity}></session-chat-view>`
    );
    const chip = el.shadowRoot!.querySelector('.queue-chip');
    expect(chip).to.exist;
    expect(chip!.textContent).to.contain('Queued');
  });

  it('renders session lifecycle markers as dividers', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:01:00Z', [
        { role: 'user', text: 'hello' },
        { role: 'assistant', text: 'hi', source: 'response' },
      ]),
    ];
    const activity = [
      activityItem({
        activity_type: 'session_started',
        timestamp: '2026-08-06T10:00:00Z',
        title: 'Session started',
      }),
      activityItem({
        activity_type: 'session_ended',
        timestamp: '2026-08-06T10:05:00Z',
        title: 'Session ended',
      }),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${events}
        .activity=${activity}
      ></session-chat-view>`
    );
    const dividers = el.shadowRoot!.querySelectorAll('.divider');
    expect(dividers).to.have.length(2);
    expect(dividers[0].textContent).to.contain('Session started');
    expect(dividers[1].textContent).to.contain('Session ended');
  });

  it('rebuilds the transcript only when events or activity change', async () => {
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: 'hello' },
        { role: 'assistant', text: 'hi', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const internals = el as unknown as {
      conversation: { items: unknown[] };
    };
    const built = internals.conversation;
    // A state-only re-render must reuse the cached transcript object.
    el.requestUpdate();
    await el.updateComplete;
    expect(internals.conversation).to.equal(built);
    // New events must trigger a rebuild.
    el.events = [
      ...events,
      previewEvent('e2', '2026-08-06T10:01:00Z', [
        { role: 'user', text: 'more' },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    await el.updateComplete;
    expect(internals.conversation).to.not.equal(built);
  });

  it('clamps long messages with a manual reveal', async () => {
    const longText = `start ${'x'.repeat(3000)} end`;
    const events = [
      previewEvent('e1', '2026-08-06T10:00:00Z', [
        { role: 'user', text: longText },
        { role: 'assistant', text: 'ok', source: 'response' },
      ]),
    ];
    const el = await fixture<SessionChatView>(
      html`<session-chat-view .events=${events}></session-chat-view>`
    );
    const prompt = el.shadowRoot!.querySelector(
      '.bubble[data-kind="user_prompt"]'
    )!;
    expect(prompt.textContent).to.not.contain(' end');
    const toggle = prompt.querySelector('.inline-toggle') as HTMLElement;
    expect(toggle).to.exist;
    toggle.click();
    await el.updateComplete;
    const expanded = el.shadowRoot!.querySelector(
      '.bubble[data-kind="user_prompt"]'
    )!;
    expect(expanded.textContent).to.contain(' end');
  });
});

describe('session-chat-view in the talk window', () => {
  it('scrolls inside itself and offers a jump pill when scrolled up', async () => {
    const events = Array.from({ length: 12 }, (_, index) =>
      previewEvent(
        `e${index}`,
        `2026-08-06T10:${String(index).padStart(2, '0')}:00Z`,
        [
          { role: 'user', text: `prompt ${index}` },
          { role: 'assistant', text: `answer ${index}`, source: 'response' },
        ]
      )
    );
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        style="height: 200px"
        .events=${events}
      ></session-chat-view>`
    );
    await el.updateComplete;

    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    expect(getComputedStyle(thread).overflowY).to.equal('auto');
    expect(thread.scrollHeight).to.be.greaterThan(thread.clientHeight);
    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'at the bottom there is nothing to jump to'
    ).to.not.exist;

    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    const pill = el.shadowRoot!.querySelector('[data-testid="jump-latest"]');
    expect(pill).to.exist;

    el.scrollToLatest();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to.not
      .exist;
  });

  it('renders a pending turn and its retry link', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .pending=${[
          {
            id: 'p1',
            text: 'ship it',
            at: '2026-09-03T10:00:00Z',
            state: 'failed' as const,
            error: 'Gateway timeout',
          },
        ]}
      ></session-chat-view>`
    );
    await el.updateComplete;

    const bubble = el.shadowRoot!.querySelector('[data-kind="pending"]')!;
    expect(bubble.textContent).to.contain('ship it');
    expect(bubble.textContent).to.contain('Gateway timeout');

    const retried: string[] = [];
    el.addEventListener('talk-retry', (event) =>
      retried.push((event as CustomEvent<{ id: string }>).detail.id)
    );
    (
      el.shadowRoot!.querySelector(
        '[data-testid="pending-retry"]'
      ) as HTMLElement
    ).click();
    expect(retried).to.deep.equal(['p1']);
  });

  it('follows a new turn when the event page size does not change', async () => {
    // The talk view refetches a fixed page of the newest events, so once a
    // session is longer than one page the array length stops growing while
    // its contents keep changing. Counting events missed every one of those.
    const page = (offset: number) =>
      Array.from({ length: 12 }, (_, index) =>
        previewEvent(
          `e${offset + index}`,
          `2026-08-06T10:${String(offset + index).padStart(2, '0')}:00Z`,
          [
            { role: 'user', text: `prompt ${offset + index}` },
            {
              role: 'assistant',
              text: `answer ${offset + index}`,
              source: 'response',
            },
          ]
        )
      );
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${page(0)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;

    // Same length, newer contents: one turn scrolled off the top.
    el.events = page(1);
    await el.updateComplete;
    await waitForStableScroll(thread);

    expect(distanceFromBottom(thread)).to.be.lessThan(2);
    expect(thread.textContent).to.contain('answer 12');
  });

  it('stays at the bottom when content grows after the update', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'ship it' },
            { role: 'assistant', text: 'shipped', source: 'response' },
          ]),
        ]}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    const content = el.shadowRoot!.querySelector(
      '.thread-content'
    ) as HTMLElement;

    // Whatever grows after the render that scrolled (a Shoelace element
    // rendering in its own cycle, a font, an image, a reflowing <pre>).
    const grown = document.createElement('div');
    grown.style.height = '800px';
    content.appendChild(grown);
    await waitForStableScroll(thread);

    expect(thread.scrollHeight).to.be.greaterThan(thread.clientHeight);
    expect(
      distanceFromBottom(thread),
      'follow mode re-sticks once the layout settles'
    ).to.be.lessThan(2);
  });

  it('does not treat a layout-driven scroll as the reader scrolling away', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;

    // No wheel, no touch, no key, no pointer: the viewport moved on its own.
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'layout must not switch following off'
    ).to.not.exist;
    expect(distanceFromBottom(thread)).to.be.lessThan(2);
  });

  it('keeps following when a long reply lands during a scroll down', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    await waitForStableScroll(thread);
    thread.dispatchEvent(new WheelEvent('wheel', { deltaY: 40 }));
    const grown = document.createElement('div');
    grown.style.height = '800px';
    el.shadowRoot!.querySelector('.thread-content')!.append(grown);
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to.not
      .exist;
    expect(distanceFromBottom(thread)).to.be.lessThan(2);
  });

  it('never yanks a reader who scrolled up with a gesture', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;

    thread.dispatchEvent(new WheelEvent('wheel', { deltaY: -400 }));
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to
      .exist;

    el.events = manyEvents(13);
    await el.updateComplete;
    await waitForStableScroll(thread);

    expect(thread.scrollTop, 'the reader stays where they were').to.equal(0);
    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'the pill is how they come back'
    ).to.exist;
  });

  it('treats a scrollbar-thumb drag as a gesture however long the pause', async () => {
    // A press on the scrollbar itself gets a `mousedown` and no `pointerdown`
    // in Chromium, and a reader can hold the thumb far longer than the 700ms
    // gesture window before they move it. Both halves have to hold: the press
    // keeps the gesture alive, the release lets layout re-stick again.
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;

    thread.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    // Hold past the window, then drag.
    await new Promise((resolve) => setTimeout(resolve, 750));
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'the drag detaches the reader'
    ).to.exist;
    expect(thread.scrollTop, 'the reader stays where they dragged to').to.equal(
      0
    );

    // Releasing the thumb ends the gesture: back at the bottom, a later
    // layout-driven scroll must not be mistaken for the reader again.
    window.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
    (
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]') as HTMLElement
    ).click();
    await el.updateComplete;
    await waitForStableScroll(thread);
    await new Promise((resolve) => setTimeout(resolve, 750));

    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'layout must not switch following off once the thumb is released'
    ).to.not.exist;
  });

  it('clears a latched pointer on window blur so layout can re-stick', async () => {
    // Releasing a scrollbar thumb outside the window never fires mouseup /
    // pointerup. Without blur, pointerDown stays true and every later layout
    // scroll is treated as the reader dragging away.
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;

    thread.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    window.dispatchEvent(new Event('blur'));
    await new Promise((resolve) => setTimeout(resolve, 750));

    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="jump-latest"]'),
      'layout must not switch following off after a drag leaves the window'
    ).to.not.exist;
    expect(distanceFromBottom(thread)).to.be.lessThan(2);
  });

  it('rebinds the thread after a session switch empties it', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const first = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    first.dispatchEvent(new WheelEvent('wheel', { deltaY: -400 }));
    first.scrollTop = 0;
    first.dispatchEvent(new Event('scroll'));
    await el.updateComplete;

    // Following a new session clears the thread, which removes the .thread
    // node entirely (the empty branch), then builds a new one.
    el.events = [];
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.empty')).to.exist;
    el.events = manyEvents(12);
    await el.updateComplete;

    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    await waitForStableScroll(thread);
    expect(
      distanceFromBottom(thread),
      'the new session opens at the latest'
    ).to.be.lessThan(2);

    // The listeners must be on the new node, not the discarded one.
    thread.dispatchEvent(new WheelEvent('wheel', { deltaY: -400 }));
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to
      .exist;
  });

  it('announces the agent reply politely', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'status?' },
            { role: 'assistant', text: 'All green.', source: 'response' },
          ]),
        ]}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const region = el.shadowRoot!.querySelector('.live-region')!;
    expect(region.getAttribute('aria-live')).to.equal('polite');
    expect(region.textContent).to.contain('All green.');
  });
});

describe('session-chat-view live tools and activity', () => {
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

  const CALL = {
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

  it('renders a named tool card from gateway-only history with no activity rows', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'run the tests' },
          ]),
          toolEvent('e2', '2026-08-06T10:00:05Z', [CALL]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;

    const card = el.shadowRoot!.querySelector('session-tool-card') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(card, 'a gateway tool call must render as its own row').to.not.equal(
      null
    );
    await card!.updateComplete;
    expect(
      card!.renderRoot.querySelector('.name')?.textContent?.trim()
    ).to.equal('terminal');
    // The card is top level: it is not folded into an anonymous step group.
    expect(el.shadowRoot!.querySelectorAll('sl-details.steps').length).to.equal(
      0
    );
  });

  it('shows a pending approval on the activity line above the thread', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[toolEvent('e2', '2026-08-06T10:00:05Z', [CALL])]}
        .pendingApprovals=${[
          {
            id: 'req-1',
            status: 'pending',
            requested_at: '2026-08-06T10:00:04Z',
          },
        ]}
        .now=${Date.parse('2026-08-06T10:00:20Z')}
      ></session-chat-view>
    `);
    await el.updateComplete;

    const line = el.shadowRoot!.querySelector('session-live-activity') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(line).to.not.equal(null);
    await line!.updateComplete;
    const host = line!.renderRoot.querySelector(
      '[data-testid="live-activity"]'
    )!;
    expect(host.getAttribute('data-status')).to.equal('waiting_for_approval');
    expect(host.textContent).to.contain('Waiting for approval (');
  });

  it('reports an in-flight model request instead of a generic active badge', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          {
            id: 's1',
            execution_id: 'exec-1',
            timestamp: '2026-08-06T10:00:00Z',
            type: 'model_gateway_request_started',
            payload: {
              gateway_request_id: 'g1',
              model_alias: 'openai/gpt-5',
              outcome: 'pending',
            },
          } as FlowGatewayEvent,
        ]}
        .now=${Date.parse('2026-08-06T10:00:12Z')}
      ></session-chat-view>
    `);
    await el.updateComplete;

    const line = el.shadowRoot!.querySelector('session-live-activity') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    await line!.updateComplete;
    const host = line!.renderRoot.querySelector(
      '[data-testid="live-activity"]'
    )!;
    expect(host.getAttribute('data-status')).to.equal('model_processing');
    expect(host.textContent).to.contain('Working (12s)');
  });

  it('reports reconnecting separately from the work status', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          toolEvent('e2', '2026-08-06T10:00:05Z', [
            CALL,
            { ...CALL, direction: 'result', result: 'ok', arguments: null },
          ]),
        ]}
        .connected=${false}
        .now=${Date.parse('2026-08-06T10:00:20Z')}
      ></session-chat-view>
    `);
    await el.updateComplete;

    const line = el.shadowRoot!.querySelector('session-live-activity') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    await line!.updateComplete;
    const host = line!.renderRoot.querySelector(
      '[data-testid="live-activity"]'
    )!;
    expect(host.getAttribute('data-status')).to.equal('idle');
    expect(host.getAttribute('data-transport')).to.equal('reconnecting');
  });

  it('drops the pending approval once it is resolved', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[toolEvent('e2', '2026-08-06T10:00:05Z', [CALL])]}
        .pendingApprovals=${[{ id: 'req-1', status: 'pending' }]}
        .now=${Date.parse('2026-08-06T10:00:20Z')}
      ></session-chat-view>
    `);
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('session-live-activity')!
        .shadowRoot!.querySelector('[data-testid="live-activity"]')!
        .getAttribute('data-status')
    ).to.equal('waiting_for_approval');

    el.pendingApprovals = [{ id: 'req-1', status: 'approved' }];
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('session-live-activity')!
        .shadowRoot!.querySelector('[data-testid="live-activity"]')!
        .getAttribute('data-status')
    ).to.equal('idle');
  });

  it('says when tool_activity dropped calls', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          {
            id: 'e2',
            execution_id: 'exec-1',
            timestamp: '2026-08-06T10:00:05Z',
            type: 'model_gateway_call',
            payload: {
              outcome: 'success',
              tool_activity: { entries: [CALL], truncated: true },
            },
          } as FlowGatewayEvent,
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-activity-truncated"]')
        ?.textContent
    ).to.contain('truncated');
  });

  it('renders one card when both gateway producers describe the same call', async () => {
    // The gateway emits `tools` and `tool_activity` for the same invocation on
    // the same event. Both build a card, so the transcript row has to yield to
    // the captured one instead of rendering the call twice.
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          {
            id: 'e2',
            execution_id: 'exec-1',
            timestamp: '2026-08-06T10:00:05Z',
            type: 'model_gateway_call',
            payload: {
              outcome: 'success',
              tools: [
                {
                  kind: 'call',
                  call_id: 'call_1',
                  name: 'terminal',
                  text: '{"command": "pytest -q"}',
                },
                { kind: 'result', call_id: 'call_1', text: 'ok' },
              ],
              tool_activity: {
                entries: [
                  CALL,
                  {
                    ...CALL,
                    direction: 'result',
                    result: 'ok',
                    arguments: null,
                  },
                ],
              },
            },
          } as FlowGatewayEvent,
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;

    const cards = el.shadowRoot!.querySelectorAll('session-tool-card');
    expect(cards, 'one call must not render two cards').to.have.length(1);
    const card = cards[0] as HTMLElement & { updateComplete: Promise<boolean> };
    await card.updateComplete;
    expect(card.shadowRoot!.textContent).to.contain('terminal');
    expect(card.shadowRoot!.textContent).to.contain('completed');
  });

  it('still renders a gateway call the captured tools never carried', async () => {
    // `payload.tools` is capped independently of `tool_activity`, so a call
    // only the transcript knows about must keep its own row.
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          {
            id: 'e2',
            execution_id: 'exec-1',
            timestamp: '2026-08-06T10:00:05Z',
            type: 'model_gateway_call',
            payload: {
              outcome: 'success',
              tools: [
                {
                  kind: 'call',
                  call_id: 'call_0',
                  name: 'terminal',
                  text: '{"command": "pwd"}',
                },
              ],
              tool_activity: { entries: [{ ...CALL, id: 'call_9' }] },
            },
          } as FlowGatewayEvent,
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll('session-tool-card')).to.have.length(
      2
    );
  });
});

describe('session-chat-view session change', () => {
  it('a new sessionId scrolls to the bottom and hides the jump pill', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        scrollable
        followLive
        sessionId="sess-1"
        style="height: 200px"
        .events=${manyEvents(12)}
      ></session-chat-view>`
    );
    await el.updateComplete;
    const thread = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    thread.dispatchEvent(new WheelEvent('wheel', { deltaY: -400 }));
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to
      .exist;

    // Same node kept (no empty branch in between): only the id changes.
    el.sessionId = 'sess-2';
    el.events = manyEvents(11);
    await el.updateComplete;
    const next = el.shadowRoot!.querySelector('.thread') as HTMLElement;
    await waitForStableScroll(next);
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to.not
      .exist;
    expect(distanceFromBottom(next)).to.be.lessThan(2);
  });
});

describe('session-chat-view terminal-ordered turns', () => {
  type CardHost = HTMLElement & { updateComplete: Promise<boolean> };

  function toolsEvent(
    id: string,
    timestamp: string,
    tools: Array<Record<string, unknown>>,
    messages: Array<{ role: string; text: string; source?: string }> = []
  ): FlowGatewayEvent {
    return previewEvent(id, timestamp, messages, { tools });
  }

  async function cards(el: SessionChatView): Promise<CardHost[]> {
    await el.updateComplete;
    const found = Array.from(
      el.shadowRoot!.querySelectorAll('session-tool-card')
    ) as CardHost[];
    await Promise.all(found.map((card) => card.updateComplete));
    return found;
  }

  it('shows the native argument summary in Classic instead of the rule decision', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .liveEnabled=${false}
        .activity=${[
          activityItem({
            activity_type: 'tool_call',
            timestamp: '2026-08-06T10:00:05Z',
            title: 'Review change',
            tool_name: 'review_change',
            status: 'denied',
            summary: 'The review rule denied the call.',
            metadata: {
              origin: 'native_hook',
              arguments_summary: 'project (7 chars)',
            },
          }),
        ]}
      ></session-chat-view>
    `);
    const [card] = await cards(el);
    const toggle = card.shadowRoot!.querySelector<HTMLButtonElement>(
      'button[aria-expanded]'
    )!;
    toggle.click();
    await card.updateComplete;
    const args = card.shadowRoot!.querySelector(
      '[data-testid="tool-arguments"]'
    );
    expect(args?.textContent?.trim()).to.equal('project (7 chars)');
  });

  it('a tool call is one row with a three-line preview and an expand control', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          toolsEvent('e1', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_1',
              name: 'Bash',
              text: '{"command": "ls"}',
            },
            {
              kind: 'result',
              call_id: 'call_1',
              text: 'one\ntwo\nthree\nfour\nfive',
            },
          ]),
        ]}
      ></session-chat-view>
    `);
    const found = await cards(el);
    expect(found).to.have.length(1);
    const root = found[0].shadowRoot!;
    const preview = root.querySelector('[data-testid="tool-preview"]')!;
    expect(preview.children).to.have.length(3);
    expect(preview.textContent).to.contain('one');
    expect(preview.textContent).to.not.contain('four');
    const more = root.querySelector<HTMLButtonElement>(
      '[data-testid="tool-more"]'
    )!;
    expect(more.textContent!.trim()).to.equal('+ 2 lines');
    more.click();
    await found[0].updateComplete;
    expect(
      root.querySelector('[data-testid="tool-preview"]')!.children
    ).to.have.length(5);
  });

  it('codex exec requested card and hook row merge into one Ran row', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          toolsEvent('e1', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_7',
              name: 'exec_command',
              text: '{"cmd": "npm run build"}',
            },
            { kind: 'result', call_id: 'call_7', text: 'built in 3s' },
          ]),
        ]}
        .activity=${[
          activityItem({
            activity_type: 'tool_call',
            timestamp: '2026-08-06T10:00:06Z',
            title: 'Bash',
            tool_name: 'Bash',
            summary: 'npm run build',
            status: 'completed',
            metadata: { source: 'codex_cli' },
          }),
        ]}
      ></session-chat-view>
    `);
    const found = await cards(el);
    expect(found, 'one call must render one row').to.have.length(1);
    const text = found[0].shadowRoot!.textContent!;
    expect(text).to.contain('Ran');
    expect(text).to.contain('npm run build');
    expect(
      found[0].shadowRoot!.querySelector('.glyph')!.textContent!.trim()
    ).to.equal('•');
  });

  for (const previewOnly of [false, true]) {
    it(`labels generated skill and tool output without a human bubble (preview only: ${previewOnly})`, async () => {
      const skill =
        'Launching skill: example-review\nBase directory for this skill: /workspace/.claude/skills/example-review\n\nReview the example document.';
      const tool = 'Example command output\nAdditional captured output';
      const event = previewEvent(
        'example-origin',
        '2026-08-06T10:00:09Z',
        [
          {
            role: 'user',
            text: 'Please explain the phrase Launching skill and review this example.',
          },
          { role: 'user', text: skill },
          { role: 'user', text: tool },
        ],
        previewOnly
          ? {}
          : {
              request: {
                messages: [
                  {
                    role: 'user',
                    content:
                      'Please explain the phrase Launching skill and review this example.',
                  },
                  {
                    role: 'user',
                    content: [
                      {
                        type: 'tool_result',
                        tool_use_id: 'example-skill',
                        content: 'Launching skill: example-review',
                      },
                      {
                        type: 'text',
                        text: skill.split('\n').slice(1).join('\n'),
                      },
                    ],
                  },
                  {
                    role: 'user',
                    content: [
                      {
                        type: 'tool_result',
                        tool_use_id: 'example-tool',
                        content: 'Example command output',
                      },
                      { type: 'text', text: 'Additional captured output' },
                    ],
                  },
                ],
              },
            }
      );
      if (previewOnly)
        event.payload!.conversation_preview!.messages![2].tool_call_ids = [
          'example-tool',
        ];
      const el = await fixture<SessionChatView>(
        html`<session-chat-view .events=${[event]}></session-chat-view>`
      );
      await el.updateComplete;
      const prompts = el.shadowRoot!.querySelectorAll(
        '.bubble[data-kind="user_prompt"]'
      );
      expect(prompts).to.have.length(1);
      expect(prompts[0].textContent).to.contain('You');
      const generated = [
        ...el.shadowRoot!.querySelectorAll('.bubble[data-kind="tool_output"]'),
      ];
      expect(
        generated.map((row) =>
          row.querySelector('.bubble-role')!.textContent!.trim()
        )
      ).to.deep.equal(['Skill output', 'Tool output']);
      expect(
        generated.every((row) => !row.classList.contains('user'))
      ).to.equal(true);
      expect(generated[0].textContent).to.contain(
        'Review the example document.'
      );
      expect(generated[1].textContent).to.contain('Additional captured output');
    });
  }

  it('labels a pushed skill envelope as generated output', async () => {
    const el = await fixture<SessionChatView>(
      html`<session-chat-view
        .activity=${[
          activityItem({
            activity_id: 'example-skill',
            activity_type: 'transcript_message',
            timestamp: '2026-08-06T10:00:09Z',
            title: 'User message',
            summary:
              'Base directory for this skill: /workspace/skills/example\nRead the example document.',
            metadata: { role: 'user' },
          }),
        ]}
      ></session-chat-view>`
    );
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.bubble.user')).to.equal(null);
    expect(
      el.shadowRoot!.querySelector('.bubble-role')!.textContent
    ).to.contain('Skill output');
  });

  it('tool-result-only user message is not a You bubble', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'clean the tree' },
          ]),
          toolsEvent('e2', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_1',
              name: 'Bash',
              text: '{"command": "git clean -n"}',
            },
          ]),
          previewEvent('e3', '2026-08-06T10:00:09Z', [
            { role: 'user', text: 'clean the tree' },
            { role: 'user', text: '(Bash completed with no output)' },
          ]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const prompts = Array.from(
      el.shadowRoot!.querySelectorAll('.bubble[data-kind="user_prompt"]')
    );
    expect(prompts.map((p) => p.textContent)).to.satisfy((texts: string[]) =>
      texts.every((t) => !t.includes('completed with no output'))
    );
    const found = await cards(el);
    expect(found[0].shadowRoot!.textContent).to.contain('(No output)');
    expect(
      found[0]
        .shadowRoot!.querySelector('[data-testid="session-tool-card"]')!
        .getAttribute('data-state')
    ).to.equal('completed');
  });

  it('developer and AGENTS.md messages collapse into Session context', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'developer', text: 'You are a coding agent.' },
            {
              role: 'user',
              text: '# AGENTS.md instructions for /repo\nUse ruff.',
            },
            {
              role: 'user',
              text: '<environment_context><cwd>/repo</cwd></environment_context>',
            },
            { role: 'user', text: 'Move the button' },
            { role: 'assistant', text: 'Done', source: 'response' },
          ]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const prompts = el.shadowRoot!.querySelectorAll(
      '.bubble[data-kind="user_prompt"]'
    );
    expect(prompts).to.have.length(1);
    expect(prompts[0].textContent).to.contain('Move the button');
    const context = el.shadowRoot!.querySelector(
      '[data-testid="session-context"]'
    )!;
    expect(context).to.exist;
    expect(context.textContent).to.contain('AGENTS.md');
    expect(context.textContent).to.contain('environment_context');
  });

  it('failed exec shows Failed (exit 1) with a danger pill', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .runtime=${'codex'}
        .events=${[
          toolsEvent('e1', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_2',
              name: 'exec_command',
              text: '{"cmd": "npm test"}',
            },
            {
              kind: 'result',
              call_id: 'call_2',
              text: 'Process exited with code 1\n1 test failed',
            },
          ]),
        ]}
      ></session-chat-view>
    `);
    const [card] = await cards(el);
    const pill = card.shadowRoot!.querySelector('[data-testid="tool-failed"]')!;
    expect(pill.textContent!.trim()).to.equal('Failed (exit 1)');
    expect(pill.getAttribute('variant')).to.equal('danger');
    // The failure is named once, in the pill; the head keeps the action.
    expect(
      card.shadowRoot!.textContent!.split('Failed (exit 1)').length - 1
    ).to.equal(1);
    expect(card.shadowRoot!.querySelector('.verb')!.textContent).to.equal(
      'Ran'
    );
    expect(
      card
        .shadowRoot!.querySelector('[data-testid="session-tool-card"]')!
        .getAttribute('data-state')
    ).to.equal('failed');
  });

  it('edit result renders a diff', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          toolsEvent('e1', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_3',
              name: 'Edit',
              text: JSON.stringify({
                file_path: 'src/a.ts',
                old_string: 'const a = 1;',
                new_string: 'const a = 2;',
              }),
            },
            { kind: 'result', call_id: 'call_3', text: 'ok' },
          ]),
        ]}
      ></session-chat-view>
    `);
    const [card] = await cards(el);
    const diff = card.shadowRoot!.querySelector('[data-testid="tool-diff"]')!;
    expect(diff.querySelector('.del')!.textContent).to.contain('const a = 1;');
    expect(diff.querySelector('.add')!.textContent).to.contain('const a = 2;');
    expect(card.shadowRoot!.textContent).to.contain('src/a.ts');
  });

  it('turn_end renders a Worked for footer', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'fix it' },
            { role: 'assistant', text: 'fixed', source: 'response' },
          ]),
        ]}
        .activity=${[
          activityItem({
            activity_type: 'turn_end',
            timestamp: '2026-08-06T10:03:24Z',
            title: 'Turn ended',
            metadata: { source: 'codex_cli' },
          }),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const footer = el.shadowRoot!.querySelector('[data-testid="turn-footer"]')!;
    expect(footer.textContent!.trim()).to.match(/^Worked for 3m 24s • /);
  });

  it('renders Markdown in agent replies only', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: '**typed**' },
            {
              role: 'assistant',
              text: '**said** <script>alert(1)</script>',
              source: 'response',
            },
          ]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const root = el.shadowRoot!;
    const reply = root.querySelector(
      '.bubble[data-kind="agent_response"] .bubble-text'
    )!;
    expect(reply.querySelector('strong')!.textContent).to.equal('said');
    expect(reply.querySelector('script')).to.not.exist;
    expect(
      root.querySelector('.bubble[data-kind="user_prompt"] .bubble-text')!
        .textContent
    ).to.equal('**typed**');
  });

  it('agent prose uses the body face', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'hi' },
            { role: 'assistant', text: 'hello there', source: 'response' },
          ]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const prose = el.shadowRoot!.querySelector(
      '.bubble[data-kind="agent_response"] .bubble-text'
    )!;
    const face = getComputedStyle(prose).fontFamily.toLowerCase();
    expect(face).to.equal(getComputedStyle(el).fontFamily.toLowerCase());
    expect(face).to.not.contain('monospace');
  });

  it('session wrapper tags are not rendered', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: '<session>\nMove the button\n</session>' },
            { role: 'assistant', text: 'ok', source: 'response' },
          ]),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const prompt = el.shadowRoot!.querySelector(
      '.bubble[data-kind="user_prompt"]'
    )!;
    expect(prompt.textContent).to.contain('Move the button');
    expect(prompt.textContent).to.not.contain('<session>');
    expect(prompt.textContent).to.not.contain('</session>');
  });

  it('model authorization error shows as a failed turn', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          previewEvent(
            'e1',
            '2026-08-06T10:00:00Z',
            [{ role: 'user', text: 'Move the button' }],
            {
              outcome: 'error',
              status_code: 403,
              error_detail: {
                error: { message: 'model_not_authorized for this key' },
              },
            }
          ),
        ]}
      ></session-chat-view>
    `);
    await el.updateComplete;
    const failed = el.shadowRoot!.querySelector('.bubble.failed')!;
    expect(failed).to.exist;
    expect(failed.textContent).to.contain('model_not_authorized');
    expect(failed.textContent).to.contain('Failed');
  });

  it('a read result that quotes an exit code stays completed', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .events=${[
          toolsEvent('e1', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_r',
              name: 'Read',
              text: '{"file_path": "fixture.json"}',
            },
            { kind: 'result', call_id: 'call_r', text: '{"exit_code": 1}' },
          ]),
        ]}
      ></session-chat-view>
    `);
    const [card] = await cards(el);
    expect(
      card
        .shadowRoot!.querySelector('[data-testid="session-tool-card"]')!
        .getAttribute('data-state')
    ).to.equal('completed');
    expect(card.shadowRoot!.querySelector('[data-testid="tool-failed"]')).to.be
      .null;
  });

  it('claude sessions use the Claude glyph and footer', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view
        .runtime=${'claude'}
        .events=${[
          previewEvent('e1', '2026-08-06T10:00:00Z', [
            { role: 'user', text: 'fix it' },
          ]),
          toolsEvent('e2', '2026-08-06T10:00:05Z', [
            {
              kind: 'call',
              call_id: 'call_c',
              name: 'Bash',
              text: '{"command": "ls"}',
            },
            { kind: 'result', call_id: 'call_c', text: 'a.ts' },
          ]),
        ]}
        .activity=${[
          activityItem({
            activity_type: 'turn_end',
            timestamp: '2026-08-06T10:00:42Z',
            title: 'Turn ended',
          }),
        ]}
      ></session-chat-view>
    `);
    const [card] = await cards(el);
    const root = card.shadowRoot!;
    expect(root.querySelector('.glyph')!.textContent!.trim()).to.equal('⏺');
    expect(root.textContent).to.contain('Bash');
    expect(root.textContent).to.contain('(ls)');
    expect(
      root.querySelector('[data-testid="tool-preview"]')!.textContent
    ).to.contain('⎿');
    const footer = el.shadowRoot!.querySelector('[data-testid="turn-footer"]')!;
    expect(footer.textContent!.trim()).to.match(/^Worked for 42s · done /);
  });
});

describe('opening shortened content', () => {
  const whole = `Start ${'of the report. '.repeat(250)}End`;
  const cut = `${whole.slice(0, 900)}\n[... truncated ${whole.length - 1800} chars ...]\n${whole.slice(-900)}`;
  const prompt = (id: string, text: string) =>
    previewEvent(id, '2026-01-01T10:00:00Z', [{ role: 'user', text }]);
  const withTool = (id: string, text: string) =>
    previewEvent(id, '2026-01-01T10:00:00Z', [{ role: 'user', text: 'Go' }], {
      tools: [
        { kind: 'call', call_id: 'c1', name: 'Read', text: '{}' },
        { kind: 'result', call_id: 'c1', text },
      ],
    });

  it('asks for the event once opened and shows its full text', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view .events=${[prompt('e1', cut)]}></session-chat-view>
    `);
    const asked: string[] = [];
    el.addEventListener('session-event-detail-requested', (event) =>
      asked.push((event as CustomEvent).detail.eventId)
    );
    const bubble = () =>
      el.shadowRoot!.querySelector<HTMLElement>('[data-kind="user_prompt"]')!;
    expect(bubble().textContent).to.contain('Truncated');
    bubble().querySelector<HTMLButtonElement>('.inline-toggle')!.click();
    expect(asked).to.deep.equal(['e1']);

    el.eventDetails = { e1: prompt('e1', whole) };
    await el.updateComplete;
    expect(bubble().querySelector('pre')!.textContent).to.equal(whole);
    expect(bubble().textContent).not.to.contain('Truncated');
  });

  it('asks for the event of an opened tool card', async () => {
    const el = await fixture<SessionChatView>(html`
      <session-chat-view .events=${[withTool('e1', cut)]}></session-chat-view>
    `);
    const asked: string[] = [];
    el.addEventListener('session-event-detail-requested', (event) =>
      asked.push((event as CustomEvent).detail.eventId)
    );
    const card = el.shadowRoot!.querySelector('session-tool-card')!;
    card
      .shadowRoot!.querySelector<HTMLButtonElement>(
        '[data-testid="tool-toggle"]'
      )!
      .click();
    expect(asked).to.deep.equal(['e1']);

    el.eventDetails = { e1: withTool('e1', whole) };
    await el.updateComplete;
    await (card as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    expect(
      card.shadowRoot!.querySelector('[data-testid="tool-result"]')!.textContent
    ).to.contain(whole);
  });
});
