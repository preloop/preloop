import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { ApiError, createUser } from '../api';
import { PlanLimitError, readInviteOption } from './invite-access';
import { memberLimitMessage } from './plan-limit';

const seat = (plan_id: string | null, max_users: number | null) => ({
  code: 'seat_limit_reached',
  plan_id,
  max_users,
  active_users: max_users,
  upgrade_plan_id: 'pro',
});

describe('plan member limit', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'inert'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  for (const [plan, limit, message] of [
    [
      'free',
      1,
      'The Free plan includes 1 person, and that place is taken. The Team plan includes more.',
    ],
    [
      'pro',
      1,
      'The Pro plan includes 1 person, and that place is taken. The Team plan includes more.',
    ],
    [
      'team',
      5,
      'The Team plan includes 5 people, and all places are taken. The Business plan includes more.',
    ],
    [
      'enterprise',
      100,
      'The Enterprise plan includes 100 people, and all places are taken.',
    ],
    [null, null, 'Your plan has no place left for another member.'],
  ] as const)
    it(`names a plan that lifts the limit of ${plan ?? 'an unknown plan'}`, () => {
      expect(memberLimitMessage(seat(plan, limit))).to.equal(message);
    });

  it('leaves other refusals to their own message', () => {
    for (const detail of [
      null,
      'Forbidden',
      { code: 'upgrade_required', feature: 'sso' },
      { code: 'capacity_unavailable' },
    ])
      expect(memberLimitMessage(detail)).to.equal(undefined);
  });

  it('says so instead of raw JSON when a member account is refused', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json({ detail: seat('free', 1) }, { status: 402 })
      );
    const refused = await createUser({
      username: 'jane',
      email: 'jane@example.com',
      password: 'synthetic',
    }).catch((error: unknown) => error);
    expect(refused).to.be.instanceOf(ApiError);
    expect((refused as ApiError).status).to.equal(402);
    expect((refused as Error).message).to.include(
      'Free plan includes 1 person'
    );
    expect((refused as Error).message).not.to.include('{');
  });

  it('does not blame roles when the plan has none', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json(
          { detail: { code: 'upgrade_required', feature: 'rbac' } },
          { status: 402 }
        )
      );
    const refused = await readInviteOption('/roles').catch(
      (error: unknown) => error
    );
    expect(refused).to.be.instanceOf(PlanLimitError);
    expect((refused as Error).message).to.include('Team plan');
  });
});
