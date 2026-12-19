import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { LitElement } from 'lit';
import sinon from 'sinon';

import '../../components/console-route-skeleton';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { invalidateApiCaches } from '../../api';
import { LOCATION_CHANGED } from '../../router';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './console-shell';
import type { ConsoleShell } from './console-shell';

// A synthetic page that, like Roles and Members, draws its title through the
// shared directory skeleton. Until its read settles it has no title at all.
class SkeletonPage extends LitElement {
  static properties = { ready: { type: Boolean }, denied: { type: Boolean } };
  ready = false;
  denied = false;
  render(): unknown {
    return html`<input
        aria-label="Search"
      />${this.ready ? this.heading() : html`<p>Loading</p>`}`;
  }
  private heading(): unknown {
    return html`<console-route-skeleton
      directory
      .shape=${{ heading: 'Synthetic page', state: 'A synthetic page.' }}
      .busy=${false}
      >${this.denied ? html`<p>You cannot see this page.</p>` : ''}
    </console-route-skeleton>`;
  }
}
customElements.define('synthetic-skeleton-page', SkeletonPage);

type Shell = ConsoleShell & {
  _newFrame: boolean;
  _featuresLoaded: boolean;
  _permissionsLoaded: boolean;
};

const json = (body: unknown): Response =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

describe('console-shell heading focus on entry', () => {
  const start = location.href;
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    invalidateApiCaches();
    (window as unknown as { BRAND_CONFIG: unknown }).BRAND_CONFIG = {
      name: 'Preloop',
      domain: 'example.com',
      company: { legal_name: 'Example', address: '', city: '' },
      branding: {
        logo_light: '/logo.svg',
        logo_dark: '/logo-dark.svg',
        favicon: '/favicon.ico',
        primary_color: '#000',
        gradient_product: '',
        gradient_ai: '',
      },
      social: { twitter: '', linkedin: '', instagram: '' },
    };
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.endsWith('/api/v1/auth/users/me'))
        return json({
          id: 'member',
          account_id: 'account',
          username: 'jane',
          email: 'jane@example.com',
          email_verified: true,
          permissions: null,
        });
      if (/\/api\/v1\/(trackers|flows\/executions|approval-requests)/.test(url))
        return json([]);
      return json({});
    });
  });
  afterEach(() => {
    resetConsolePreferencesForTest();
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    history.replaceState(null, '', start);
  });

  /** Mount the frame, then let the router swap a focused pending title for
   * the page, as a keyboard Enter on a navigation link does. */
  async function enter(
    path: string,
    page: { ready?: boolean; denied?: boolean } = {}
  ): Promise<SkeletonPage> {
    const shell = (await fixture(
      html`<console-shell></console-shell>`
    )) as Shell;
    await waitUntil(
      () => shell._featuresLoaded && shell._permissionsLoaded,
      'the frame did not load'
    );
    shell._newFrame = true;
    await shell.updateComplete;
    const pending = document.createElement(
      'console-route-skeleton'
    ) as ConsoleRouteSkeleton;
    pending.shape = { heading: 'Synthetic page' };
    shell.appendChild(pending);
    history.pushState(null, '', path);
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await pending.updateComplete;
    pending.focusHeading();
    const next = document.createElement(
      'synthetic-skeleton-page'
    ) as SkeletonPage;
    next.ready = page.ready ?? false;
    next.denied = page.denied ?? false;
    // Replacing the focused title drops focus on the body.
    pending.replaceWith(next);
    return next;
  }

  const focused = (page: SkeletonPage): boolean => {
    const skeleton = page.shadowRoot?.querySelector('console-route-skeleton');
    const h1 = skeleton?.shadowRoot?.querySelector('h1');
    return !!h1 && skeleton!.shadowRoot!.activeElement === h1;
  };

  for (const path of ['/console/people/roles', '/console/settings/roles'])
    it(`focuses a populated title at ${path}`, async () => {
      const page = await enter(path, { ready: true });
      await waitUntil(() => focused(page), 'the page title never took focus');
    });

  it('focuses a title that renders after a pending read', async () => {
    const page = await enter('/console/people/roles');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(focused(page)).to.equal(false);
    page.ready = true;
    await waitUntil(() => focused(page), 'the late title never took focus');
  });

  it('focuses the title of an unavailable page', async () => {
    const page = await enter('/console/connections', {
      ready: true,
      denied: true,
    });
    await waitUntil(() => focused(page), 'the denied title never took focus');
  });

  it('leaves a control the person focused deliberately', async () => {
    const page = await enter('/console/people/roles');
    await new Promise((resolve) => setTimeout(resolve, 50));
    const search = page.shadowRoot!.querySelector('input')!;
    search.focus();
    page.ready = true;
    await page.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(page.shadowRoot!.activeElement === search).to.equal(true);
    expect(focused(page)).to.equal(false);
  });

  it('keeps the next title when an earlier page settles late', async () => {
    const page = await enter('/console/people/roles');
    const next = document.createElement(
      'console-route-skeleton'
    ) as ConsoleRouteSkeleton;
    next.shape = { heading: 'Next page' };
    page.replaceWith(next);
    history.pushState(null, '', '/console/people');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await next.updateComplete;
    // The loading renderer focuses the pending title of the next route.
    next.focusHeading();
    const h1 = next.shadowRoot!.querySelector('h1')!;
    expect(next.shadowRoot!.activeElement === h1).to.equal(true);
    page.ready = true;
    await page.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(next.shadowRoot!.activeElement === h1).to.equal(true);
  });

  for (const path of [
    '/console/people/roles',
    '/console/settings/roles',
    '/console/agents/connections',
  ])
    it(`focuses the late title on a cold load of ${path}`, async () => {
      history.replaceState(null, '', path);
      setNewConsoleForTest(true);
      const page = document.createElement(
        'synthetic-skeleton-page'
      ) as SkeletonPage;
      const shell = (await fixture(
        html`<console-shell>${page}</console-shell>`
      )) as Shell;
      await waitUntil(
        () => shell._featuresLoaded && shell._permissionsLoaded,
        'the frame did not load'
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      page.ready = true;
      await waitUntil(() => focused(page), 'the cold title never took focus');
    });
});

