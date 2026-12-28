import { expect } from '@open-wc/testing';
import { routeChoiceLabel, routesCollide } from './approval-route-choice';

const route = (id: string, extra: Record<string, unknown> = {}) => ({
  id: `${id}-0000-4000-8000-000000000000`,
  name: 'Payments',
  approval_type: 'standard',
  timeout_seconds: 600,
  ...extra,
});

describe('approval route choice', () => {
  it('keeps a name that is the only one of its kind', () => {
    const routes = [route('aaaaaaaa'), route('bbbbbbbb', { name: 'Access' })];
    expect(routesCollide(routes)).to.equal(false);
    expect(routeChoiceLabel(routes[0], routes)).to.equal('Payments');
  });

  it('tells routes with one name apart by who, where and how long', () => {
    const routes = [route('aaaaaaaa'), route('bbbbbbbb')];
    const facts = new Map(
      routes.map((r, i) => [
        r.id,
        {
          id: r.id,
          reviewers: 'Jane Doe',
          channel: i ? 'Inbox and Webhook' : 'Inbox',
          unanswered: 'Refuse',
          timeout: i ? 3600 : 600,
        },
      ])
    );
    expect(routesCollide(routes)).to.equal(true);
    expect(routes.map((r) => routeChoiceLabel(r, routes, facts))).to.deep.equal(
      [
        'Payments · Jane Doe · Inbox · Refuse after 10 min',
        'Payments · Jane Doe · Inbox and Webhook · Refuse after 1 h',
      ]
    );
  });

  it('treats names that differ only in capitals as one name', () => {
    const routes = [
      route('aaaaaaaa'),
      route('bbbbbbbb', { name: 'payments', timeout_seconds: 60 }),
    ];
    expect(routesCollide(routes)).to.equal(true);
    expect(routes.map((r) => routeChoiceLabel(r, routes))).to.deep.equal([
      'Payments · The console · Refuse after 10 min',
      'payments · The console · Refuse after 1 min',
    ]);
  });

  it('uses what the route itself says, and an id when nothing differs', () => {
    const routes = [
      route('aaaaaaaa', { notification_channels: ['email'] }),
      route('bbbbbbbb'),
      route('cccccccc'),
    ];
    expect(routes.map((r) => routeChoiceLabel(r, routes))).to.deep.equal([
      'Payments · The console and email · Refuse after 10 min',
      'Payments · The console · Refuse after 10 min · bbbbbbbb',
      'Payments · The console · Refuse after 10 min · cccccccc',
    ]);
  });
});
