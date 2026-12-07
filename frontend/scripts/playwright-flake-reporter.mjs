import { reportFlake } from './ci-flake-report.mjs';

export default class FlakeReporter {
  onEnd() {
    for (const test of this.suite.allTests()) {
      if (test.outcome() === 'flaky') {
        reportFlake(test.titlePath().join(' > '));
      }
    }
  }

  onBegin(_config, suite) {
    this.suite = suite;
  }
}
