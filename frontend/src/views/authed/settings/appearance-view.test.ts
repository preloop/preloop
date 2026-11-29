import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';

import '../../../components/view-header.ts';
import './appearance-view';
import type { AppearanceView } from './appearance-view';

describe('AppearanceView', () => {
  afterEach(() => {
    localStorage.clear();
  });

  it('renders the appearance header and theme options', async () => {
    const element = (await fixture(
      html`<appearance-view></appearance-view>`
    )) as AppearanceView;
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header?.getAttribute('headerText')).to.equal('Appearance');
    const buttons = element.shadowRoot?.querySelectorAll('sl-radio-button');
    expect(buttons?.length).to.equal(3);
  });

  it('defaults to the system theme when none stored', async () => {
    localStorage.removeItem('theme');
    const element = (await fixture(
      html`<appearance-view></appearance-view>`
    )) as AppearanceView;
    await element.updateComplete;

    expect((element as any).selectedTheme).to.equal('system');
  });

  it('reads a previously stored theme', async () => {
    localStorage.setItem('theme', 'dark');
    const element = (await fixture(
      html`<appearance-view></appearance-view>`
    )) as AppearanceView;
    await element.updateComplete;

    expect((element as any).selectedTheme).to.equal('dark');
  });

  it('persists and broadcasts a theme change', async () => {
    const element = (await fixture(
      html`<appearance-view></appearance-view>`
    )) as AppearanceView;
    await element.updateComplete;

    let dispatched: string | null = null;
    const listener = (e: Event) => {
      dispatched = (e as CustomEvent).detail.theme;
    };
    window.addEventListener('theme-change', listener);

    const group = element.shadowRoot?.querySelector('sl-radio-group') as any;
    group.value = 'light';
    (element as any).handleThemeChange({
      target: group,
    } as unknown as CustomEvent);
    await element.updateComplete;

    window.removeEventListener('theme-change', listener);

    expect((element as any).selectedTheme).to.equal('light');
    expect(localStorage.getItem('theme')).to.equal('light');
    expect(dispatched).to.equal('light');
  });
});

describe('AppearanceView Next steps switch', () => {
  let fetchStub: sinon.SinonStub;
  let guide: Record<string, unknown> | null;
  const patches: unknown[] = [];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic-test-token');
    patches.length = 0;
    guide = {
      intent: null,
      welcome_dismissed: false,
      next_steps_hidden: true,
      skipped_steps: {},
      legacy_migrated: false,
      delivery_report_enabled: null,
    };
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (!url.startsWith('/api/v1/guide/me')) {
          return new Response('{}', { status: 200 });
        }
        if (guide === null) return new Response('{}', { status: 404 });
        if (init?.method === 'PATCH') {
          const body = JSON.parse(String(init.body));
          patches.push(body);
          guide = { ...guide, ...body };
        }
        return new Response(JSON.stringify(guide), { status: 200 });
      });
  });

  afterEach(() => {
    fetchStub.restore();
    invalidateApiCaches();
  });

  async function mountSwitch(): Promise<{ el: AppearanceView; sw: any }> {
    const el = await fixture<AppearanceView>(
      html`<appearance-view></appearance-view>`
    );
    await waitUntil(
      () => (el as any).showNextSteps !== null,
      'the guide read never answered'
    );
    await el.updateComplete;
    return { el, sw: el.shadowRoot!.querySelector('.next-steps-switch') };
  }

  // The switch shows the server's state. Rejects a switch that defaults to
  // on and so misstates a card the user hid.
  it('reads its state from the guide', async () => {
    const { sw } = await mountSwitch();
    expect(sw.textContent.trim()).to.equal('Show Next steps on the Overview');
    expect(sw.checked).to.be.false;
    expect(sw.disabled).to.be.false;
  });

  // Protects AC 20: turning it on writes next_steps_hidden false, which is
  // what brings the card back on the next Overview load.
  it('turning it on sends next_steps_hidden false', async () => {
    const { el, sw } = await mountSwitch();
    sw.checked = true;
    sw.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => patches.length === 1, 'no PATCH');
    expect(patches).to.deep.equal([{ next_steps_hidden: false }]);
    await waitUntil(() => (el as any).showNextSteps === true);
  });

  // An older server has no guide; the switch must not pretend to work.
  it('is disabled with a note when the server has no guide', async () => {
    guide = null;
    const { el, sw } = await mountSwitch();
    expect(sw.disabled).to.be.true;
    expect(
      el.shadowRoot!.querySelector('.switch-note')!.textContent!.trim()
    ).to.equal('Not available on this server');
    expect(patches).to.have.length(0);
  });
});
