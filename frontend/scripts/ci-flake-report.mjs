import { appendFileSync } from 'node:fs';

/** Report a test whose first attempt failed and whose retry passed. */
export function reportFlake(testName) {
  const name = testName.replace(/[\r\n]+/g, ' ');
  console.log(`::warning::Passed on retry: ${name.replaceAll('%', '%25')}`);
  const summary = process.env.GITHUB_STEP_SUMMARY;
  if (summary) {
    appendFileSync(summary, `- Passed on retry: ${name}\n`, 'utf8');
  }
}
