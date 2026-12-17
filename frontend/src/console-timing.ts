/** Local Chromium timing. Trace fields are microseconds, results milliseconds. */
export type Mode = 'cold' | 'pointer' | 'focus';

interface Measurements {
  paint?: number;
  content?: number;
  feedback?: number;
  sections: Record<string, number>;
}

export interface Sample extends Measurements {
  raw?: Measurements;
  delay?: number;
  touchStart?: { duration: number; endFromCapture: number };
  feedbackSignal?: Observation['feedbackSignal'];
  unverified?: string[];
  coalesced?: string[];
  longest: number;
  shift: number;
  rows: number;
  issues: string[];
}

export function assess(samples: Sample[], expected: number, mode: Mode) {
  const issues = new Set(samples.flatMap((s) => s.issues));
  if (samples.length !== expected || !expected)
    issues.add('missing navigation');
  for (const s of samples) {
    if (!Number.isFinite(s.paint) || s.paint! > 100)
      issues.add('paint missing or over 100 ms');
    if (!Number.isFinite(s.content)) issues.add('missing useful content');
    if (mode === 'cold' && (!Number.isFinite(s.feedback) || s.feedback! > 50))
      issues.add('tap feedback missing or over 50 ms');
    if (s.longest > 200) issues.add('task over 200 ms');
    if (s.shift > 0) issues.add('layout shift');
    if (s.rows > 100) issues.add('more than two live pages');
  }
  const times = samples
    .flatMap((s) => (s.content === undefined ? [] : [s.content]))
    .sort((a, b) => a - b);
  const p95 = times[Math.ceil(times.length * 0.95) - 1];
  if (p95 > (mode === 'cold' ? 1000 : 400)) issues.add('useful content p95');
  return { p95, issues: [...issues] };
}

/** Both sets of measurements must independently satisfy the same gates. */
export function assessTimings(samples: Sample[], expected: number, mode: Mode) {
  const raw = assess(
    // JSON omits undefined fields. Never inherit a verified observation when
    // replaying an incomplete raw measurement.
    samples.map((s) => ({
      ...s,
      paint: s.raw?.paint,
      content: s.raw?.content,
      feedback: s.raw?.feedback,
      sections: s.raw?.sections ?? {},
    })),
    expected,
    mode
  );
  const result = assess(samples, expected, mode);
  const issues = new Set([...raw.issues, ...result.issues]);
  for (const sample of samples)
    for (const reason of sample.unverified ?? []) issues.add(reason);
  return { ...result, raw, issues: [...issues] };
}

const pipelineSteps = [
  'STEP_RECEIVE_BEGIN_FRAME',
  'STEP_SUBMIT_COMPOSITOR_FRAME',
  'STEP_RECEIVE_COMPOSITOR_FRAME',
  'STEP_DRAW_AND_SWAP',
  'STEP_SURFACE_AGGREGATION',
  'STEP_SEND_BUFFER_SWAP',
  'STEP_FINISH_BUFFER_SWAP',
] as const;

// Keep only timing metadata. Trace args can include URLs and page text.
export interface Tick {
  name: string;
  ts: number;
  ph: string;
  id?: string;
  pid: number;
  tid?: number;
  dur?: number;
  sequence?: number;
  source?: number;
  frame?: number;
  tree?: number;
  step?: (typeof pipelineSteps)[number];
  surface?: string;
  surfaces?: string[];
  display?: string;
  presented?: boolean;
  incomplete?:
    'STATE_PRESENTED_PARTIAL' | 'STATE_DROPPED' | 'STATE_NO_UPDATE_DESIRED';
}

/** Historical desktop comparison only. Never use as proof of display. */
export function rawPresentation(
  ticks: Tick[],
  label: string,
  inputDelay: number
): number | undefined {
  const start = ticks.find((t) => t.name === 'console-input');
  const mark = ticks.find((t) => t.name === label);
  if (!start || !mark || mark.ts < start.ts) return;
  const frames = ticks.filter(
    (t) => t.pid === mark.pid && t.name === 'AnimationFrame::Render'
  );
  const render = frames.find(
    (t) =>
      t.ph === 'b' &&
      t.ts <= mark.ts &&
      frames.some(
        (end) => end.id === t.id && end.ph === 'e' && end.ts >= mark.ts
      )
  );
  if (!render?.id) return;
  const shown = ticks.find(
    (t) =>
      t.pid === mark.pid &&
      t.id === render.id &&
      t.name === 'AnimationFrame::Presentation' &&
      t.ts >= mark.ts
  );
  if (shown) return (shown.ts - start.ts) / 1000 + inputDelay;
}

