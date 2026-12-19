import { expect } from '@open-wc/testing';
import {
  readSize,
  assess,
  rawPresentation,
  presentation,
  assessTimings,
  frameTimeline,
  measureFrames,
  timingTick,
  projectTrace,
  type FrameMatch,
  type Sample,
  type Tick,
} from './console-timing';

const exact: Sample = {
  paint: 100,
  feedback: 50,
  content: 400,
  longest: 200,
  rows: 100,
  shift: 0,
  sections: {},
  issues: [],
};

describe('local console timing gates', () => {
  it('recognizes a separate Flows count without masking a missing total or an oversized page', () => {
    const count = new URL('https://example.com/flows?limit=0');
    expect(readSize('flows', count, '500')).to.equal('count');
    expect(readSize('flows/summary', count, '0')).to.equal('count');
    expect(readSize('flows', count)).to.equal('0');
    expect(readSize('flows', count, 'unknown')).to.equal('0');
    expect(readSize('other', count, '500')).to.equal('0');
    count.searchParams.set('limit', '100');
    expect(readSize('flows/summary', count, '500')).to.equal('100');
  });

  it('uses nearest rank on useful content, with different cold and warm budgets', () => {
    const group = Array.from({ length: 30 }, () => ({ ...exact }));
    group[0].content = 1001;
    expect(assess(group, 30, 'focus')).to.deep.equal({ p95: 400, issues: [] });
    group[29].content = 1000;
    expect(assess(group, 30, 'pointer').issues).to.include(
      'useful content p95'
    );
    expect(assess(group, 30, 'cold')).to.deep.equal({ p95: 1000, issues: [] });
    group[29].content++;
    expect(assess(group, 30, 'cold').issues).to.include('useful content p95');
  });

  it('rejects a single miss of any maximum and a partial run', () => {
    for (const bad of [
      { paint: 101 },
      { feedback: 51 },
      { longest: 201 },
      { shift: 0.001 },
      { rows: 101 },
      { content: undefined },
      { paint: undefined },
      { feedback: undefined },
      { issues: ['missing independent count'] },
    ]) {
      const samples = [...Array<Sample>(29).fill(exact), { ...exact, ...bad }];
      expect(assess(samples, 30, 'cold').issues).not.to.be.empty;
    }
    expect(assess([exact], 30, 'cold').issues).to.include('missing navigation');
  });

  it('does not fill missing raw observations from verified times after JSON replay', () => {
    const saved = JSON.parse(
      JSON.stringify({
        ...exact,
        raw: { paint: undefined, feedback: undefined, sections: {} },
      })
    );
    expect(assessTimings([saved], 1, 'cold').raw.issues).to.include.members([
      'paint missing or over 100 ms',
      'tap feedback missing or over 50 ms',
      'missing useful content',
    ]);
  });

  it('requires the marked render to be presented by the same renderer', () => {
    const ticks: Tick[] = [
      { name: 'console-input', ts: 1000, ph: 'I', pid: 1 },
      { name: 'AnimationFrame::Render', ts: 1500, ph: 'b', id: '2', pid: 1 },
      { name: 'console-paint', ts: 2000, ph: 'I', pid: 1 },
      { name: 'AnimationFrame::Render', ts: 2500, ph: 'e', id: '2', pid: 1 },
      {
        name: 'AnimationFrame::Presentation',
        ts: 3000,
        ph: 'n',
        id: '1',
        pid: 1,
      },
      {
        name: 'AnimationFrame::Presentation',
        ts: 4000,
        ph: 'n',
        id: '2',
        pid: 2,
      },
    ];
    expect(rawPresentation(ticks, 'console-paint', 3)).to.equal(undefined);
    ticks.push({
      name: 'AnimationFrame::Presentation',
      ts: 5000,
      ph: 'n',
      id: '2',
      pid: 1,
    });
    expect(rawPresentation(ticks, 'console-paint', 3)).to.equal(7);
    expect(rawPresentation(ticks, 'console-content', 3)).to.equal(undefined);
    expect(presentation(ticks, 'console-paint', 3)).to.equal(undefined);
  });
});

