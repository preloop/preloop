import { expect } from '@open-wc/testing';
import {
  readSize,
  assess,
  presentation,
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
    expect(presentation(ticks, 'console-paint', 3)).to.equal(undefined);
    ticks.push({
      name: 'AnimationFrame::Presentation',
      ts: 5000,
      ph: 'n',
      id: '2',
      pid: 1,
    });
    expect(presentation(ticks, 'console-paint', 3)).to.equal(7);
    expect(presentation(ticks, 'console-content', 3)).to.equal(undefined);
  });
});