const submitStage = 'SubmitCompositorFrameToPresentationCompositorFrame';
const intervals = new Set([
  'AnimationFrame::Render',
  'PipelineReporter',
  'SendBeginMainFrameToCommit',
  'Commit',
  'Activation',
  submitStage,
  'InputLatency::TouchStart',
  'EventLatency',
  'GenerationToBrowserMain',
  'BrowserMainToRendererCompositor',
  'RendererCompositorQueueingDelay',
  'RendererCompositorProcessing',
  'RendererCompositorToMain',
  'RendererMainProcessing',
]);
// Diagnostic main-thread work can overlap. It never establishes frame identity.
const work = new Set([
  'EventDispatch',
  'EvaluateScript',
  'FunctionCall',
  'FireAnimationFrame',
  'UpdateLayoutTree',
  'Layout',
  'PrePaint',
  'Paint',
]);
const marks =
  /^console-(input|paint|feedback|tab-tint|content|plan|attention|usage|inventory|gateway|activity|delivery|compliance)$/;

function numberField(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : undefined;
}

// Chromium emits signed 64-bit trace IDs as JSON integers. Adjacent IDs
// often become the same JS number. Only accept the original integer.
function traceId(value: unknown): string | undefined {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value !== 0)
    return String(value);
  if (
    typeof value === 'bigint' &&
    value !== 0n &&
    BigInt.asIntN(64, value) === value
  )
    return String(value);
}

/** Project the in-memory CDP stream before any events leave the collector. */
export function projectTrace(json: string, ticks: Tick[]): boolean {
  let events: unknown;
  try {
    events = JSON.parse(json, (key, value, context?: { source?: string }) => {
      if (
        typeof value === 'number' &&
        !Number.isSafeInteger(value) &&
        (key === 'surface_frame_trace_id' ||
          key === 'display_trace_id' ||
          /^\d+$/.test(key)) &&
        context?.source &&
        /^-?\d{1,19}$/.test(context.source)
      )
        return BigInt(context.source);
      return value;
    })?.traceEvents;
  } catch {
    // A JSON parse error can quote part of the unfiltered stream.
    return false;
  }
  if (!Array.isArray(events)) return false;
  for (const event of events) {
    if (!event || typeof event !== 'object') return false;
    const tick = timingTick(event);
    if (!tick) continue;
    if (ticks.length >= 50_000) return false;
    ticks.push(tick);
  }
  return ticks.some((tick) => tick.step !== undefined);
}

/**
 * Project CDP events at collection time. Never retain args or 64-bit trace
 * numbers that JSON parsing may have silently rounded.
 */
