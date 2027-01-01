import { expect, fixture, html } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import {
  readScope,
  scopeLabel,
  type Scope,
  type ScopeMode,
} from '../utils/sensitive-data-policy';
import './sensitive-scope';
import type { SensitiveScope } from './sensitive-scope';

describe('Tool selection', () => {
  it('searches by server, keeps namesakes separate and removes hidden selections', async () => {
    await setViewport({ width: 390, height: 844 });
    const routes = [
      { name: 'send-email', source: 'mcp', source_name: 'Work' },
      { name: 'send-email', source: 'mcp', source_name: 'Mail' },
      ...Array.from({ length: 300 }, (_, i) => ({
        name: 'lookup-' + i,
        source: 'mcp',
        source_name: 'Work',
      })),
    ];
    const el = await fixture<SensitiveScope>(
      html`<sensitive-scope
        .scope=${readScope({})}
        .routes=${routes}
        mode="all"
      ></sensitive-scope>`
    );
    el.mode = 'all';
    el.changeScope = (scope: Scope, mode: ScopeMode) => {
      el.scope = scope;
      el.mode = mode;
    };
    await el.updateComplete;
    const root = el.shadowRoot!;
    root.querySelector<HTMLInputElement>('input[value="except"]')!.click();
    await el.updateComplete;
    const section = root.querySelector('section')!;
    expect(section.querySelectorAll('input[type=checkbox]')).to.have.length(8);
    const search = section.querySelector('input')!;
    const find = async (query: string) => {
      search.value = query;
      search.dispatchEvent(new Event('input'));
      await el.updateComplete;
    };
    await find('send');
    const boxes = section.querySelectorAll<HTMLInputElement>(
      'input[type=checkbox]'
    );
    expect(boxes).to.have.length(2);
    expect(boxes[0].getAttribute('aria-label')).to.include('Mail');
    boxes[0].click();
    await el.updateComplete;
    expect(boxes[1].checked).to.equal(false);
    expect(scopeLabel(el.scope)).to.equal('All tools except send-email (Mail)');
    await find('work');
    expect(section.textContent).to.contain('1 selected');
    section
      .querySelector<HTMLButtonElement>(
        'button[aria-label="Remove Mail / send-email"]'
      )!
      .click();
    await el.updateComplete;
    expect(el.scope.exclude_tools).to.eql([]);
    expect(el.scrollWidth).to.be.at.most(390);
  });
});
