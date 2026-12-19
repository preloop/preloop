import { assess, type Mode, type Sample } from '../src/console-timing';

export type Attempt =
  | { status: 'measured'; sample: Sample }
  | { status: 'exception'; issues: string[]; sample?: Sample }
  | { status: 'missing'; issues: string[] }
  | { status: 'unattempted' };

/** Keep trace indices even when there is no corresponding compact sample. */
export function visitReport(
  attempts: Attempt[],
  mode: Mode,
  sections: string[]
) {
  const expected = attempts.length;
  const samples: Sample[] = [];
  const lost: { index: number; issues: string[] }[] = [];
  const common = new Set<string>();
  const visits = attempts.map((visit, index) => {
    if (visit.status === 'measured')
      return {
        index,
        status: visit.status,
        sample: samples.push(visit.sample) - 1,
      };
    const issues =
      visit.status === 'unattempted' ? ['unattempted visit'] : visit.issues;
    for (const reason of issues) common.add(reason);
    if (visit.status === 'exception' && visit.sample)
      return {
        index,
        status: visit.status,
        issues,
        sample: samples.push(visit.sample) - 1,
      };
    if (visit.status !== 'unattempted') lost.push({ index, issues });
    return { index, status: visit.status, issues };
  });

  function stream(historical: boolean) {
    // Do not fill missing raw fields, even after a JSON round trip.
    // measureFrames assigns historical missing-section diagnostics to issues.
    const values = historical
      ? samples.map((s) => ({
          ...s,
          paint: s.raw?.paint,
          feedback: s.raw?.feedback,
          content: s.raw?.content,
          sections: s.raw?.sections ?? {},
        }))
      : samples.map((s) => ({
          ...s,
          issues: s.issues.filter(
            (issue) => !/^missing (presentation|observation) for /.test(issue)
          ),
        }));
    const result = assess(values, expected, mode);
    const issues = new Set([...common, ...result.issues]);
    if (!historical)
      for (const sample of samples)
        for (const reason of sample.unverified ?? []) issues.add(reason);
    const count = (field: 'paint' | 'feedback' | 'content') =>
      values.filter((s) => Number.isFinite(s[field])).length;
    const totals = {
      paint: count('paint'),
      content: count('content'),
      feedback: count('feedback'),
      sections: Object.fromEntries(
        sections.map((name) => [
          name,
          values.filter((s) => Number.isFinite(s.sections[name])).length,
        ])
      ),
    };
    for (const name of sections)
      if (totals.sections[name] !== expected)
        issues.add('missing section ' + name);
    const complete =
      expected > 0 &&
      !common.size &&
      values.length === expected &&
      totals.paint === expected &&
      totals.content === expected &&
      (mode !== 'cold' || totals.feedback === expected) &&
      sections.every((name) => totals.sections[name] === expected) &&
      (historical || !samples.some((s) => s.unverified?.length));
    return { p95: result.p95, totals, complete, issues: [...issues] };
  }
  const verified = stream(false);
  const raw = stream(true);
  return {
    expected,
    visits,
    samples,
    lost,
    measured: visits.filter((v) => v.status === 'measured').length,
    missing: visits.filter((v) => v.status === 'missing').length,
    exceptions: visits.filter((v) => v.status === 'exception').length,
    unattempted: visits.filter((v) => v.status === 'unattempted').length,
    complete: verified.complete && raw.complete,
    p95: verified.p95,
    verified,
    raw,
    issues: [...new Set([...verified.issues, ...raw.issues])],
  };
}

export type GroupSummary = Omit<
  ReturnType<typeof visitReport>,
  'samples' | 'visits' | 'lost'
> & { group: string; mode: Mode };

/** Sum observations for reconciliation only. Percentiles stay per cell. */
export function frameReport(groups: GroupSummary[], plannedGroups: number) {
  function sum(field: (group: GroupSummary) => number) {
    return groups.reduce((n, g) => n + field(g), 0);
  }
  const full =
    new Set(groups.map((g) => g.group)).size === plannedGroups &&
    groups.length === plannedGroups &&
    groups.every((g) => g.expected === 30);
  function stream(key: 'verified' | 'raw') {
    return {
      paint: sum((g) => g[key].totals.paint),
      content: sum((g) => g[key].totals.content),
      coldFeedback: sum((g) =>
        g.mode === 'cold' ? g[key].totals.feedback : 0
      ),
      sections: sum((g) =>
        Object.values(g[key].totals.sections).reduce((a, b) => a + b, 0)
      ),
      complete: full && groups.every((g) => g[key].complete),
      failedGroups: groups.filter((g) => g[key].issues.length > 0).length,
    };
  }
  return {
    plannedGroups,
    plannedVisits: plannedGroups * 30,
    selectedGroups: groups.length,
    selectedVisits: sum((g) => g.expected),
    measured: sum((g) => g.measured),
    exceptions: sum((g) => g.exceptions),
    missing: sum((g) => g.missing),
    unattempted: sum((g) => g.unattempted),
    verified: stream('verified'),
    raw: stream('raw'),
    complete: full && groups.every((g) => g.complete),
  };
}
