import { setViewport } from '@web/test-runner-commands';
import { readCriteria } from '../views/authed/session-criteria';
import { filtersFromUrl } from '../console-map-api';
import { readPinOptions } from './pin-view';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  inboxPin,
  listPin,
  readPins,
  savePin,
  openPin,
  parsePin,
  type PinPage,
  type PinDescriptor,
} from '../console-pins';
import choices from '../console-pin-options';
import {
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
  updateConsolePreferences,
  getConsolePreferences,
  refreshPersonalViews,
} from '../utils/console-preferences';
import { Router } from '../router';
import './pinned-views';
import './pin-view';
import type { PinnedViews } from './pinned-views';

function enter(scope = 'one'): ConsoleReadCache {
  const cache = new ConsoleReadCache({
    scope,
    person: 'p',
    effectivePerson: 'p',
    account: 'a',
    accessRevision: '1',
  });
  setConsoleSession({ enabled: true, permissions: [], cache });
  return cache;
}

describe('Personal pinned views', () => {
  const failure = inboxPin({ kind: 'failures', q: 'transient' })!;
  const session = listPin('sessions', {
    state: 'live',
    sort: 'last_activity',
    relative_minutes: 1440,
  })!;
  let pins: PinDescriptor[],
    writes: Record<string, unknown>[],
    cache: ConsoleReadCache;
  let revision: number, refuse: number, scope: string;
  const snapshot = () => ({
    scope: 'one',
    new_console: true,
    impersonating: false,
    pin_scope: scope,
    pins,
    revision: String(revision).repeat(64),
    sections: {},
    revealed: [],
  });
  beforeEach(async () => {
    localStorage.clear();
    localStorage.setItem('accessToken', 'test-only');
    cache = enter();
    scope = 'personal';
    pins = [failure.descriptor, session.descriptor];
    revision = 1;
    refuse = 0;
    writes = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      expect(String(input)).to.match(/console\/me$/);
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body));
        writes.push(body);
        if (refuse) return Response.json({}, { status: refuse });
        expect(body.revision).to.equal(snapshot().revision);
        if (body.pins) pins = body.pins;
        revision++;
        return Response.json({ ...snapshot(), usage_unit: body.usage_unit });
      }
      return Response.json(snapshot());
    });
    await setConsoleFramesAvailable(true);
  });
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    sinon.restore();
  });
  it('derives only safe names, canonical routes and matching descriptors for every list', () => {
    for (const page of Object.keys(choices) as PinPage[]) {
      const id = '00000000-0000-4000-8000-000000000001';
      const selection =
        page === 'objects'
          ? { tab: 'agents', sort: 'last-active', direction: 'desc' }
          : page === 'projects'
            ? { tracker: id }
            : page === 'issues' || page === 'pulls'
              ? { tracker: id, project: id }
              : ['similar', 'dependencies', 'requirements'].includes(page)
                ? {
                    projects: id,
                    prompt: page === 'requirements' ? 'basic' : undefined,
                  }
                : {};
      const pin = listPin(page, selection)!;
      expect(parsePin(pin.descriptor)).to.deep.equal(pin);
      expect(pin.href).to.match(/^\/console[/?]/);
      for (const key of [
        'query',
        'cursor',
        'selected',
        'credentials',
        'results',
        'q',
        'token',
        'search',
      ]) {
        expect(listPin(page, { [key]: 'private' })).to.equal(null);
      }
    }
    expect(listPin('extensions', { fingerprint: 'private' })).to.equal(null);
    expect(
      listPin('connections', {})?.descriptor.filters.options?.state
    ).to.equal('active');
    for (const state of ['all', 'inactive']) {
      expect(listPin('connections', { state })?.href).to.include(
        'state=' + state
      );
    }
    const flow = listPin('flows', { sort: '-runs,flow' })!;
    expect(flow.href).to.include('group=none');
    expect(
      parsePin(flow.descriptor)?.descriptor.filters.options?.sort
    ).to.equal('-runs,flow');
    expect(listPin('sessions', { state: 'live' })).to.deep.equal(
      listPin('sessions', { state: 'live', sort: 'live' })
    );
    expect(listPin('invitations', { state: 'all' })!.href).to.equal(
      '/console/people/invitations?state='
    );
    expect(session.href).to.equal(
      '/console/sessions?relative_minutes=1440&sort=last_activity&state=live'
    );
    expect(listPin('sessions', { workspace_id: 'file:///private' })).to.equal(
      null
    );
    expect(listPin('sessions', { state: 'missing' })).to.equal(null);
    expect(listPin('map', { person: 'wrong' })).to.equal(null);
    expect(
      listPin('map', { view: 'table', window: '7d', idle: '0' })!.href
    ).to.equal('/console/map?idle=0&view=table&window=7d');
    expect(
      listPin('runs', {
        status: ['failed', 'waiting', 'failed'],
        sort: ['-started', 'flow'],
      })
    ).to.deep.equal(
      listPin('runs', { sort: '-started,flow', status: 'waiting,failed' })
    );
    expect(listPin('audit', { outcome: ['deny', 'allow'] })!.href).to.equal(
      '/console/audit?outcome=allow&outcome=deny&range=24h'
    );
    expect(
      parsePin({
        ...failure.descriptor,
        filters: {
          ...failure.descriptor.filters,
          options: { cursor: 'private' },
        },
      })
    ).to.equal(null);
  });
  it('ignores search, matches Inbox aliases, and keeps independent Decided filters', async () => {
    expect(
      inboxPin({ range: '30d', state: 'waiting', kind: 'failures' })
    ).to.deep.equal(failure);
    const pin = inboxPin({
      kind: 'approvals',
      state: 'decided',
      status: 'declined',
      tool: 'report:check',
      q: 'transient',
    })!;
    expect(pin.href).to.equal(
      '/console/inbox/approvals?state=decided&status=declined&tool=report%3Acheck'
    );
    await savePin(pin, false);
    expect(readPins()).to.have.length(3);
    expect(JSON.stringify(writes)).not.to.include('transient');
    expect(JSON.stringify(localStorage)).not.to.include('report:check');
    expect(JSON.stringify(writes)).not.to.include('href');
    enter('two');
    expect(readPins()).to.be.empty;
  });
  it('provides phone-sized disclosure, open and remove targets', async () => {
    const initial = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 390, height: 844 });
    try {
      const view = await fixture<PinnedViews>(
        html`<pinned-views></pinned-views>`
      );
      const root = view.shadowRoot!;
      root.querySelector<HTMLButtonElement>('h2 button')!.click();
      await view.updateComplete;
      const buttons = root.querySelectorAll('button');
      expect(buttons.length).to.equal(5);
      for (const button of buttons) {
        const { width, height } = button.getBoundingClientRect();
        expect(width).to.be.at.least(44);
        expect(height).to.be.at.least(44);
      }
    } finally {
      await setViewport(initial);
    }
  });
  it('keeps one shared toggle and removes only that shortcut', async () => {
    const view = await fixture<PinnedViews>(
      html`<pinned-views></pinned-views>`
    );
    const root = view.shadowRoot!;
    expect(root.querySelector('#pins')!.hasAttribute('hidden')).to.be.true;
    root.querySelector<HTMLButtonElement>('h2 button')!.click();
    await view.updateComplete;
    const remove = root.querySelector<HTMLButtonElement>('.remove')!;
    remove.focus();
    remove.click();
    await waitUntil(() => root.querySelectorAll('li').length === 1);
    expect(root.activeElement).to.equal(root.querySelector('.open'));
    expect(writes[0].pins).to.deep.equal([session.descriptor]);
    await updateConsolePreferences({ usage_unit: 'tokens' });
    expect(getConsolePreferences().usage_unit).to.equal('tokens');
    expect(writes[1]).not.to.have.property('pins');
    pins = [];
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => view.hidden);
    expect(root.querySelector('section')).not.to.exist;
    expect(writes).to.have.length(2);
  });
  for (const status of [403, 409, 503]) {
    it('does not rebase refused edits with status ' + status, async () => {
      refuse = status;
      pins = [session.descriptor];
      revision++;
      const message = await savePin(failure, true).catch((e) => e.message);
      expect(message).to.contain('Could not confirm');
      expect(writes).to.have.length(1);
      expect(readPins()).to.deep.equal([session]);
    });
  }
  it('opens a scoped Home section without changing a disclosure or unit', async () => {
    const go = sinon.stub(Router, 'go').returns(true);
    const pin = listPin('activity', {
      kind: 'run',
      filter: 'errors',
      range: '7d',
    })!;
    pins = [pin.descriptor];
    expect(await openPin(pin, new AbortController().signal)).to.be.true;
    expect(go.firstCall.args[0]).to.equal(
      '/console?filter=errors&kind=run&range=7d&section=activity'
    );
    expect(listPin('delivery', { kind: 'review', outcome_id: 'other' })).to.be
      .null;
    expect(listPin('objects', { tab: 'agents' })).to.be.null;
    expect(writes).to.be.empty;
  });
  it('round trips the structured parts of aliases through the list readers', () => {
    const alias = readCriteria(
      '?status=active&view=continue&range=last-7&q=temporary'
    );
    const { version, ...filters } = alias.filters;
    const saved = listPin('sessions', filters)!;
    const url = new URL(saved.href, location.href);
    expect(readCriteria(url.search)).to.deep.equal({
      query: '',
      filters: { ...filters, version, sort: 'live' },
    });
    const map = listPin('map', {
      window: '7d',
      view: 'table',
      idle: '0',
      kind: 'device',
    })!;
    expect(
      filtersFromUrl(new URL(map.href, location.href).search)
    ).to.deep.include({ idle: false, kind: 'device', window: '7d' });
    const original = location.href;
    try {
      history.replaceState(
        history.state,
        '',
        '?state=Needs+review&cursor=next&q=temporary'
      );
      expect(readPinOptions('map')).to.deep.equal({});
      history.replaceState(
        history.state,
        '',
        '?state=live&sort=live&cursor=next&q=temporary'
      );
      expect(readPinOptions('sessions')).to.deep.equal({
        state: 'live',
        sort: 'live',
      });
    } finally {
      history.replaceState(history.state, '', original);
    }
  });
  it('reuses the pins one page read for the next page, and renews them on focus', async () => {
    const reads = () => (window.fetch as sinon.SinonStub).callCount;
    const show = () =>
      fixture<HTMLElement>(
        html`<pin-view .view=${listPin('sessions', {})}></pin-view>`
      );
    const first = await show();
    await waitUntil(() => reads() > 0);
    await nextFrame();
    first.remove();
    const read = reads();
    const second = await show();
    await nextFrame();
    expect(reads(), 'moving between pages reads nothing').to.equal(read);
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => reads() > read);
    second.remove();
  });
  it('does not retry a unit change in a different pin scope', async () => {
    scope = 'other';
    refuse = 409;
    await updateConsolePreferences({ usage_unit: 'tokens' }).catch(
      () => undefined
    );
    expect(writes).to.have.length(1);
    expect(writes[0]).not.to.have.property('pins');
  });
  it('does not overwrite a newer local or cross-tab selection', async () => {
    const changes = await Promise.allSettled([
      savePin(session, true),
      savePin(failure, true),
    ]);
    expect(changes.map((r) => r.status)).to.deep.equal([
      'fulfilled',
      'rejected',
    ]);
    expect(writes).to.have.length(1);
    expect(readPins()).to.deep.equal([failure]);
  });
  it('revalidates before opening and invalidates only the chosen list', async () => {
    const go = sinon.stub(Router, 'go').returns(true);
    const invalidate = sinon.spy(cache, 'invalidateList');
    const signal = new AbortController().signal;
    pins = [session.descriptor];
    expect(await openPin(failure, signal)).to.be.false;
    expect(go.called).to.be.false;
    expect(await openPin(session, signal)).to.be.true;
    expect(go.calledOnceWithExactly(session.href)).to.be.true;
    expect(invalidate.calledOnceWithExactly('sessions')).to.be.true;
    scope = 'other';
    expect(await openPin(session, signal)).to.be.false;
    expect(go.calledOnce).to.be.true;
    expect(writes).to.be.empty;
  });
  it('discards late reads, failed refreshes and opens from an old membership', async () => {
    const go = sinon.stub(Router, 'go');
    let release!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    const stub = window.fetch as sinon.SinonStub;
    stub.onCall(1).returns(pending);
    const read = openPin(session, new AbortController().signal);
    const old = snapshot();
    pins = [];
    await refreshPersonalViews(new AbortController().signal);
    release(Response.json(old));
    expect(await read).to.be.false;
    expect(readPins()).to.be.empty;
    stub.resolves(Response.json({}, { status: 503 }));
    expect(await openPin(failure, new AbortController().signal)).to.be.false;
    expect(readPins()).to.be.empty;
    enter('other');
    expect(await openPin(failure, new AbortController().signal)).to.be.false;
    expect(go.called).to.be.false;
  });
});