describe('Chromium presentation identity', () => {
  const submit = 'SubmitCompositorFrameToPresentationCompositorFrame';
  const label = 'console-feedback';
  const observed = { ...exact, ready: true, delay: 31.5 };
  function tick(name: string, ts: number, extra: Partial<Tick> = {}): Tick {
    return { name, ts, pid: 1, tid: 2, ph: 'I', ...extra };
  }
  function span(
    name: string,
    start: number,
    end: number,
    extra: Partial<Tick> = {}
  ): Tick[] {
    const track = { tid: 3, id: '0x1', ...extra };
    return [
      tick(name, start, { ...track, ph: 'b' }),
      tick(name, end, { ...track, ph: 'e' }),
    ];
  }
  const renderer = { tid: 2, id: '0xe' };
  const frame = { sequence: 7, source: 10 };
  const layer = { tree: 1, frame: 6 };
  function display(at: number, sequence = frame.sequence): Tick[] {
    return [
      tick('AnimationFrame::Presentation', at, {
        ...renderer,
        ...frame,
        sequence,
        ph: 'n',
      }),
      tick('Display::FrameDisplayed', at, { pid: 4, tid: 5 }),
    ];
  }
  function trace(): Tick[] {
    return [
      ...span('InputLatency::TouchStart', 1000, 68694, {
        pid: 7,
        tid: 8,
        id: '0x4',
      }),
      tick('console-input', 32500),
      ...span('PipelineReporter', 45000, 69789, { ...frame, presented: true }),
      ...span('SendBeginMainFrameToCommit', 46000, 48924),
      tick('ProxyMain::BeginMainFrame', 47000, {
        ph: 'X',
        dur: 2000,
        sequence: 7,
      }),
      tick('BeginMainThreadFrame', 47100, layer),
      ...span('AnimationFrame::Render', 47200, 48299, renderer),
      tick(label, 47986),
      ...span('Commit', 48924, 49000),
      ...span('Activation', 50100, 50300),
      tick('ActivateLayerTree', 50178, { ...layer, tid: 3 }),
      ...span(submit, 68744, 69789),
      ...display(69789),
    ];
  }
  const match = (ticks: Tick[]): FrameMatch =>
    frameTimeline(ticks, observed.delay).match(label);

  it('requires a separate tab tint mark even with a fully presented style change', () => {
    const ticks = trace();
    const tab = { ...observed, tab: true };
    const sample = measureFrames(ticks, tab, 'cold', []);
    expect(sample.raw?.feedback).to.equal(68.789);
    expect(sample.feedback).to.be.undefined;
    expect(sample.unverified).to.include('unverified tab-tint: input or mark');
    ticks.push(tick('console-tab-tint', 48000));
    expect(measureFrames(ticks, tab, 'cold', []).feedback).to.equal(68.789);
    expect(presentation(ticks, 'console-tab-tint', tab.delay)).to.equal(68.789);
  });

  it('rejects a gap between renders despite a reused local ID and later end', () => {
    const ticks = trace();
    ticks.find((t) => t.name === label)!.ts = 47000;
    ticks.push(...span('AnimationFrame::Render', 34000, 35000, renderer));
    expect(match(ticks)).to.deep.equal({ unverified: 'render occurrence' });
  });

  it('rejects the in-flight submission presenting during render and retains dispatch delay', () => {
    // The earlier display would turn 68.789 ms into a 47.226 ms pass.
    const ticks = [
      ...span('AnimationFrame::Render', 34000, 35000, renderer),
      ...span(submit, 47801, 48226, { id: '0x5' }),
      ...display(48226, 6),
      ...trace(),
    ];
    expect(rawPresentation(ticks, label, observed.delay)).to.be.closeTo(
      47.226,
      0.001
    );
    const sample = measureFrames(ticks, observed, 'cold', []);
    expect(sample.feedback).to.be.closeTo(68.789, 0.001);
    expect(sample.touchStart?.duration).to.be.closeTo(67.694, 0.001);
    expect(assessTimings([sample], 1, 'cold').issues).to.include(
      'tap feedback missing or over 50 ms'
    );
  });

  it('uses the marked occurrence even when the previous submission predates input and presents after render', () => {
    const ticks = [
      ...span('PipelineReporter', 28000, 49010, {
        id: '0x9',
        sequence: 6,
        source: 10,
        presented: true,
      }),
      ...span(submit, 31495, 49010, { id: '0x9' }),
      ...display(49010, 6),
      ...trace(),
    ];
    expect(match(ticks.reverse())).to.deep.equal({ time: 68.789 });
    ticks.push(
      ...span('AnimationFrame::Render', 47250, 48200, {
        ...renderer,
        id: '0xf',
      })
    );
    expect(match(ticks)).to.deep.equal({ unverified: 'render occurrence' });
  });

  it('does not borrow a later tree for a dropped or coalesced update', () => {
    const ticks = trace().filter((t) => t.name !== submit);
    const report = ticks.find(
      (t) => t.name === 'PipelineReporter' && t.ph === 'b'
    )!;
    report.presented = false;
    ticks.find((t) => t.name === 'PipelineReporter' && t.ph === 'e')!.ts =
      50400;
    ticks.push(
      ...span('PipelineReporter', 51000, 70000, {
        ...frame,
        sequence: 8,
        presented: true,
      }),
      ...span(submit, 69000, 70000),
      ...display(70000, 8)
    );
    expect(match(ticks)).to.deep.equal({
      unverified: 'dropped, partial or coalesced frame',
    });
    report.presented = true;
    expect(match(ticks)).to.deep.equal({ unverified: 'submission' });
  });

  it('distinguishes a render ending without a commit from its compositor fork', () => {
    const ticks = trace().filter((t) => t.ts <= 48924 && t.name !== 'Commit');
    ticks.find((t) => t.name === 'PipelineReporter')!.presented = false;
    ticks.push(
      tick('PipelineReporter', 48924, { tid: 3, id: '0x1', ph: 'e' }),
      // The callback at main-frame end has no BeginFrame identity.
      tick('AnimationFrame::Presentation', 48922, {
        ...renderer,
        ph: 'n',
        source: 0,
        sequence: 0,
      }),
      ...span('PipelineReporter', 45000, 50100, {
        ...frame,
        id: '0x2',
        presented: true,
      }),
      ...span(submit, 47300, 50100, { id: '0x2' }),
      ...display(50100)
    );
    expect(rawPresentation(ticks, label, observed.delay)).to.equal(47.922);
    expect(match(ticks)).to.deep.equal({ unverified: 'render without commit' });
  });

  it('links a joint submission only when both reporters identify the same display', () => {
    const ticks = trace();
    const callback = ticks.find(
      (t) => t.name === 'AnimationFrame::Presentation'
    )!;
    callback.sequence = 10;
    ticks.push(
      { ...callback },
      // The compositor-only fork never received the main-thread update.
      ...span('PipelineReporter', 45000, 53000, {
        ...frame,
        id: '0x2',
        presented: false,
      }),
      ...span('PipelineReporter', 60000, 69789, {
        ...frame,
        id: '0x3',
        sequence: 10,
        presented: true,
      }),
      ...span(submit, 68744, 69789, { id: '0x3' })
    );
    expect(match(ticks)).to.deep.equal({ time: 68.789, coalesced: true });
    const companion = ticks.find(
      (t) => t.name === submit && t.id === '0x3' && t.ph === 'b'
    )!;
    companion.ts++;
    expect(match(ticks)).to.have.property('unverified');
    companion.ts--;
    callback.sequence = 11;
    expect(match(ticks)).to.have.property('unverified');
    callback.sequence = 10;
    ticks.push(
      tick('ActivateLayerTree', 60000, { ...layer, tid: 3, frame: 7 })
    );
    expect(match(ticks)).to.have.property('unverified');
  });

  it('keeps a shared submission unverified when only a partial fork matches', () => {
    const ticks = trace();
    ticks.find((t) => t.name === 'AnimationFrame::Presentation')!.sequence = 8;
    ticks.push(
      ...span('PipelineReporter', 60000, 69789, {
        ...frame,
        id: '0x2',
        sequence: 8,
        presented: false,
      }),
      ...span(submit, 68744, 69789, { id: '0x2' }),
      ...span('PipelineReporter', 60000, 86000, {
        ...frame,
        id: '0x3',
        sequence: 8,
        presented: true,
      }),
      ...span(submit, 85000, 86000, { id: '0x3' }),
      ...display(86000, 8)
    );
    expect(match(ticks)).to.deep.equal({ unverified: 'shared submission' });
  });

  function linked(): Tick[] {
    const ticks = trace();
    const surface = '-8200000000000000001';
    const display = '-8200000000000000002';
    Object.assign(
      ticks.find((t) => t.name === 'PipelineReporter')!,
      {
        surface,
        display,
      }
    );
    function step(step: Tick['step'], ts: number, fields: Partial<Tick>): Tick {
      return tick('Graphics.Pipeline', ts, {
        pid: 4,
        tid: 5,
        ph: 'X',
        dur: 20,
        step,
        ...fields,
      });
    }
    return [
      ...ticks,
      step('STEP_RECEIVE_BEGIN_FRAME', 45500, {
        pid: 1,
        tid: 3,
        sequence: 7,
        surface,
      }),
      step('STEP_SUBMIT_COMPOSITOR_FRAME', 68743, { pid: 1, tid: 3, surface }),
      step('STEP_RECEIVE_COMPOSITOR_FRAME', 68799, { surface }),
      step('STEP_DRAW_AND_SWAP', 68810, { display, dur: 510 }),
      step('STEP_SURFACE_AGGREGATION', 68812, { display, surfaces: [surface] }),
      step('STEP_SEND_BUFFER_SWAP', 69300, { display }),
      step('STEP_FINISH_BUFFER_SWAP', 69780, { display }),
    ];
  }

  it('keeps the input and full display delay through the exact Viz submission', () => {
    const ticks = linked();
    expect(match(ticks)).to.deep.equal({ time: 68.789 });
    for (const t of ticks) if (t.ts >= 69780) t.ts += 17000;
    expect(match(ticks)).to.deep.equal({ time: 85.789 });
    for (const t of ticks.filter((t) => t.step)) {
      expect(
        match(ticks.filter((other) => other !== t)),
        t.step
      ).to.have.property('unverified');
      expect(match([...ticks, t]), t.step).to.have.property('unverified');
    }
  });

  it('rejects stale surfaces, unrelated displays and nearby swaps', () => {
    for (const [step, fields] of [
      ['STEP_RECEIVE_BEGIN_FRAME', { sequence: 6 }],
      ['STEP_SUBMIT_COMPOSITOR_FRAME', { tid: 5 }],
      ['STEP_RECEIVE_COMPOSITOR_FRAME', { surface: '-8200000000000000000' }],
      ['STEP_SURFACE_AGGREGATION', { surfaces: ['-8200000000000000000'] }],
      ['STEP_SURFACE_AGGREGATION', { display: '-8200000000000000003' }],
      ['STEP_SEND_BUFFER_SWAP', { ts: 68800 }],
      ['STEP_FINISH_BUFFER_SWAP', { ts: 69790 }],
      ['STEP_FINISH_BUFFER_SWAP', { tid: 6 }],
    ] as const) {
      const ticks = linked();
      Object.assign(
        ticks.find((t) => t.step === step)!,
        fields
      );
      expect(match(ticks), step).to.have.property('unverified');
    }
  });

  it('joins overlapping submission intervals by ID regardless of which starts first', () => {
    const ticks = linked();
    const send = ticks.find((t) => t.step === 'STEP_SUBMIT_COMPOSITOR_FRAME')!;
    send.ts = 68745;
    expect(match(ticks)).to.deep.equal({ time: 68.789 });
    const replaced = tick('ActivateLayerTree', 68745, {
      ...layer,
      tid: 3,
      frame: 7,
    });
    expect(match([...ticks, replaced])).to.have.property('unverified');
    send.ts = 68800; // Viz already received this surface.
    expect(match(ticks)).to.have.property('unverified');
    send.ts = 68723; // The operation ended before the reporter submitted.
    expect(match(ticks)).to.have.property('unverified');
  });

  it('cannot promote a partial carrier via a matching Viz display', () => {
    const ticks = linked();
    const main = ticks.find((t) => t.name === 'PipelineReporter')!;
    const surface = main.surface;
    main.surface = '-8200000000000000000';
    const begin = ticks.find((t) => t.step === 'STEP_RECEIVE_BEGIN_FRAME')!;
    begin.surface = main.surface;
    ticks.push({ ...begin, surface, sequence: 8, ts: 60500 });
    ticks.find((t) => t.name === 'AnimationFrame::Presentation')!.sequence = 8;
    const carrier = span('PipelineReporter', 60000, 69789, {
      ...frame,
      id: '0x3',
      sequence: 8,
      presented: false,
      incomplete: 'STATE_PRESENTED_PARTIAL',
      surface,
      display: main.display,
    });
    ticks.push(...carrier, ...span(submit, 68744, 69789, { id: '0x3' }));
    expect(match(ticks)).to.deep.equal({ unverified: 'shared submission' });
    carrier[0].presented = true;
    delete carrier[0].incomplete;
    expect(match(ticks)).to.deep.equal({ time: 68.789, coalesced: true });
    carrier[0].display = '-8200000000000000003';
    expect(match(ticks)).to.have.property('unverified');
    carrier[0].display = main.display;
    main.surface = surface;
    expect(match(ticks)).to.have.property('unverified');
  });

  it('requires every link, including the independent display, and never substitutes TouchStart', () => {
    for (const name of [
      'Commit',
      'Activation',
      'ActivateLayerTree',
      submit,
      'Display::FrameDisplayed',
      'AnimationFrame::Presentation',
    ]) {
      const ticks = trace().filter((t) => t.name !== name);
      expect(match(ticks), name).to.have.property('unverified');
    }
    for (const [name, fields] of [
      ['ActivateLayerTree', { frame: 5 }],
      ['AnimationFrame::Presentation', { sequence: 8 }],
      ['AnimationFrame::Presentation', { source: 20 }],
      ['AnimationFrame::Presentation', { pid: 2 }],
      [submit, { id: '0x5' }],
      ['Commit', { tid: 9 }],
    ] as const) {
      const ticks = trace();
      Object.assign(
        ticks.find((t) => t.name === name)!,
        fields
      );
      expect(match(ticks), name).to.have.property('unverified');
    }
    const withoutTouch = trace().filter(
      (t) => t.name !== 'InputLatency::TouchStart'
    );
    const sample = measureFrames(withoutTouch, observed, 'cold', []);
    expect(sample.feedback).to.equal(68.789);
    expect(sample.unverified).to.include('unverified TouchStart');
    expect(measureFrames(trace(), observed, 'cold', [], true).feedback).to.be
      .undefined;
  });

  it('keeps raw failures and missing permitted sections even when other measurements pass', () => {
    const sample = {
      ...exact,
      raw: { ...exact, feedback: 51, paint: 101, content: 1001 },
    };
    expect(assessTimings([sample], 1, 'cold').issues).to.include.members([
      'tap feedback missing or over 50 ms',
      'paint missing or over 100 ms',
      'useful content p95',
    ]);
    const result = measureFrames(
      [...trace(), tick('console-usage', 48000), tick('console-plan', 70000)],
      observed,
      'focus',
      ['usage', 'plan', 'activity']
    );
    expect(result.sections).to.deep.equal({ usage: 68.789 });
    expect(result.issues).to.deep.equal([
      'missing presentation for plan',
      'missing observation for activity',
    ]);
    expect(result.issues.join()).not.to.contain('delivery');
  });

  it('keeps only bounded, lossless frame linkage fields', () => {
    const event = {
      name: 'PipelineReporter',
      ph: 'b',
      ts: 42,
      pid: 1,
      tid: 2,
      id2: { local: '0x1' },
      args: {
        text: 'discard',
        frame_reporter: {
          state: 'STATE_PRESENTED_ALL',
          frame_source: 11,
          frame_sequence: 12,
          display_trace_id: 2 ** 61,
        },
      },
    };
    expect(timingTick(event)).to.deep.equal({
      name: 'PipelineReporter',
      ph: 'b',
      ts: 42,
      pid: 1,
      tid: 2,
      id: '0x1',
      source: 11,
      sequence: 12,
      presented: true,
    });
    expect(timingTick({ ...event, name: 'console-private' })).to.be.undefined;
    expect(timingTick({ ...event, ph: 'private' })).to.be.undefined;
    expect(timingTick({ ...event, id2: { local: '0x' + '1'.repeat(17) } })).to
      .be.undefined;
    for (const state of [
      'STATE_PRESENTED_PARTIAL',
      'STATE_DROPPED',
      'STATE_NO_UPDATE_DESIRED',
    ]) {
      event.args.frame_reporter.state = state;
      expect(timingTick(event)).to.include({
        presented: false,
        incomplete: state,
      });
    }
    event.args.frame_reporter.state = 'discard';
    expect(timingTick(event)).not.to.have.property('incomplete');
    event.args.frame_reporter.frame_sequence = 2 ** 60;
    expect(timingTick(event)?.sequence).to.be.undefined;
  });

  it('retains durations without script, input or layout payloads', () => {
    const event = {
      name: 'Layout',
      pid: 3,
      tid: 4,
      ts: 5,
      ph: 'X',
      dur: 6,
    };
    expect(timingTick({ ...event, args: { text: 'discard' } })).to.deep.equal(
      event
    );
    expect(timingTick({ ...event, dur: -1 })).to.be.undefined;
    expect(timingTick({ ...event, name: 'Other' })).to.be.undefined;
  });

  it('projects adjacent signed IDs losslessly without retaining trace payloads', () => {
    const ticks: Tick[] = [];
    const json = `{"traceEvents":[
      {"name":"Graphics.Pipeline","ts":10,"dur":1,"pid":2,"tid":3,"ph":"X",
       "args":{"text":"discard","chrome_graphics_pipeline":{
         "step":"STEP_SURFACE_AGGREGATION","display_trace_id":-8200000000000000001,
         "aggregated_surface_frame_trace_ids":[-8200000000000000002,-8200000000000000003]}}},
      {"name":"PipelineReporter","ts":5,"pid":1,"tid":1,"ph":"b","id2":{"local":"0x7"},
       "args":{"frame_reporter":{"state":"STATE_PRESENTED_ALL",
         "display_trace_id":-8200000000000000001,"surface_frame_trace_id":-8200000000000000002}}}
    ]}`;
    expect(projectTrace(json, ticks)).to.be.true;
    expect(ticks[0].surfaces).to.deep.equal([
      '-8200000000000000002',
      '-8200000000000000003',
    ]);
    expect(ticks[1].surface).to.equal(ticks[0].surfaces![0]);
    expect(ticks[0].display).to.equal('-8200000000000000001');
    expect(ticks[1].display).to.equal(ticks[0].display);
    expect(JSON.stringify(ticks)).not.to.contain('discard');
    expect(projectTrace(json.slice(0, -1), [])).to.be.false;
    expect(
      projectTrace(json.replace('STEP_SURFACE_AGGREGATION', 'discard'), [])
    ).to.be.false;
    for (const id of ['"discard"', '"123"', '9223372036854775808', '0']) {
      const bad: Tick[] = [];
      projectTrace(json.replaceAll('-8200000000000000001', id), bad);
      expect(bad[0].display).to.be.undefined;
      expect(bad[1].display).to.be.undefined;
    }
  });
});
