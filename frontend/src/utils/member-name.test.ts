import { expect } from '@open-wc/testing';
import { memberName, ownerName } from './member-name';

describe('member labels', () => {
  it('keeps the account-wide distinction on a single row', () => {
    const display = 'Example Member (second@example.com)';
    expect(
      memberName({ display_name: display, full_name: 'Example Member' })
    ).to.equal(display);
  });
  it('ignores generated aliases on older responses', () => {
    for (const prefix of ['member-', 'sso-']) {
      const username = prefix + 'a'.repeat(32);
      expect(memberName({ username, email: 'member@example.com' })).to.equal(
        'member@example.com'
      );
      expect(memberName({ username })).to.equal('');
    }
    expect(memberName({ username: 'member-support' })).to.equal(
      'member-support'
    );
    expect(memberName({ full_name: 'Jane Doe', username: 'jane' })).to.equal(
      'Jane Doe'
    );
  });
  it('names an owner without the generated username', () => {
    const owner_username = 'member-' + 'a'.repeat(32);
    expect(
      ownerName({ owner_username, owner_display_name: 'Jane Doe' })
    ).to.equal('Jane Doe');
    expect(
      ownerName({ owner_username, owner_email: 'jane@example.com' })
    ).to.equal('jane@example.com');
    expect(ownerName({ owner_username })).to.equal('');
  });
});