export function timingTick(event: Record<string, unknown>): Tick | undefined {
  const { name, ph } = event;
  const ts = numberField(event.ts);
  const pid = numberField(event.pid);
  const tid = numberField(event.tid);
  if (
    typeof name !== 'string' ||
    typeof ph !== 'string' ||
    ts === undefined ||
    pid === undefined ||
    tid === undefined
  )
    return;
  const tick: Tick = { name, ph, ts, pid, tid };
  const args = event.args as Record<string, unknown> | undefined;
  if (name === 'Graphics.Pipeline' && ph === 'X') {
    const pipeline = args?.chrome_graphics_pipeline as
      Record<string, unknown> | undefined;
    const step = pipelineSteps.find((s) => s === pipeline?.step);
    const dur = numberField(event.dur);
    if (!step || dur === undefined) return;
    tick.step = step;
    tick.dur = dur;
    if (step === 'STEP_RECEIVE_BEGIN_FRAME')
      tick.sequence = numberField(pipeline?.frame_sequence);
    tick.surface = traceId(pipeline?.surface_frame_trace_id);
    tick.display = traceId(pipeline?.display_trace_id);
    const ids = pipeline?.aggregated_surface_frame_trace_ids;
    if (
      step === 'STEP_SURFACE_AGGREGATION' &&
      Array.isArray(ids) &&
      ids.length <= 64
    ) {
      const surfaces = ids.map(traceId);
      if (surfaces.every((s): s is string => !!s)) tick.surfaces = surfaces;
    }
  } else if (intervals.has(name) || name === 'AnimationFrame::Presentation') {
    if (
      name === 'AnimationFrame::Presentation'
        ? ph !== 'n'
        : ph !== 'b' && ph !== 'e'
    )
      return;
    const id =
      name === 'InputLatency::TouchStart'
        ? event.id
        : (event.id2 as { local?: unknown } | undefined)?.local;
    if (typeof id !== 'string' || !/^0x[0-9a-f]{1,16}$/i.test(id)) return;
    tick.id = id;
    if (name === 'PipelineReporter' && ph === 'b') {
      const report = args?.frame_reporter as
        Record<string, unknown> | undefined;
      tick.sequence = numberField(report?.frame_sequence);
      tick.source = numberField(report?.frame_source);
      const surface = traceId(report?.surface_frame_trace_id);
      const display = traceId(report?.display_trace_id);
      if (surface) tick.surface = surface;
      if (display) tick.display = display;
      tick.presented = report?.state === 'STATE_PRESENTED_ALL';
      // Preserve why a reporter failed the full presentation check. This
      // diagnostic never qualifies an incomplete carrier as a display.
      const state = report?.state;
      if (
        state === 'STATE_PRESENTED_PARTIAL' ||
        state === 'STATE_DROPPED' ||
        state === 'STATE_NO_UPDATE_DESIRED'
      )
        tick.incomplete = state;
    } else if (name === 'EventLatency' && ph === 'b') {
      const latency = args?.event_latency as
        Record<string, unknown> | undefined;
      if (latency?.event_type !== 'TOUCH_PRESSED') return;
      tick.surface = traceId(latency.surface_frame_trace_id);
      tick.display = traceId(latency.display_trace_id);
    } else if (name === 'AnimationFrame::Presentation') {
      const frame = args?.begin_frame_id as Record<string, unknown> | undefined;
      tick.sequence = numberField(frame?.sequence_number);
      tick.source = numberField(frame?.source_id);
    }
  } else if (name === 'ProxyMain::BeginMainFrame' && ph === 'X') {
    tick.sequence = numberField(args?.begin_frame_id);
    tick.dur = numberField(event.dur);
  } else if (work.has(name) && ph === 'X') {
    tick.dur = numberField(event.dur);
    if (tick.dur === undefined) return;
  } else if (
    (name === 'BeginMainThreadFrame' || name === 'ActivateLayerTree') &&
    ph === 'I'
  ) {
    tick.tree = numberField(args?.layerTreeId);
    tick.frame = numberField(
      name === 'BeginMainThreadFrame'
        ? (args?.data as { frameId?: unknown } | undefined)?.frameId
        : args?.frameId
    );
  } else if (
    ph !== 'I' ||
    (name !== 'Display::FrameDisplayed' && !marks.test(name))
  )
    return;
  return tick;
}

interface Span {
  begin: Tick;
  end: number;
}

// A local async ID is a track, reused across many frames. Discard overlapping
// occurrences on one track instead of guessing which end belongs to which.
function spans(ticks: Tick[]): Span[] {
  const open = new Map<
    string,
    { begin: Tick; depth: number; ambiguous: boolean }
  >();
  const result: Span[] = [];
  for (const t of ticks) {
    if (!intervals.has(t.name) || !t.id || t.tid === undefined) continue;
    const key = [t.pid, t.tid, t.name, t.id].join('/');
    const current = open.get(key);
    if (t.ph === 'b') {
      if (current) {
        current.depth++;
        current.ambiguous = true;
      } else open.set(key, { begin: t, depth: 1, ambiguous: false });
    } else if (t.ph === 'e' && current && --current.depth === 0) {
      open.delete(key);
      if (!current.ambiguous) result.push({ begin: current.begin, end: t.ts });
    }
  }
  return result;
}

function only<T>(items: T[]): T | undefined {
  return items.length === 1 ? items[0] : undefined;
}

/**
 * Cross-check an already proven submission. A later compositor frame can
 * supply the submitted surface, but both full reporters must name the same
 * display. The display instant itself has no ID and must be inside that
 * display's swap completion on the Viz thread.
 */
