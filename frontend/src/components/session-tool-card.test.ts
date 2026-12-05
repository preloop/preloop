import { expect, fixture, html } from '@open-wc/testing';
import './session-tool-card';
import type { SessionToolCard } from './session-tool-card';
import type { LiveToolCall } from '../utils/live-session';
import { sessionTools, type SessionTool } from '../utils/session-live';
import type { RuntimeSessionActivityItem } from '../types';

/** Synthetic fixture: placeholder tool names, invented call ids. */
function call(overrides: Partial<LiveToolCall> = {}): LiveToolCall {
  return {
    key: 'gw:call_1',
    id: 'call_1',
    stableId: true,
    name: 'terminal',
    serverName: null,
    state: 'requested',
    summary: 'pytest -q',
    argumentsText: '{\n  "command": "pytest -q"\n}',
    resultText: null,
    durationMs: null,
    timestamp: '2026-10-02T09:00:05Z',
    redacted: false,
    truncated: false,
    repositoryArgs: null,
    ...overrides,
  };
}

async function renderCard(value: LiveToolCall): Promise<SessionToolCard> {
  const el = await fixture<SessionToolCard>(
    html`<session-tool-card .call=${value}></session-tool-card>`
  );
  await el.updateComplete;
  return el;
}

describe('session-tool-card', () => {
  it('names the tool, its lifecycle state and the deciding argument', async () => {
    const el = await renderCard(call({ state: 'completed', durationMs: 1200 }));

    const card = el.shadowRoot!.querySelector(
      '[data-testid="session-tool-card"]'
    )!;
    expect(card.getAttribute('data-state')).to.equal('completed');
    expect(card.querySelector('.name')?.textContent?.trim()).to.equal(
      'terminal'
    );
    expect(card.querySelector('.state')?.textContent?.trim()).to.equal(
      'completed'
    );
    expect(card.querySelector('.duration')?.textContent?.trim()).to.equal(
      '1.2s'
    );
    expect(
      card.querySelector('[data-testid="tool-summary"]')?.textContent?.trim()
    ).to.equal('pytest -q');
  });

  it('says requested, not running, when only the call was observed', async () => {
    const el = await renderCard(call({ state: 'requested' }));

    expect(
      el
        .shadowRoot!.querySelector('[data-testid="session-tool-card"]')!
        .getAttribute('data-state')
    ).to.equal('requested');
    expect(
      el.shadowRoot!.querySelector('.state')?.textContent?.trim()
    ).to.equal('requested');
  });

  it('keeps arguments and the result collapsed until asked', async () => {
    const el = await renderCard(
      call({ state: 'completed', resultText: '42 passed' })
    );

    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-arguments"]')
    ).to.equal(null);

    const toggle = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="tool-toggle"]'
    )!;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    toggle.click();
    await el.updateComplete;

    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-arguments"]')
        ?.textContent
    ).to.contain('pytest -q');
    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-result"]')?.textContent
    ).to.contain('42 passed');
  });

  it('offers no expander when nothing was captured', async () => {
    const el = await renderCard(
      call({ argumentsText: null, resultText: null, summary: '' })
    );

    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-toggle"]')
    ).to.equal(null);
  });

  it('says so honestly when the capture policy withheld the payload', async () => {
    const el = await renderCard(
      call({ argumentsText: null, redacted: true, resultText: null })
    );

    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="tool-toggle"]'
    )!.click();
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-arguments-withheld"]')
        ?.textContent
    ).to.contain('Withheld by capture policy');
  });

  it('renders a nameless tool honestly instead of blanking the row', async () => {
    const el = await renderCard(call({ name: null, summary: '' }));

    expect(el.shadowRoot!.querySelector('.name')?.textContent?.trim()).to.equal(
      'tool (name not captured)'
    );
  });

  it('flags a row whose identity could not be proven', async () => {
    const el = await renderCard(call({ id: null, stableId: false }));

    const badges = Array.from(el.shadowRoot!.querySelectorAll('sl-badge')).map(
      (badge) => badge.textContent?.trim()
    );
    expect(badges).to.include('unmatched');
  });

  it('flags redaction and truncation from the producer', async () => {
    const el = await renderCard(call({ redacted: true, truncated: true }));

    const badges = Array.from(el.shadowRoot!.querySelectorAll('sl-badge')).map(
      (badge) => badge.textContent?.trim()
    );
    expect(badges).to.include('Redacted');
    expect(badges).to.include('Truncated');
  });

  it('renders captured payloads as text, never as markup', async () => {
    const el = await renderCard(
      call({
        argumentsText: '<img src=x onerror="window.__pwned = true">',
        resultText: '<script>window.__pwned = true</script>',
      })
    );
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="tool-toggle"]'
    )!.click();
    await el.updateComplete;

    expect(el.shadowRoot!.querySelector('img')).to.equal(null);
    expect(el.shadowRoot!.querySelector('script')).to.equal(null);
    expect(
      el.shadowRoot!.querySelector('[data-testid="tool-arguments"]')
        ?.textContent
    ).to.contain('onerror');
    expect((window as unknown as Record<string, unknown>).__pwned).to.equal(
      undefined
    );
  });
});

