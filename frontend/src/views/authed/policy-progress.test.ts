import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './policies-view';
import type { RulePanels } from './rule-panels';

describe('Policy save progress', () => {
  const original = location.href;
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    history.replaceState(null, '', original);
  });

  it('keeps progress visible through revision checks and the active version read', async () => {
    localStorage.setItem('accessToken', 'test');
    history.replaceState(null, '', '/console/policies?tab=files');
    setNewConsoleForTest(true);
    setConsoleSession({
      enabled: true,
      permissions: ['view_policies', 'manage_policies'],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: 'one',
      }),
    });
    let save!: () => void;
    let verify!: () => void;
    let applied = false;
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/policies/current')) {
        if (applied) await new Promise<void>((resolve) => (verify = resolve));
        return Response.json({
          text: 'version: "1.0"',
          baseline: 'base',
          version: {
            version_number: applied ? 2 : 1,
            created_at: '2026-01-01T00:00:00Z',
          },
        });
      }
      if (url.pathname.endsWith('/policies/review'))
        return Response.json({
          changes: [{ name: 'Refunds', operation: 'modify', section: 'tools' }],
          revision: 'review',
          principals: { users: 2 },
          bindings: {},
          requires: ['manage_policies'],
        });
      if (url.pathname.endsWith('/policies/apply-reviewed')) {
        await new Promise<void>((resolve) => (save = resolve));
        applied = true;
        return Response.json({ version: 2 });
      }
      return Response.json({ features: {}, items: [], matched: 0, total: 0 });
    });
    const host = await fixture(html`<policies-view></policies-view>`);
    const panel = host.shadowRoot!.querySelector<RulePanels>('rule-panels')!;
    const root = panel.shadowRoot!;
    const button = (label: string) =>
      [...root.querySelectorAll('sl-button')].find(
        (el) => el.textContent?.trim() === label
      )!;
    await waitUntil(() => root.querySelector('pre'));
    button('Edit draft').click();
    await waitUntil(() => root.querySelector('textarea'));
    const input = root.querySelector('textarea')!;
    input.value = 'version: "1.0"\ntools: []';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => !button('Apply file').disabled);
    button('Apply file').click();
    await waitUntil(() => root.querySelector('sl-dialog'));
    root.querySelector<HTMLElement>('sl-dialog [variant=primary]')!.click();
    await waitUntil(() => !!save);
    await panel.updateComplete;
    expect(
      root.querySelector('sl-dialog [role=status]')?.textContent
    ).to.include('revision');
    save();
    await waitUntil(() => !!verify);
    expect(
      root.querySelector('[data-policy-progress]')?.textContent
    ).to.include('active version');
    verify();
    await waitUntil(() => root.textContent?.includes('Version 2 is active'));
    expect(root.querySelector('[data-policy-progress]')).not.to.exist;
  });
});