function confirmsDisplay(
  pipeline: Tick[],
  main: Tick,
  carrier: Tick,
  activated: number,
  submitted: number,
  shown: Tick,
  replaced?: number
): boolean {
  const { surface, display } = carrier;
  if (!main.surface || !surface || !display || display !== main.display)
    return false;
  const receivedFrame = (report: Tick): boolean => {
    const begin = only(
      pipeline.filter(
        (t) =>
          t.step === 'STEP_RECEIVE_BEGIN_FRAME' && t.surface === report.surface
      )
    );
    return (
      !!begin &&
      begin.pid === report.pid &&
      begin.tid === report.tid &&
      begin.sequence === report.sequence &&
      begin.ts <= submitted
    );
  };
  const stage = (step: Tick['step']): Tick | undefined =>
    only(
      pipeline.filter(
        (t) =>
          t.step === step &&
          (step === 'STEP_SUBMIT_COMPOSITOR_FRAME' ||
          step === 'STEP_RECEIVE_COMPOSITOR_FRAME'
            ? t.surface === surface
            : t.display === display)
      )
    );
  const send = stage('STEP_SUBMIT_COMPOSITOR_FRAME');
  const receive = stage('STEP_RECEIVE_COMPOSITOR_FRAME');
  const draw = stage('STEP_DRAW_AND_SWAP');
  const aggregate = stage('STEP_SURFACE_AGGREGATION');
  const swap = stage('STEP_SEND_BUFFER_SWAP');
  const finish = stage('STEP_FINISH_BUFFER_SWAP');
  const viz = (t: Tick | undefined): t is Tick =>
    !!t && t.pid === shown.pid && t.tid === shown.tid;
  const contains = (t: Tick, ts: number): boolean =>
    t.dur !== undefined && t.ts <= ts && ts <= t.ts + t.dur;
  return (
    receivedFrame(main) &&
    (carrier === main || receivedFrame(carrier)) &&
    !!send &&
    send.pid === carrier.pid &&
    send.tid === carrier.tid &&
    viz(receive) &&
    viz(draw) &&
    viz(aggregate) &&
    viz(swap) &&
    viz(finish) &&
    aggregate.surfaces?.filter((s) => s === surface).length === 1 &&
    // The reporter and the GPU submit spans can start in either order.
    // Require overlap between activation and receipt for this exact ID.
    send.dur !== undefined &&
    send.ts >= activated &&
    (replaced === undefined || send.ts < replaced) &&
    send.ts <= receive.ts &&
    send.ts + send.dur >= submitted &&
    submitted <= receive.ts &&
    receive.ts <= draw.ts &&
    contains(draw, aggregate.ts) &&
    aggregate.ts <= swap.ts &&
    contains(draw, swap.ts) &&
    swap.ts <= finish.ts &&
    contains(finish, shown.ts)
  );
}

export type FrameMatch =
  { time: number; coalesced?: boolean } | { unverified: string };

