import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './approval-request-content';

describe('Approval argument reader', () => {
  const injection = '<img src=x onerror=alert(1)>';
  async function mount(source: string, language?: string): Promise<ShadowRoot> {
    const host = await fixture(
      html`<approval-request-content
        .args=${{ source }}
        .inspection=${language ? { argument: 'source', language, requests: [], complete: true } : undefined}
      ></approval-request-content>`
    );
    const block = host.shadowRoot!.querySelector('approval-code');
    expect(block).to.exist;
    await waitUntil(() => !!block!.shadowRoot?.querySelector('code'));
    return block!.shadowRoot!;
  }
  it('folds a 12,000-character call, keeps the surrounding logic and copies the original', async () => {
    const file =
      'export const msg = "' + injection + '";\n' + '// embedded\n'.repeat(910);
    const start =
      'const file = new Blob([' +
      JSON.stringify(file) +
      ']);\nfetch("/status");';
    const source = start.padEnd(12000);
    const root = await mount(source);
    await waitUntil(() => !!root.querySelector('summary'));
    expect(root.textContent).to.contain('12,000');
    expect(root.textContent).to.contain('fetch');
    expect(root.textContent).not.to.contain(injection);
    const fold = root.querySelector('summary')!;
    expect(fold.textContent).to.match(/embedded file, 912 lines, JavaScript/i);
    fold.click();
    await waitUntil(
      () =>
        !!root
          .querySelector('approval-code')
          ?.shadowRoot?.querySelector('code span')
    );
    const child = root.querySelector('approval-code')!.shadowRoot!;
    expect(child.textContent).to.include(injection);
    expect(child.querySelector('img')).to.be.null;
    expect(child.querySelectorAll('code').length).to.equal(912);
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    try {
      root.querySelector<HTMLElement>('[data-copy]')!.click();
      expect(write.calledOnceWithExactly(source)).to.equal(true);
    } finally {
      write.restore();
    }
    root.querySelector<HTMLElement>('[data-wrap]')!.click();
    expect(root.host.getAnimations({ subtree: true })).to.be.empty;
  });
  it('keeps the original SQL and quotes intact', async () => {
    const source =
      "SELECT 'FROM table WHERE' AS label, " +
      'item, '.repeat(130) +
      'id FROM items WHERE active = true';
    const root = await mount(source);
    await waitUntil(() => !!root.querySelector('[data-raw]'));
    expect(root.textContent).to.match(/formatted for reading/i);
    expect(root.querySelectorAll('code').length).to.be.greaterThan(2);
    expect(root.textContent).to.include("'FROM table WHERE'");
    root.querySelector<HTMLElement>('[data-raw]')!.click();
    await waitUntil(() => root.querySelector('code')?.textContent === source);
  });
  for (const [language, source] of Object.entries({
    JavaScript: 'const flag = true;',
    TypeScript: 'interface Item { id: number }',
    JSON: JSON.stringify({ name: injection }),
    Shell: '#!/bin/sh\necho hello',
    YAML: '---\nitems:\n  - item',
  })) {
    it('recognises ' + language + ' and renders only text', async () => {
      const root = await mount(source);
      await waitUntil(() => !!root.querySelector('code span'));
      expect(root.textContent).to.contain(language);
      expect(root.querySelector('img')).to.be.null;
    });
  }
  it('uses the inspection language before heuristics', async () => {
    expect(
      (await mount('SELECT id FROM items', 'typescript')).textContent
    ).to.include('TypeScript');
  });
  it('leaves prose alone and never folds expressions or comments', async () => {
    const el = await fixture(
      html`<approval-request-content
        .args=${{ query: 'Find the latest order' }}
      ></approval-request-content>`
    );
    expect(el.shadowRoot!.querySelector('approval-code')).to.be.null;
    const source =
      'const x = ' +
      String.fromCharCode(96) +
      'start ${run()} ' +
      'z'.repeat(650) +
      String.fromCharCode(96) +
      '; // "' +
      'x'.repeat(600) +
      '"';
    const root = await mount(source);
    expect(root.querySelector('summary')).to.be.null;
    expect(root.querySelector('code')!.textContent).to.equal(source);
  });
  it('unescapes single quotes and preserves the raw literal', async () => {
    const literal = "'" + 'line\\n'.repeat(120) + "'";
    const source = 'const content = ' + literal + ';';
    const root = await mount(source);
    expect(root.querySelector('summary')?.textContent).to.contain('121 lines');
    root.querySelector<HTMLElement>('[data-raw]')!.click();
    await waitUntil(() => root.querySelector('code')?.textContent === source);
  });
  it('formats a long select list even without a FROM clause', async () => {
    const root = await mount(
      'SELECT ' + Array.from({ length: 100 }, (_, i) => i).join(', ')
    );
    expect(root.textContent).to.include('formatted for reading');
  });
});
