import { expect, fixture, html } from '@open-wc/testing';
import './approval-request-content';
import type { ApprovalRequestContent } from './approval-request-content';
import type { ApprovalProse } from './approval-prose';

describe('reading approval arguments', () => {
  const read = async (args: Record<string, unknown>) => {
    const reader = await fixture<ApprovalRequestContent>(
      html`<approval-request-content .args=${args}></approval-request-content>`
    );
    return reader.shadowRoot!;
  };

  it('renders nested prose and the destination, keeping the complete source', async () => {
    const source = '**Update**\n\nSee [details](https://example.com/status).';
    const root = await read({
      intent: 'Explain the change',
      items: [{ message_markdown: source }],
    });
    expect(root.textContent).to.include('Agent’s reason');
    const el = root.querySelector<ApprovalProse>('approval-prose')!;
    const body = el.shadowRoot!;
    expect(body.querySelector('strong')?.textContent).to.equal('Update');
    expect(body.querySelector('.markdown-body')?.textContent).to.include(
      'https://example.com/status'
    );
    body.querySelector('button')!.click();
    await el.updateComplete;
    expect(body.querySelector('pre')?.textContent).to.equal(source);
  });

  for (const source of [
    '[unused]: https://example.com "hidden title"',
    '[see][ref]\n\n[ref]: https://example.com',
    '<!-- private -->\nHello',
    '<strong>raw</strong>',
    '![alt](https://example.com/a)',
    '[link](https://example.com "title")',
  ]) {
    it('opens on source for ' + source, async () => {
      const root = await read({ body: source });
      const body = root.querySelector('approval-prose')!.shadowRoot!;
      expect(body.querySelector('.warning')?.textContent).to.include('omits');
      expect(body.querySelector('pre')?.textContent).to.equal(source);
      expect(body.querySelector('img, a')).to.equal(null);
    });
  }

  it('bounds prose, checks the hidden tail and expands the complete source', async () => {
    const body = '**Read** ' + 'word '.repeat(200) + '<!-- end -->';
    const root = await read({ body });
    const prose = root.querySelector<ApprovalProse>('approval-prose')!;
    const content = prose.shadowRoot!;
    expect(content.querySelector('.warning')).to.exist;
    expect(content.querySelector('pre')!.textContent!.length).to.equal(601);
    expect(content.textContent).not.to.include('end -->');
    content.querySelector<HTMLButtonElement>('[aria-expanded]')!.click();
    await prose.updateComplete;
    expect(content.querySelector('pre')?.textContent).to.equal(body);
    prose.limit = 0;
    prose.source = body.replace('<!-- end -->', 'last word');
    await prose.updateComplete;
    expect(content.querySelector('[aria-expanded]')).to.equal(null);
    expect(content.querySelector('.markdown-body')?.textContent).to.include(
      'last word'
    );
  });

  it('leaves code, inspected, masked and flagged values in the source reader', async () => {
    const root = await read({
      body: 'SELECT *\nFROM records',
      message: '{\n"text":"**value**"}',
      script: 'a\nb',
      command: 'echo **ok**\nexit',
      comment: '[REDACTED]',
    });
    expect(root.querySelector('approval-prose')).to.equal(null);
    const flagged = await fixture<ApprovalRequestContent>(
      html`<approval-request-content
        flagged
        .args=${{ description: '**check**' }}
      ></approval-request-content>`
    );
    expect(flagged.shadowRoot!.querySelector('mark')?.textContent).to.equal(
      '**check**'
    );
  });
});
