import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import { policyOutline } from '../utils/policy-outline';
import './policy-explorer';

describe('Current policy file', () => {
  it('keeps original line numbers for interleaved routes and repeated tool names', () => {
    const tool = (source: string) => `- name: 'on'
  source: ${source}
  conditions:
  - enabled: true
    expression: 'true'
    action: deny
  custom_config:
    nested:
    - expression: ignored`;
    const text = [
      'tools:',
      tool('Archive'),
      tool('Mail'),
      tool('Archive'),
    ].join('\r\n');
    const outline = policyOutline(text, [['first'], [], ['last']]);
    expect(Array.from(outline.links)).to.deep.equal([
      [4, 'first'],
      [22, 'last'],
    ]);
    expect(outline.sections.map((section) => section.name)).to.deep.equal([
      'tools',
      'Archive',
      'on',
      'Mail',
      'on',
      'on',
    ]);
    expect(outline.sections[1].count).to.equal('2 tools');
    expect(outline.sections[0].count).to.contain('3 rules');
  });

  it('opens distant matches from the keyboard with a bounded page at 390px', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const text =
        'tools:\n' +
        Array.from(
          { length: 2500 },
          (_, i) =>
            `- name: read_${i}\n  source: Archive\n  conditions:\n  - expression: balance > ${i}\n    action: deny\n`
        ).join('');
      const el = await fixture(
        html`<policy-explorer .text=${text}></policy-explorer>`
      );
      const root = el.shadowRoot!;
      const expand = Array.from(root.querySelectorAll('button')).find(
        (b) => b.textContent === 'Expand all'
      )!;
      expand.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => !!root.querySelector('nav'));
      expect(root.querySelectorAll('.line').length).to.be.lessThan(101);
      const input = root.querySelector('input')!;
      input.focus();
      input.value = 'balance > 249';
      input.dispatchEvent(new Event('input'));
      await waitUntil(() => !!root.querySelector('.current'));
      await sendKeys({ press: 'Shift+Enter' });
      await waitUntil(
        () => !!root.querySelector('.current')?.textContent?.includes('2499')
      );
      expect(root.activeElement).to.equal(input);
      expect(el.scrollWidth).to.be.at.most(el.clientWidth);
      expect(root.querySelector('a')).to.be.null;
      input.value = 'no such tool';
      input.dispatchEvent(new Event('input'));
      await waitUntil(
        () =>
          !!root
            .querySelector('[role=status]')
            ?.textContent?.includes('No matches')
      );
    } finally {
      await setViewport({ width: 1280, height: 800 });
    }
  });
});
