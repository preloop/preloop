import sinon from 'sinon';
import { Router } from '../router';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import {
  emulateMedia,
  sendKeys,
  sendMouse,
  setViewport,
} from '@web/test-runner-commands';
import shoelaceLight from '@shoelace-style/shoelace/dist/themes/light.css?inline';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import './tools-editor-component';
import type { ToolsEditorComponent } from './tools-editor-component';

describe('Tools server directory', () => {
  const theme = document.createElement('style');

  before(() => {
    theme.textContent = shoelaceLight;
    document.head.append(theme);
  });
  after(() => theme.remove());
  afterEach(async () => {
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
  });

  async function directory(): Promise<ShadowRoot> {
    await setViewport({ width: 1000, height: 900 });
    const servers = [
      'Documents',
      'Calendar',
      'Projects',
      'Storage',
      'Reports',
    ].map((name, i) => ({
      id: `server-${i}`,
      name,
      url: i ? 'https://example.com' : 'https://mcp.eu.intercom.com/mcp',
      status: 'active',
      auth_type: i ? 'none' : 'oauth',
      created_at: `2026-01-0${5 - i}`,
      connection_state: 'connected',
      added_by: i ? 'Editor' : 'Workspace administrator',
    }));
    const tools = [...servers, { id: null }].map(({ id }, i) => ({
      name: `read_${i}`,
      source: id ? 'mcp' : 'builtin',
      source_id: id,
      is_enabled: true,
      is_supported: true,
      access_rules: i
        ? []
        : ['allow', 'require_approval', 'deny'].map((action) => ({ action })),
    }));
    const editor = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .serverDirectory=${true}
        .mcpServers=${servers}
        .tools=${tools}
        .mcpDefault=${'deny'}
      ></tools-editor-component>
    `);
    const root = editor.shadowRoot!;
    await waitUntil(
      () =>
        getComputedStyle(
          root.querySelector('.directory')!
        ).gridTemplateColumns.split(' ').length === 3
    );
    return root;
  }

  it('shows the regional host’s mark and keeps initials on other cards', async () => {
    const root = await directory();
    const cards = root.querySelectorAll('.server-card');
    expect(cards[0].querySelector('img')?.getAttribute('src')).to.equal(
      '/images/servers/intercom.svg'
    );
    expect(cards[1].querySelector('.initial')?.textContent).to.equal('C');
  });

  it('opens the shared scope picker filtered by server ID', async () => {
    const root = await directory();
    const go = sinon.stub(Router, 'go').returns(false);
    try {
      root.querySelector<HTMLElement>('[data-action="add-rule"]')!.click();
      await waitUntil(
        () =>
          go.called &&
          !document.documentElement.classList.contains('changing-rule')
      );
      const url = new URL(String(go.firstCall.args[0]), location.origin);
      expect(url.pathname).to.equal('/console/rule-editor');
      expect(url.searchParams.get('server')).to.equal('server-0');
      expect(url.searchParams.get('step')).to.equal('scope');
    } finally {
      go.restore();
    }
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(`keeps the preset clickable after scrolling to Actions at ${width}px`, async () => {
      await setViewport({ width: 390, height: 844 });
      const pane = await fixture<HTMLDivElement>(html`
        <div style="height: 800px; overflow: auto">
          <div style="height: 900px"></div>
          <tools-editor-component
            .serverDirectory=${true}
            .mcpServers=${[{ id: 'docs', name: 'Documents', status: 'active' }]}
            .tools=${[{ name: 'list', source: 'mcp', source_id: 'docs', is_enabled: true }]}
            .readPresetServers=${new Set(['docs'])}
          ></tools-editor-component>
        </div>
      `);
      const editor = pane.querySelector('tools-editor-component')!;
      const root = editor.shadowRoot!;
      const menu = root.querySelector('sl-dropdown')!;
      const review = sinon.spy();
      editor.addEventListener('read-preset', review);
      pane.scrollTop = pane.scrollHeight;
      await menu.show();
      if (width !== 390) {
        await setViewport({ width, height: 844 });
        await waitUntil(
          () =>
            editor.style.getPropertyValue('--server-columns') ===
            (width === 820 ? '2' : '3')
        );
        await nextFrame();
      }
      const trigger = menu
        .querySelector('[slot=trigger]')!
        .getBoundingClientRect();
      const preset = menu.querySelector('[data-action="read-preset"]')!;
      const rect = preset.getBoundingClientRect();
      expect(rect.top).to.be.at.least(0);
      expect(rect.bottom).to.be.at.most(innerHeight);
      expect(rect.left).to.be.at.least(0);
      expect(rect.right).to.be.at.most(innerWidth);
      expect(trigger.left + trigger.width / 2).to.be.within(
        rect.left,
        rect.right
      );
      const x = Math.round(rect.left + rect.width / 2);
      const y = Math.round(rect.top + rect.height / 2);
      expect(root.elementFromPoint(x, y)).to.equal(preset);
      await sendMouse({ type: 'click', position: [x, y] });
      expect(review.calledOnce).to.be.true;
      expect(review.firstCall.args[0].detail).to.equal('docs');
    });
  }

  it('hit-tests the open menu above the following row’s action button', async () => {
    const root = await directory();
    const [first, , , secondRow] = root.querySelectorAll('sl-dropdown');
    await first.show();
    const menu = first.querySelector('sl-menu')!;
    const trigger = secondRow.querySelector('[slot=trigger]')!;
    const a = menu.getBoundingClientRect();
    const b = trigger.getBoundingClientRect();
    const x = (Math.max(a.left, b.left) + Math.min(a.right, b.right)) / 2;
    const y = (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2;
    expect(x).to.be.within(b.left, b.right);
    expect(y).to.be.within(b.top, b.bottom);
    expect(menu.contains(root.elementFromPoint(x, y))).to.equal(true);
  });

  for (const state of ['connecting', 'reconnect_required'] as const) {
    it(`offers Retry on a zero-tool server after sign-in (${state})`, async () => {
      const root = await directory();
      const editor = root.host as ToolsEditorComponent;
      editor.tools = [];
      editor.mcpServers = [
        {
          ...editor.mcpServers[0],
          status: 'error',
          connection_state: state,
          last_error: 'Sign-in not completed. Client metadata document (CIMD).',
        },
      ];
      await editor.updateComplete;
      const card = root.querySelector('.server-card')!;
      expect(card.textContent).to.contain('Sign-in not completed');
      expect(card.textContent).to.contain('Client metadata document (CIMD)');
      const retry = sinon.spy();
      editor.addEventListener('connect-oauth', retry);
      const button = [...card.querySelectorAll('sl-button')].find(
        (item) => item.textContent?.trim() === 'Retry'
      )!;
      button.click();
      expect(retry.firstCall.args[0].detail).to.equal('server-0');
    });
  }

  it('keeps the OAuth live region when the connection state changes', async () => {
    const root = await directory();
    const editor = root.host as ToolsEditorComponent;
    const status = root.querySelector(
      '[data-testid="oauth-connection-state"]'
    )!;
    expect(status.getAttribute('role')).to.equal('status');
    editor.mcpServers = editor.mcpServers.map((server) =>
      server.auth_type === 'oauth'
        ? { ...server, connection_state: 'reconnect_required' }
        : server
    );
    await editor.updateComplete;
    expect(
      root.querySelector('[data-testid="oauth-connection-state"]')
    ).to.equal(status);
    expect(status.textContent?.trim()).to.equal('Reconnect required');
  });

  it('associates the imported group disclosure with one panel for a multiword agent name', async () => {
    const editor = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .serverDirectory=${true}
        .mcpServers=${[{ id: 'local', name: 'Documents', url: 'http://localhost:7000/mcp' }]}
        .agents=${[{ display_name: 'Example workstation', managed_mcp_servers: ['Documents'] }]}
        instanceHost="app.example.com"
      ></tools-editor-component>
    `);
    const root = editor.shadowRoot!;
    const toggle = root.querySelector<HTMLButtonElement>('.section-toggle')!;
    const ids = toggle.getAttribute('aria-controls')!.split(/\s+/);
    expect(ids).to.have.length(1);
    const panel = root.getElementById(ids[0])!;
    toggle.click();
    await waitUntil(() => panel.querySelector('.imported-servers'));
    toggle.click();
    await waitUntil(() => panel.hidden);
  });

  it('aligns the name, status, rules and footer across each row, including Built-in', async () => {
    const root = await directory();
    const cards = [...root.querySelectorAll('.server-card')];
    expect(cards.at(-1)?.getAttribute('aria-label')).to.equal('Built-in');
    expect(cards[1].textContent).to.contain('No rules: deny by default');
    for (const row of [cards.slice(0, 3), cards.slice(3)]) {
      for (const card of row.slice(1)) {
        expect(card.getBoundingClientRect().height).to.equal(
          row[0].getBoundingClientRect().height
        );
        for (const selector of [
          '.card-heading',
          '.card-meta',
          '.card-rules',
          '.section-toggle',
        ]) {
          expect(
            card.querySelector(selector)!.getBoundingClientRect().y
          ).to.equal(row[0].querySelector(selector)!.getBoundingClientRect().y);
        }
      }
    }
  });

  it('opens a full-width panel below its row from the keyboard, then releases the tool rows', async () => {
    const root = await directory();
    const cards = [...root.querySelectorAll('.server-card')];
    const before = cards.map((card) => card.getBoundingClientRect());
    const toggle = cards[1].querySelector('button')!;
    const panel = root.getElementById(toggle.getAttribute('aria-controls')!)!;
    expect(root.querySelector('tool-list-item')).not.to.exist;
    toggle.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => panel.querySelector('tool-list-item'));
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    const bounds = panel.getBoundingClientRect();
    expect(bounds.width).to.equal(
      root.querySelector('.directory')!.getBoundingClientRect().width
    );
    expect(bounds.top).to.be.at.least(before[1].bottom);
    expect(bounds.bottom).to.be.at.most(cards[3].getBoundingClientRect().top);
    cards.forEach((card, i) => {
      const after = card.getBoundingClientRect();
      expect(after.x).to.equal(before[i].x);
      expect(after.width).to.equal(before[i].width);
      if (i < 3) expect(after.y).to.equal(before[i].y);
    });
    expect(root.activeElement).to.equal(toggle);
    await sendKeys({ press: 'Space' });
    await waitUntil(() => panel.hidden);
    expect(panel.querySelector('tool-list-item')).not.to.exist;
    expect(cards[3].getBoundingClientRect().y).to.equal(before[3].y);
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
  });

  for (const width of [1000, 1440]) {
    it(`stacks three open panels in card order at ${width}px`, async () => {
      const root = await directory();
      await setViewport({ width, height: 900 });
      const cards = [...root.querySelectorAll('.server-card')].slice(0, 3);
      let bottom = cards[0].getBoundingClientRect().bottom;
      for (const card of cards) {
        const toggle = card.querySelector(
          'button.section-toggle'
        ) as HTMLButtonElement;
        toggle.click();
        await waitUntil(() => card.hasAttribute('data-expanded'));
        const panel = root.getElementById(
          toggle.getAttribute('aria-controls')!
        )!;
        await Promise.allSettled(panel.getAnimations().map((a) => a.finished));
        expect(panel.getBoundingClientRect().top).to.be.at.least(bottom);
        expect(panel.querySelector('h3')!.textContent).to.include(
          card.getAttribute('aria-label')
        );
        const inset = (element: Element) =>
          parseFloat(getComputedStyle(element).paddingInlineStart);
        const row = panel.querySelector('tool-list-item')!.shadowRoot!;
        expect(inset(card)).to.equal(16);
        expect(inset(toggle)).to.equal(inset(card));
        expect(inset(panel.querySelector('h3')!)).to.equal(inset(card));
        expect(inset(row.querySelector('.tool-header')!)).to.equal(inset(card));
        expect(toggle.getBoundingClientRect().left).to.be.closeTo(
          card.getBoundingClientRect().left,
          1
        );
        bottom = panel.getBoundingClientRect().bottom;
      }
      expect(
        root.querySelectorAll('.server-card[data-expanded]').length
      ).to.equal(3);
    });
  }

  it('keeps the active panel through a rapid reversal and a change of column count', async () => {
    const root = await directory();
    const card = root.querySelectorAll('.server-card')[1];
    const toggle = card.querySelector('button')!;
    const panel = root.getElementById(toggle.getAttribute('aria-controls')!)!;
    toggle.click();
    await waitUntil(() => panel.querySelector('tool-list-item'));
    toggle.click();
    await waitUntil(() => panel.inert);
    toggle.click();
    await setViewport({ width: 390, height: 844 });
    await waitUntil(
      () =>
        getComputedStyle(
          root.querySelector('.directory')!
        ).gridTemplateColumns.split(' ').length === 1
    );
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(panel.querySelector('tool-list-item')).to.exist;
    expect(panel.getBoundingClientRect().top).to.equal(
      card.getBoundingClientRect().bottom
    );
  });

  it('skips panel motion when reduced motion is requested', async () => {
    await emulateMedia({ reducedMotion: 'reduce' });
    const root = await directory();
    const toggle = root.querySelector('button.section-toggle')!;
    const panel = root.getElementById(toggle.getAttribute('aria-controls')!)!;
    toggle.click();
    await waitUntil(() => !panel.hidden);
    expect(getComputedStyle(panel).transitionDuration).to.equal('0s');
    toggle.click();
    await waitUntil(() => panel.hidden);
    expect(panel.querySelector('tool-list-item')).not.to.exist;
  });
});