/** Pair the trace once per visit, independently of the raw gate. */
export function frameTimeline(
  ticks: Tick[],
  inputDelay: number
): {
  match: (label: string) => FrameMatch;
  touchStart?: Sample['touchStart'];
} {
  const sorted = [...ticks].sort((a, b) => a.ts - b.ts);
  const pipeline = sorted.filter((t) => t.name === 'Graphics.Pipeline');
  const input = only(sorted.filter((t) => t.name === 'console-input'));
  const paired = spans(sorted);
  const touch =
    input &&
    only(
      paired.filter(
        ({ begin, end }) =>
          begin.name === 'InputLatency::TouchStart' &&
          begin.ts <= input.ts &&
          end >= input.ts
      )
    );
  // Browser touch latency has a separate origin and may finish before display.
  const touchStart = touch &&
    input && {
      duration: (touch.end - touch.begin.ts) / 1000,
      endFromCapture: (touch.end - input.ts) / 1000,
    };

  function stage(report: Span, name: string): Span | undefined {
    return only(
      paired.filter(
        ({ begin, end }) =>
          begin.name === name &&
          begin.pid === report.begin.pid &&
          begin.tid === report.begin.tid &&
          begin.id === report.begin.id &&
          begin.ts >= report.begin.ts &&
          end <= report.end
      )
    );
  }

  function match(label: string): FrameMatch {
    const mark = only(sorted.filter((t) => t.name === label));
    if (
      !input ||
      !mark ||
      mark.ts < input.ts ||
      !Number.isFinite(inputDelay) ||
      inputDelay < 0
    )
      return { unverified: 'input or mark' };
    if (
      mark.pid !== input.pid ||
      mark.tid === undefined ||
      mark.tid !== input.tid
    )
      return { unverified: 'renderer thread' };
    const renderer = (t: Tick): boolean =>
      t.pid === mark.pid && t.tid === mark.tid;
    const render = only(
      paired.filter(
        ({ begin, end }) =>
          renderer(begin) &&
          begin.name === 'AnimationFrame::Render' &&
          begin.ts <= mark.ts &&
          end >= mark.ts
      )
    );
    if (!render) return { unverified: 'render occurrence' };

    // The main-thread slice supplies the BeginFrame sequence. The layer tree
    // and source frame number independently tie this update to activation.
    const main = only(
      sorted.filter(
        (t) =>
          renderer(t) &&
          t.name === 'ProxyMain::BeginMainFrame' &&
          t.ts <= render.begin.ts &&
          t.dur !== undefined &&
          t.ts + t.dur >= render.end
      )
    );
    if (!main?.sequence) return { unverified: 'main frame' };
    const layer = only(
      sorted.filter(
        (t) =>
          renderer(t) &&
          t.name === 'BeginMainThreadFrame' &&
          t.ts >= main.ts &&
          t.ts <= render.begin.ts
      )
    );
    if (layer?.tree === undefined || layer.frame === undefined)
      return { unverified: 'layer tree' };
    // Chromium can fork a compositor-only reporter with the very same
    // BeginFrame identity. Only the main reporter contains the send interval.
    const report = only(
      paired.filter(({ begin, end }) => {
        if (
          begin.name !== 'PipelineReporter' ||
          begin.pid !== mark.pid ||
          begin.sequence !== main.sequence ||
          begin.ts > render.begin.ts ||
          end < render.end
        )
          return false;
        const sent = stage({ begin, end }, 'SendBeginMainFrameToCommit');
        return (
          sent && sent.begin.ts <= render.begin.ts && sent.end >= render.end
        );
      })
    );
    if (!report?.begin.source) return { unverified: 'frame reporter' };
    const sent = stage(report, 'SendBeginMainFrameToCommit');
    const commit = stage(report, 'Commit');
    // A render can end at the send stage while a compositor-only fork with
    // the same sequence submits the previous tree. Neither that display nor
    // an animation callback with zero frame identity proves the marked update.
    if (!commit && sent?.end === report.end)
      return { unverified: 'render without commit' };
    if (!report.begin.presented)
      return { unverified: 'dropped, partial or coalesced frame' };
    if (!sent || !commit || sent.end !== commit.begin.ts)
      return { unverified: 'commit' };
    const activation = stage(report, 'Activation');
    if (!activation || activation.begin.ts < commit.end)
      return { unverified: 'activation' };
    const submission = stage(report, submitStage);
    if (
      !submission ||
      submission.begin.ts < activation.end ||
      submission.end !== report.end
    )
      return { unverified: 'submission' };

    // The activated tree must still be the one being submitted.
    const [active, replacement] = sorted.filter(
      (t) =>
        t.name === 'ActivateLayerTree' &&
        t.pid === mark.pid &&
        t.tid === report.begin.tid &&
        t.tree === layer.tree &&
        t.ts >= activation.begin.ts
    );
    if (
      !active ||
      active.ts > activation.end ||
      active.frame !== layer.frame ||
      (replacement && replacement.ts <= submission.begin.ts)
    )
      return { unverified: 'activation' };

    const callbacks = sorted.filter(
      (t) =>
        renderer(t) &&
        t.name === 'AnimationFrame::Presentation' &&
        t.id === render.begin.id &&
        t.ts === submission.end
    );
    const sequence = callbacks[0]?.sequence;
    const shown = only(
      sorted.filter(
        (t) => t.name === 'Display::FrameDisplayed' && t.ts === submission.end
      )
    );
    if (
      !sequence ||
      callbacks.some(
        (t) => t.source !== report.begin.source || t.sequence !== sequence
      ) ||
      !shown
    )
      return { unverified: 'display' };
    const confirm = (carrier: Tick): FrameMatch => {
      // Older sanitized captures have no Viz records or trace IDs. Keep
      // their original verdicts for comparison. New captures require both.
      if (
        (pipeline.length || report.begin.surface || report.begin.display) &&
        !confirmsDisplay(
          pipeline,
          report.begin,
          carrier,
          activation.end,
          submission.begin.ts,
          shown,
          replacement?.ts
        )
      )
        return { unverified: 'Viz submission' };
      const time = (submission.end - input.ts) / 1000 + inputDelay;
      return carrier === report.begin ? { time } : { time, coalesced: true };
    };
    if (sequence === main.sequence) return confirm(report.begin);

    // Multiple callbacks can name the later compositor frame that carried
    // this update. Require the exact same submission interval on both tracks.
    const carrier = only(
      paired.filter((other) => {
        const t = other.begin;
        if (
          t.name !== 'PipelineReporter' ||
          t.pid !== mark.pid ||
          t.tid !== report.begin.tid ||
          t.id === report.begin.id ||
          !t.presented ||
          t.source !== report.begin.source ||
          t.sequence !== sequence ||
          t.ts <= report.begin.ts ||
          other.end !== submission.end
        )
          return false;
        const shared = stage(other, submitStage);
        return (
          shared?.begin.ts === submission.begin.ts &&
          shared.end === submission.end
        );
      })
    );
    if (!carrier || sequence < main.sequence)
      return { unverified: 'shared submission' };
    return confirm(carrier.begin);
  }
  return { match, touchStart };
}

