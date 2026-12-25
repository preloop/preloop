/**
 * Moving between two extension definitions with the real route table and the
 * real router: a link, both spellings of the address, Back and Forward, and a
 * read that answers late. The router keeps the same routed host when only the
 * identity changes, so the title must still take focus and be announced.
 */
import { expect, fixtureCleanup, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches, type UserProfile } from '../api';
import {
  type ConsoleNavigation,
  type ConsolePreferences,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import type { ExtensionDefinition } from './extension-definition';
import { path } from './extension-evidence';
import './lit-app';

const NEW = '/console/agents/extensions/claude_code/skill/';
const OLD = '/console/settings/compliance/extensions/claude_code/skill/';

const review = (id: string) => ({
  agent_kind: 'claude_code',
  extension_kind: 'skill',
  extension_id: id,
  latest: { details: { name: 'Skill ' + id } },
  revision: 1,
  evidence_revision: 'a'.repeat(64),
  devices: ['device-1'],
  installations: 1,
  sessions: 0,
  seats: 1,
  hashes: [],
  files: [],
  versions: [],
  scopes: [],
  sources: [],
  decidable: true,
  failures: [],
  delivered: 0,
  denial: { status: 'will_block' },
  approval: null,
});

describe('extension definition history with the real router', () => {
  let app: HTMLElement;
  let delay = 0;
  const start = location.pathname + location.search;

  const shell = () =>
    app.shadowRoot?.querySelector('main')?.querySelector('console-shell');
  const host = () => shell()?.querySelector(':scope > extension-detail-view');
  const definition = () =>
    host()?.shadowRoot?.querySelector<ExtensionDefinition>(
      'extension-definition'
    ) ?? null;
  const heading = () =>
    definition()?.shadowRoot?.querySelector<HTMLElement>('h1') ?? null;

  const clickLink = (href: string): void => {
    const anchor = document.createElement('a');
    anchor.href = href;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
  };

  /** Wait until the title of `id` holds focus and the frame announced it. */
  async function landed(id: string, how: string): Promise<Element> {
    await waitUntil(
      () =>
        heading()?.textContent?.trim() === 'Skill ' + id ||
        heading()?.textContent?.trim() === id,
      `${how}: title of ${id}`,
      { timeout: 15000 }
    );
    await waitUntil(
      () =>
        !!heading() && definition()!.shadowRoot!.activeElement === heading(),
      `${how}: the title of ${id} never took focus`,
      { timeout: 5000 }
    );
    // A first load is never announced (the frame's rule for every route).
    if (how !== 'cold load')
      await waitUntil(
        () =>
          shell()
            ?.shadowRoot?.querySelector('.route-announcement')
            ?.textContent?.includes(id),
        `${how}: ${id} was not announced`,
        { timeout: 5000 }
      );
    return host()!;
  }

  before(async () => {
    invalidateApiCaches();
    (window as Window & { BRAND_CONFIG?: unknown }).BRAND_CONFIG = {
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
    localStorage.setItem('refreshToken', 'test-refresh-token');
    // Let the real shell establish the session from the saved choice and scope.
    const scope = 'membership-scope';
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(
        String(input instanceof Request ? input.url : input),
        location.origin
      );
      let body: unknown = {};
      if (url.pathname.endsWith('/auth/users/me'))
        body = {
          id: 'member',
          person_id: 'person',
          account_id: 'account',
          username: 'member',
          email: 'member@example.com',
          email_verified: true,
          team_ids: [],
          permissions: ['view_agents'],
        } satisfies UserProfile;
      else if (url.pathname.endsWith('/features')) body = { features: {} };
      else if (url.pathname.endsWith('/account/details'))
        body = { id: 'account', organization_name: 'Example' };
      else if (url.pathname.endsWith('/console/me'))
        body = {
          scope,
          revision: '1',
          new_console: true,
          impersonating: false,
          revealed: ['agents'],
          show_everything: false,
          sections: {},
          home_tab: null,
        } satisfies ConsolePreferences;
      else if (url.pathname.endsWith('/console/navigation'))
        body = {
          scope,
          permission_revision: '1',
          children: {
            home: ['briefing'],
            inbox: ['attention'],
            agents: ['agents'],
          },
          exists: {},
          sections: [],
        } satisfies ConsoleNavigation;
      else if (url.pathname.endsWith('/api/v1' + path)) {
        const id = url.searchParams.get('extension_id');
        if (url.searchParams.get('view') === 'review' && id) {
          if (delay) await new Promise((r) => setTimeout(r, delay));
          body = review(id);
        } else body = { items: [], nextCursor: null };
      } else if (
        /\/(trackers|executions|approval-requests)\b/.test(url.pathname)
      )
        body = [];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    history.replaceState({}, '', NEW + 'alpha');
    app = document.createElement('lit-app');
    document.body.append(app);
    await landed('alpha', 'cold load');
  });

  after(() => {
    app.remove();
    fixtureCleanup();
    sinon.restore();
    resetConsolePreferencesForTest();
    localStorage.clear();
    delete (window as Window & { BRAND_CONFIG?: unknown }).BRAND_CONFIG;
    history.replaceState({}, '', start);
  });

  it('focuses and announces each identity on links, Back and Forward', async () => {
    const first = host();
    clickLink(NEW + 'beta');
    const reused = await landed('beta', 'link to beta');
    expect(reused, 'the router keeps the routed host').to.equal(first);

    delay = 400;
    clickLink(OLD + 'gamma');
    // The title renders from the identity before the late read answers.
    await landed('gamma', 'old spelling, delayed read');
    delay = 0;

    history.back();
    await landed('beta', 'Back to beta');
    history.back();
    await landed('alpha', 'Back to alpha');
    history.forward();
    await landed('beta', 'Forward to beta');
  });

  it('keeps focus a person moved inside the page', async () => {
    clickLink(NEW + 'delta');
    await landed('delta', 'link to delta');
    const crumb =
      definition()!.shadowRoot!.querySelector<HTMLElement>('.page-crumb a')!;
    crumb.focus();
    // A re-render with the same address must not pull focus back.
    await definition()!.updateComplete;
    await new Promise((r) => requestAnimationFrame(r));
    expect(definition()!.shadowRoot!.activeElement).to.equal(crumb);
  });
});