describe('session-tool-card quiet facts (U-07)', () => {
  it('says nothing for an unknown state, a zero duration or the default allow reason', async () => {
    const el = await renderCard(
      call({
        state: 'unknown',
        durationMs: 0,
        summary: 'No central native rule requires approval',
      })
    );
    const text = (el.shadowRoot!.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.not.contain('unknown');
    expect(text).to.not.match(/\b0(\.0)?m?s\b/);
    expect(text).to.not.contain('No central native rule');
    expect(text).to.contain('terminal');
  });
});

describe('session-tool-card native policy decision (#2561)', () => {
  async function renderCaptured(
    value: SessionTool
  ): Promise<HTMLElement | null> {
    const el = await fixture<SessionToolCard>(
      html`<session-tool-card .tool=${value}></session-tool-card>`
    );
    await el.updateComplete;
    return el.shadowRoot!.querySelector('summary');
  }

  it('shows the recorded decision and duration of a native hook row', async () => {
    // Built from the activity record the API returns for a native Bash call.
    const [tool] = sessionTools(
      [],
      [
        {
          activity_id: 'activity-example-1',
          activity_type: 'tool_call',
          timestamp: '2026-10-02T10:00:01Z',
          title: 'Bash',
          tool_name: 'Bash',
          status: 'allowed',
          summary: 'command (3 chars)',
          metadata: {
            origin: 'native_hook',
            source: 'claude_code',
            decision: 'allow',
            duration_ms: 21,
          },
        } as RuntimeSessionActivityItem,
      ]
    );
    const summary = (await renderCaptured(tool))!.textContent!.replace(
      /\s+/g,
      ' '
    );
    expect(summary).to.contain('Bash · Policy decision: Allowed · 21ms');
    expect(summary).not.to.contain('unknown');
    expect(summary).not.to.contain('0.0s');
  });

  it('keeps the lifecycle label on the execution row', async () => {
    const summary = (await renderCaptured({
      id: 'tool:one',
      callId: 'one',
      name: 'Bash',
      timestamp: '2026-10-02T10:00:02Z',
      phase: 'completed',
      redacted: false,
      truncated: false,
      durationMs: 1200,
    }))!.textContent!.replace(/\s+/g, ' ');
    expect(summary).to.contain('Bash · completed · 1.2s');
    expect(summary).not.to.contain('Policy decision');
  });
});

describe('session-tool-card stored edit diffs', () => {
  it('renders an Edit call as a diff without expanding', async () => {
    const el = await renderCard(
      call({
        name: 'Edit',
        argumentsText: JSON.stringify({
          file_path: 'src/app.ts',
          old_string: 'const a = 1;',
          new_string: 'const a = 2;',
        }),
      })
    );
    const diff = el.shadowRoot!.querySelector(
      '[data-testid="tool-edit-diff"]'
    ) as HTMLElement & { updateComplete: Promise<unknown> };
    expect(diff).to.exist;
    await diff.updateComplete;
    const file = diff.shadowRoot!.querySelector('[data-testid="diff-file"]')!;
    expect(file.textContent).to.contain('src/app.ts');
    expect(file.querySelectorAll('[data-kind="del"]')).to.have.length(1);
    expect(file.querySelectorAll('[data-kind="add"]')).to.have.length(1);
  });

  it('shows no diff for other tools or redacted edits', async () => {
    const plain = await renderCard(call());
    expect(plain.shadowRoot!.querySelector('[data-testid="tool-edit-diff"]')).to
      .not.exist;
    const redacted = await renderCard(
      call({
        name: 'Edit',
        redacted: true,
        argumentsText: JSON.stringify({ old_string: 'a', new_string: 'b' }),
      })
    );
    expect(redacted.shadowRoot!.querySelector('[data-testid="tool-edit-diff"]'))
      .to.not.exist;
  });
});