/** Single-mark lookup for offline replays without a full navigation sample. */
export function presentation(
  ticks: Tick[],
  label: string,
  inputDelay: number
): number | undefined {
  const result = frameTimeline(ticks, inputDelay).match(label);
  if ('time' in result) return result.time;
}

export interface Destination {
  leaf: string;
  useful: string;
  list?: string;
  sections?: Record<string, string>;
  sectionHosts?: Record<string, string>;
  inline?: boolean;
}

export interface Observation {
  delay: number;
  tab?: boolean;
  feedbackSignal?: 'drawer' | 'pending tint' | 'style' | 'expanded' | 'state';
  shift: number;
  longest: number;
  rows: number;
  issues: string[];
  ready: boolean;
  returning?: boolean;
}

/** Expected sections come from the scoped journey, never from successful marks. */
export function measureFrames(
  ticks: Tick[],
  state: Observation,
  mode: Mode,
  sections: string[],
  incomplete = false
): Sample {
  const { match, touchStart } = frameTimeline(ticks, state.delay);
  const unverified: string[] = [];
  const coalesced: string[] = [];
  const issues = [...state.issues];
  const raw: Measurements = { sections: {} };
  const verified: Measurements = { sections: {} };
  const read = (name: string, required = true): number | undefined => {
    const label = name === 'feedback' && state.tab ? 'tab-tint' : name;
    const result = incomplete
      ? { unverified: 'incomplete trace' }
      : match('console-' + label);
    if ('time' in result) {
      if (result.coalesced) coalesced.push(name);
      return result.time;
    }
    if (required)
      unverified.push('unverified ' + label + ': ' + result.unverified);
  };
  for (const name of ['paint', 'content', 'feedback'] as const) {
    raw[name] = rawPresentation(ticks, 'console-' + name, state.delay);
    verified[name] = read(name, name !== 'feedback' || mode === 'cold');
  }
  for (const name of sections) {
    const original = rawPresentation(ticks, 'console-' + name, state.delay);
    if (original !== undefined) raw.sections[name] = original;
    else if (ticks.some((t) => t.name === 'console-' + name))
      issues.push('missing presentation for ' + name);
    else issues.push('missing observation for ' + name);
    const time = read(name);
    if (time !== undefined) verified.sections[name] = time;
  }
  if (mode === 'cold' && !touchStart) unverified.push('unverified TouchStart');
  return {
    ...verified,
    raw,
    delay: state.delay,
    touchStart,
    feedbackSignal: state.feedbackSignal,
    unverified,
    coalesced,
    issues,
    longest: state.longest,
    shift: state.shift,
    rows: state.rows,
  };
}

declare global {
  interface Window {
    consoleObservation: Observation;
    finishConsoleObservation: () => void;
  }
}