// A synthetic page that, like an agent page, draws its own title after a
// read and tells the frame when it exists.
class AgentTitlePage extends LitElement {
  static properties = { ready: { type: Boolean } };
  ready = false;
  render(): unknown {
    return this.ready
      ? html`<button data-row>Row</button>
          <header>
            <h1 tabindex="-1" data-agent-heading>Synthetic agent</h1>
          </header>`
      : html`<p>Loading</p>`;
  }
  protected updated(): void {
    if (this.ready)
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
  }
}
customElements.define('synthetic-agent-title-page', AgentTitlePage);

// A synthetic page that, like a device page, renders its own native title.
class DeviceTitlePage extends AgentTitlePage {
  render(): unknown {
    return this.ready
      ? html`<button data-row>Row</button>
          <header>
            <h1 tabindex="-1" data-device-heading>Workstation 01</h1>
          </header>`
      : html`<p>Loading</p>`;
  }
}
customElements.define('synthetic-device-title-page', DeviceTitlePage);

describe('console-shell agent title focus', () => {
  const start = location.href;
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.endsWith('/api/v1/auth/users/me'))
        return json({
          id: 'member',
          account_id: 'account',
          username: 'jane',
          email: 'jane@example.com',
          email_verified: true,
          permissions: null,
        });
      return json({});
    });
  });
  afterEach(() => {
    resetConsolePreferencesForTest();
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    history.replaceState(null, '', start);
  });

  const titleFocused = (page: AgentTitlePage): boolean => {
    const h1 = page.shadowRoot?.querySelector('h1[data-agent-heading]');
    return !!h1 && page.shadowRoot!.activeElement === h1;
  };

  async function enter(path: string): Promise<AgentTitlePage> {
    const shell = (await fixture(
      html`<console-shell></console-shell>`
    )) as Shell;
    await waitUntil(
      () => shell._featuresLoaded && shell._permissionsLoaded,
      'the frame did not load'
    );
    shell._newFrame = true;
    await shell.updateComplete;
    const pending = document.createElement(
      'console-route-skeleton'
    ) as ConsoleRouteSkeleton;
    pending.shape = { heading: 'Agent' };
    shell.appendChild(pending);
    history.pushState(null, '', path);
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await pending.updateComplete;
    pending.focusHeading();
    const next = document.createElement(
      'synthetic-agent-title-page'
    ) as AgentTitlePage;
    pending.replaceWith(next);
    return next;
  }

  it('focuses an agent title that renders after Enter on its row', async () => {
    const page = await enter('/console/agents/agent-1');
    await new Promise((resolve) => setTimeout(resolve, 50));
    page.ready = true;
    await waitUntil(
      () => titleFocused(page),
      'the agent title never took focus'
    );
  });

  it('leaves a row the page restored before its title settles', async () => {
    const page = await enter('/console/agents/agent-1');
    page.ready = true;
    await page.updateComplete;
    page.shadowRoot!.querySelector<HTMLElement>('[data-row]')!.focus();
    page.requestUpdate();
    await page.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    const row = page.shadowRoot!.querySelector('[data-row]');
    expect(!!row && page.shadowRoot!.activeElement === row).to.equal(true);
  });

  for (const path of ['/console/agents/agent-1'])
    it(`focuses the agent title on a cold load of ${path}`, async () => {
      history.replaceState(null, '', path + '?tab=notes');
      setNewConsoleForTest(true);
      const page = document.createElement(
        'synthetic-agent-title-page'
      ) as AgentTitlePage;
      const shell = (await fixture(
        html`<console-shell>${page}</console-shell>`
      )) as Shell;
      await waitUntil(
        () => shell._featuresLoaded && shell._permissionsLoaded,
        'the frame did not load'
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      page.ready = true;
      await waitUntil(
        () => titleFocused(page),
        'the cold title never took focus'
      );
    });

  const deviceFocused = (page: LitElement): boolean => {
    const h1 = page.shadowRoot?.querySelector('h1[data-device-heading]');
    return !!h1 && page.shadowRoot!.activeElement === h1;
  };

  it('focuses a device title that renders after Enter on a Devices row', async () => {
    const shell = (await fixture(
      html`<console-shell></console-shell>`
    )) as Shell;
    await waitUntil(
      () => shell._featuresLoaded && shell._permissionsLoaded,
      'the frame did not load'
    );
    shell._newFrame = true;
    await shell.updateComplete;
    const page = document.createElement(
      'synthetic-device-title-page'
    ) as AgentTitlePage;
    shell.appendChild(page);
    history.pushState(null, '', '/console/devices/fp-1');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await new Promise((resolve) => setTimeout(resolve, 50));
    page.ready = true;
    await waitUntil(
      () => deviceFocused(page),
      'the device title never took focus'
    );
  });

  it('leaves a control a device page focused before its title settles', async () => {
    const shell = (await fixture(
      html`<console-shell></console-shell>`
    )) as Shell;
    await waitUntil(
      () => shell._featuresLoaded && shell._permissionsLoaded,
      'the frame did not load'
    );
    shell._newFrame = true;
    await shell.updateComplete;
    const page = document.createElement(
      'synthetic-device-title-page'
    ) as AgentTitlePage;
    shell.appendChild(page);
    history.pushState(null, '', '/console/devices/fp-1');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    page.ready = true;
    await page.updateComplete;
    page.shadowRoot!.querySelector<HTMLElement>('[data-row]')!.focus();
    page.requestUpdate();
    await page.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    const row = page.shadowRoot!.querySelector('[data-row]');
    expect(!!row && page.shadowRoot!.activeElement === row).to.equal(true);
  });

  for (const search of ['', '?tab=evidence'])
    it(`focuses the device title on a cold load${search && ' of ' + search}`, async () => {
      history.replaceState(null, '', '/console/devices/fp-1' + search);
      setNewConsoleForTest(true);
      const page = document.createElement(
        'synthetic-device-title-page'
      ) as AgentTitlePage;
      const shell = (await fixture(
        html`<console-shell>${page}</console-shell>`
      )) as Shell;
      await waitUntil(
        () => shell._featuresLoaded && shell._permissionsLoaded,
        'the frame did not load'
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      page.ready = true;
      await waitUntil(
        () => deviceFocused(page),
        'the cold device title never took focus'
      );
    });
});
