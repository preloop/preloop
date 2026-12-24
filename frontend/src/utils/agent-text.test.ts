import { expect } from '@open-wc/testing';
import { renderReportMarkdown } from './evidence-report';
import { executionRunner } from './execution-presentation';
import { executionCaseSentence } from './execution-subject';
import { renderAgentMarkdown } from './markdown';

const dom = (html: string): HTMLElement => {
  const host = document.createElement('template');
  host.innerHTML = html;
  const box = document.createElement('div');
  box.append(host.content);
  return box;
};

describe('renderAgentMarkdown', () => {
  it('renders tables, emphasis, task lists and line breaks', () => {
    const box = dom(
      renderAgentMarkdown(
        '# Title\n\n**bold**\nnext\n\n| a | b |\n| --- | --- |\n| 1<br>2 | 3 |\n\n- [x] done\n- [ ] open'
      )
    );
    expect(box.querySelector('h4')!.textContent).to.equal('Title');
    expect(box.querySelector('strong')!.textContent).to.equal('bold');
    expect(box.querySelector('p br')).to.exist;
    expect(box.querySelectorAll('td')).to.have.length(2);
    expect(box.querySelector('td br')).to.exist;
    expect(box.textContent).to.include('[x] done');
    expect(box.textContent).to.include('[ ] open');
    expect(box.querySelector('input')).to.not.exist;
  });

  it('shows raw HTML as text and creates no element from it', () => {
    const source =
      'Use <script>alert(1)</script> or <Widget onclick="x">\n\n<img src=x onerror=alert(1)>\n\n<style>*{display:none}</style>';
    const box = dom(renderAgentMarkdown(source));
    expect(box.querySelector('script, img, style, widget, [onclick]')).to.not
      .exist;
    for (const part of [
      '<script>alert(1)</script>',
      '<Widget onclick="x">',
      '<img src=x onerror=alert(1)>',
      '<style>',
    ])
      expect(box.textContent).to.include(part);
  });

  it('keeps only web and mail links, and never loads an image', () => {
    const box = dom(
      renderAgentMarkdown(
        '[ok](https://example.com) [bad](javascript:alert(1)) [data](data:text/html,x) ![a "b"](https://example.com/p.png?x="y")'
      )
    );
    const links = [...box.querySelectorAll('a')];
    expect(links.map((link) => link.textContent)).to.eql([
      'ok',
      'Image: a "b"',
    ]);
    for (const link of links) {
      expect(link.getAttribute('target')).to.equal('_blank');
      expect(link.getAttribute('rel')).to.include('noopener');
      expect(link.getAttributeNames()).to.have.members([
        'href',
        'target',
        'rel',
      ]);
    }
    expect(box.textContent).to.include('bad');
    expect(box.querySelector('img')).to.not.exist;
  });
});

describe('a report written by an agent', () => {
  it('loads, restyles and submits nothing', () => {
    const { html } = renderReportMarkdown(
      '## Findings\n\n- [x] done\n\n![chart](https://example.com/c.png)\n\n<img src="https://example.com/p.png">\n\n<style>*{display:none}</style><form action="https://example.com"><input name="key"></form>\n\n<p style="position:fixed">x</p>'
    );
    const box = dom(html);
    expect(box.querySelector('h2')!.id).to.equal('findings');
    expect(box.querySelector('img, style, form, input, [style]')).to.not.exist;
    expect(box.querySelector('a')!.textContent).to.equal('Image: chart');
    expect(box.textContent).to.include('[x] done');
  });
});

describe('run names', () => {
  const id = '5d5e7c1e-0d2b-4f7e-9b52-4a3a6b0f1c11';

  it('never uses an id as the runner or pool name', () => {
    expect(executionRunner({ kind: 'private', name: id, pool: id })).to.include(
      {
        name: 'Private runner',
        pool: null,
      }
    );
    expect(
      executionRunner({ kind: 'private', name: 'Build box', pool: 'gpu' })
    ).to.include({ name: 'Build box', pool: 'gpu' });
  });

  it('does not say the flow name twice', () => {
    const run = { id, status: 'FAILED', trigger_subject: 'Nightly check' };
    expect(executionCaseSentence(run, 'Nightly Check')).to.equal(
      'Nightly Check could not finish'
    );
    expect(
      executionCaseSentence({ ...run, trigger_subject: 'shop #12' }, 'Review')
    ).to.equal('Review could not finish on #12');
  });
});