/** Serialized into Chromium before the real input, with no app imports. */
export function observe({
  target,
  destination,
  keyboard,
}: {
  target: Element;
  destination: Destination;
  keyboard: boolean;
}) {
  const shell =
    target.closest('console-shell') ??
    document
      .querySelector('lit-app')
      ?.shadowRoot?.querySelector('console-shell') ??
    document.querySelector('console-shell');
  if (!shell) throw Error('missing shell');
  const navigation = () =>
    Array.from(
      shell.shadowRoot
        ?.querySelector('console-navigation')
        ?.shadowRoot?.querySelectorAll<HTMLAnchorElement>(
          '.static nav a[data-entry]'
        ) ??
        shell.shadowRoot?.querySelectorAll<HTMLAnchorElement>('nav a[href]') ??
        [],
      (link) => link.pathname
    );
  const before = navigation();
  const state: Observation = (window.consoleObservation = {
    delay: 0,
    shift: 0,
    longest: 0,
    rows: 0,
    issues: [],
    ready: false,
  });
  const visible = (el: Element) => {
    const rect = el.getBoundingClientRect();
    return (
      rect.width > 0 &&
      rect.height > 0 &&
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < innerHeight &&
      rect.left < innerWidth &&
      el.checkVisibility({ opacityProperty: true, visibilityProperty: true })
    );
  };
  // Descend only into known rendering components, avoiding a walk through
  // thousands of icons and controls on each frame of an unbounded legacy list.
  function find(root: Element, selector: string): Element[] {
    const scope = root.shadowRoot ?? root;
    const matches = Array.from(scope.querySelectorAll(selector));
    for (const child of scope.querySelectorAll(
      'view-header,data-table,tools-editor-component,preloop-session-observer,session-list-panel,console-skeleton,tool-list-item,console-route-skeleton,console-windowed-list,agent-inventory,connections-view,ci-directory,server-inventory,server-tool-rows,tool-directory-list,inspect-tool,tool-sets-panel,tool-set-directory,sessions-collection,session-table,work-case,inbox-needs-you,briefing-sections,console-runs-page,flow-windowed-list,console-flow-groups,plan-rows,plan-card,outcome-rail,member-home,dashboard-view,budget-policy-editor,budgets-view'
    )) {
      if (child.shadowRoot) matches.push(...find(child, selector));
    }
    return matches;
  }
  // Check clipping and busy ancestors across component and slot boundaries.
  // A positive rectangle alone can still be outside a nested scrollport.
  function presented(el: Element): boolean {
    if (
      !visible(el) ||
      !el.textContent?.trim() ||
      /^(loading[. …]*|—)$/i.test(el.textContent.trim()) ||
      el.querySelector(
        'sl-skeleton,sl-spinner,[data-skeleton],[aria-busy=true]'
      )
    )
      return false;
    let { top, bottom, left, right } = el.getBoundingClientRect();
    let node: Element | null = el;
    while (node) {
      if (
        node.matches(
          '[aria-busy=true],[inert],[hidden],[aria-hidden=true],[data-skeleton],sl-skeleton,.skeleton,.placeholder'
        )
      )
        return false;
      const style = getComputedStyle(node);
      if (style.overflowX !== 'visible' || style.overflowY !== 'visible') {
        const box = node.getBoundingClientRect();
        if (style.overflowX !== 'visible') {
          left = Math.max(left, box.left);
          right = Math.min(right, box.right);
        }
        if (style.overflowY !== 'visible') {
          top = Math.max(top, box.top);
          bottom = Math.min(bottom, box.bottom);
        }
      }
      const root = node.getRootNode();
      node =
        node.assignedSlot ??
        node.parentElement ??
        (root instanceof ShadowRoot ? root.host : null);
    }
    return (
      Math.max(0, top) < Math.min(innerHeight, bottom) &&
      Math.max(0, left) < Math.min(innerWidth, right)
    );
  }
  const marked = new Set<string>();
  function mark(name: string) {
    if (marked.has(name)) return;
    performance.mark('console-' + name);
    marked.add(name);
  }
  let raf = 0;
  let start = Infinity;
  function collect(entries: PerformanceEntry[]) {
    for (const entry of entries) {
      if (entry.startTime < start) continue;
      if (entry.entryType === 'longtask')
        state.longest = Math.max(state.longest, entry.duration);
      // Include recent-input shifts as these are exactly the fills being tested.
      if (entry.entryType === 'layout-shift' && !state.returning)
        state.shift += (entry as PerformanceEntry & { value: number }).value;
    }
  }
  const observer = new PerformanceObserver((list) =>
    collect(list.getEntries())
  );
  for (const type of ['longtask', 'layout-shift']) {
    if (!PerformanceObserver.supportedEntryTypes.includes(type))
      throw Error('missing ' + type);
    observer.observe({ type });
  }
  const pressed = (element: Element) => {
    const css = getComputedStyle(element);
    return [
      css.color,
      css.backgroundColor,
      css.boxShadow,
      css.transform,
      css.opacity,
    ].join();
  };
  // Activating a link in the phone drawer removes the entire panel. The
  // disappearance of the visible panel is feedback even without a pressed frame.
  const panel = target.closest('[data-console-panel]');
  const drawer = panel && visible(panel) ? panel : null;
  const initial = pressed(target);
  const root = target.getRootNode();
  state.tab =
    root instanceof ShadowRoot &&
    root.host.matches('view-header') &&
    target.matches('nav.tabs a');
  const background = getComputedStyle(target).backgroundColor;
  const expanded = target.getAttribute('aria-expanded');
  function frame() {
    raf = requestAnimationFrame(frame);
    if (state.returning) return;
    if (!marked.has('feedback') && drawer && !drawer.isConnected) {
      state.feedbackSignal = 'drawer';
      mark('feedback');
    }
    if (
      (!marked.has('feedback') || (state.tab && !marked.has('tab-tint'))) &&
      visible(target)
    ) {
      // Keep the original observation for comparison. Hover and native
      // :active alone cannot establish that the persistent tab tint appeared.
      const tint =
        state.tab &&
        target.matches('.pending') &&
        getComputedStyle(target).backgroundColor !== background;
      if (!marked.has('feedback')) {
        if (tint) state.feedbackSignal = 'pending tint';
        else if (pressed(target) !== initial) state.feedbackSignal = 'style';
        else if (target.getAttribute('aria-expanded') !== expanded)
          state.feedbackSignal = 'expanded';
        else if (
          target.matches(
            '[aria-busy=true],[aria-pressed=true],[aria-current=page],.pending'
          )
        )
          state.feedbackSignal = 'state';
        if (state.feedbackSignal) mark('feedback');
      }
      if (tint) mark('tab-tint');
    }
    const leaf = shell!.querySelector(destination.leaf);
    // The router fills the light-DOM outlet while importing a page. The
    // shell's identity gate uses the same shape in its own shadow root.
    const skeleton =
      shell!.querySelector(':scope > console-route-skeleton') ??
      shell!.shadowRoot?.querySelector(
        'console-skeleton,console-route-skeleton,[data-route-skeleton]'
      );
    if (!leaf && !skeleton) return;
    if (
      !marked.has('paint') &&
      skeleton &&
      visible(skeleton) &&
      find(skeleton, 'h1,[data-skeleton-heading]').some(visible) &&
      find(skeleton, '[data-skeleton-row],.skeleton-row').some(visible) &&
      (!destination.list ||
        find(skeleton, '[data-skeleton-count],.skeleton-count').some(visible))
    )
      mark('paint');
    if (!leaf) return;
    const fact =
      !state.ready &&
      find(leaf, destination.useful).some(
        (el) =>
          (destination.sections ? presented(el) : visible(el)) &&
          !el.closest('[aria-busy=true], [inert], [data-skeleton]') &&
          Boolean(el.textContent?.trim() || el.shadowRoot?.textContent?.trim())
      );
    const title =
      !state.ready &&
      find(leaf, 'h1,[role=heading]').some(
        (el) => visible(el) && el.textContent?.trim()
      );
    if (
      title &&
      !destination.inline &&
      !marked.has('paint') &&
      find(
        leaf,
        '.tools-placeholder sl-skeleton,.session-list-preview .session-preview-row,[data-skeleton-row]'
      ).some(visible) &&
      (find(leaf, '[slot="count"],.tool-count,[data-skeleton-count]').some(
        visible
      ) ||
        (!destination.list &&
          find(leaf, '[data-skeleton-facts]').some(visible)))
    )
      mark('paint');
    if (fact && (title || destination.inline)) {
      mark('paint');
      mark('content');
      state.ready = true;
    }

    for (const [name, selector] of Object.entries(destination.sections ?? {})) {
      if (marked.has(name)) continue;
      const host = destination.sectionHosts?.[name];
      const roots = host ? find(leaf, host) : [leaf];
      if (
        roots.some((root) =>
          find(root, selector).some((el) => {
            if (!presented(el)) return false;
            if (name === 'plan' && destination.leaf === 'briefing-view') {
              const plan = el.closest('section[aria-label="Your plan"]');
              return (
                !!plan?.querySelector(
                  'a[href="/console/plan"],a[href^="/console/plan#"]'
                ) &&
                !plan.querySelector(
                  'sl-skeleton,sl-spinner,[data-skeleton],[aria-busy=true]'
                ) &&
                /\d+ verified/.test(el.textContent ?? '')
              );
            }
            return true;
          })
        )
      )
        mark(name);
    }
    if (destination.list)
      state.rows = Math.max(state.rows, find(leaf, destination.list).length);
  }
  document.addEventListener(
    keyboard ? 'keydown' : 'pointerdown',
    (event) => {
      start = event.timeStamp;
      state.delay = performance.mark('console-input').startTime - start;
      raf = requestAnimationFrame(frame);
    },
    { once: true, capture: true }
  );
  window.finishConsoleObservation = () => {
    cancelAnimationFrame(raf);
    collect(observer.takeRecords());
    observer.disconnect();
    if (!shell.isConnected) state.issues.push('remounted shell');
    const after = navigation();
    // Newly revealed entries can appear between existing destinations.
    const retained = before.filter((path) => after.includes(path));
    if (
      retained.join() !== after.filter((path) => before.includes(path)).join()
    )
      state.issues.push('existing navigation reordered');
    if (!marked.has('content')) state.issues.push('missing first visible fact');
  };
}

/** The flows API returns a count header with an empty body at limit zero. */
export function readSize(resource: string, url: URL, total?: string): string {
  const size =
    url.searchParams.get('limit') ??
    url.searchParams.get('page_size') ??
    'unbounded';
  if (
    /^flows(\/summary)?$/.test(resource) &&
    size === '0' &&
    total &&
    /^\d+$/.test(total)
  )
    return 'count';
  return size;
}
