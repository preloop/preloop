import { expect } from '@open-wc/testing';
import {
  LIMIT_FIELDS,
  limitAdvice,
  limitAmount,
  suggestedLimit,
  type RunLimit,
  type RunLimitSetting,
} from './run-limit';

const limit = (setting: RunLimitSetting, allowed: number): RunLimit => ({
  key: 'limit',
  label: 'Limit',
  setting,
  allowed,
  instance_default: false,
});

describe('a limit that stopped a run', () => {
  it('suggests twice as much, inside what the field takes', () => {
    expect(suggestedLimit(limit('max_iterations', 40), null)).to.equal(80);
    expect(suggestedLimit(limit('timeout_seconds', 50_000), null)).to.equal(
      86_400
    );
    // The server takes any amount above zero, the form whole cents.
    expect(suggestedLimit(limit('max_budget', 0.004), null)).to.equal(0.01);
    expect(suggestedLimit(limit('max_budget', 0.0153), null)).to.equal(0.04);
    expect(suggestedLimit(limit('max_budget', 1.1), null)).to.equal(2.2);
  });

  it('suggests nothing for a limit that is as high as it can be', () => {
    for (const setting of Object.keys(LIMIT_FIELDS) as RunLimitSetting[]) {
      const top = limit(setting, LIMIT_FIELDS[setting].max);
      expect(suggestedLimit(top, null), setting).to.equal(null);
      expect(limitAdvice(top), setting).to.contain('cannot be set higher');
    }
  });

  it('keeps the current value when it is already higher', () => {
    expect(suggestedLimit(limit('max_iterations', 40), 200)).to.equal(200);
  });

  it('never writes a small amount as nothing', () => {
    expect(limitAmount('max_budget', 0.004)).to.equal('$0.004');
    expect(limitAmount('max_budget', 5)).to.equal('$5');
    expect(limitAmount('max_budget', 2.5)).to.equal('$2.5');
  });
});
