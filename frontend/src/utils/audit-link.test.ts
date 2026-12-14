import { expect } from '@open-wc/testing';
import { auditHref } from './audit-link';

describe('Audit links', () => {
  const since = '2026-10-05T07:00:00Z';
  const until = '2026-10-12T07:00:00Z';

  it('omits malformed identifiers, injected filters and incomplete windows', () => {
    expect(
      auditHref({
        event: 'id&tool=example',
        eventType: 'login&user_id=x',
        userId: 'member@example.com',
        since,
      })
    ).to.equal('/console/audit');
    expect(auditHref({ since: until, until: since })).to.equal(
      '/console/audit'
    );
    expect(auditHref({ since: '2026-02-30T00:00:00Z', until })).to.equal(
      '/console/audit'
    );
  });

  it('keeps live events outside the snapshot reachable', () => {
    expect(
      auditHref({ event: 'new-event', since, until, occurredAt: until })
    ).to.equal('/console/audit?event=new-event');
  });
});
