import { DuplicateAccessRuleError } from '../api';
import { html, fixture, expect } from '@open-wc/testing';

import './tool-rule-editor';
import {
  globToAnchoredRegex,
  unescapeCelString,
  type ToolRuleEditor,
} from './tool-rule-editor';

describe('ToolRuleEditor', () => {
  it('renders dialog when open', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const dialog = el.shadowRoot?.querySelector('sl-dialog');
    expect(dialog).to.exist;
    expect(dialog?.hasAttribute('open') || (dialog as any).open).to.be.true;
  });

  it('titles the dialog in sentence case, naming the tool it is for', async () => {
    // Three entry points said "Add rule", "Add Rule" and
    // "Add Access Rule - pay" for the same act.
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
        .toolName=${'pay'}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;
    await el.updateComplete;

    expect(
      el.shadowRoot?.querySelector('sl-dialog')?.getAttribute('label')
    ).to.equal('Add rule for pay');
    const save = el.shadowRoot?.querySelector('sl-button[variant="primary"]');
    expect(save?.textContent?.trim()).to.equal('Add rule');
  });

  it('renders action cards for deny, require_approval, and allow', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const actionCards = el.shadowRoot?.querySelectorAll('.action-card');
    expect(actionCards).to.have.lengthOf(3);

    const labels = Array.from(actionCards!).map(
      (c) => c.querySelector('.action-label')?.textContent
    );
    expect(labels).to.include('Deny');
    expect(labels).to.include('Require approval');
    expect(labels).to.include('Allow');
  });

  it('defaults a new rule to Require approval, not Deny (B-T3)', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const selected = el.shadowRoot?.querySelector('.action-card.selected');
    expect(
      selected?.querySelector('.action-label')?.textContent?.trim()
    ).to.equal('Require approval');
    expect(selected?.classList.contains('approval')).to.be.true;
  });

  describe('action picker from the keyboard', () => {
    async function mountEditor() {
      const el = (await fixture(
        html`<tool-rule-editor
          .open=${true}
          .workflows=${[]}
          .features=${{}}
        ></tool-rule-editor>`
      )) as ToolRuleEditor;
      await el.updateComplete;
      return el;
    }

    function cards(el: ToolRuleEditor) {
      return Array.from(
        el.shadowRoot?.querySelectorAll('.action-card') ?? []
      ) as HTMLElement[];
    }

    function key(target: HTMLElement, name: string) {
      target.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: name,
          bubbles: true,
          composed: true,
        })
      );
    }

    it('is a labelled radio group with one tab stop on the chosen card', async () => {
      const el = await mountEditor();
      const group = el.shadowRoot?.querySelector('[role="radiogroup"]');
      expect(group).to.exist;
      const labelId = group?.getAttribute('aria-labelledby');
      expect(el.shadowRoot?.getElementById(labelId!)?.textContent).to.equal(
        'Action'
      );

      expect(cards(el).map((c) => c.getAttribute('role'))).to.deep.equal([
        'radio',
        'radio',
        'radio',
      ]);
      expect(
        cards(el).map((c) => c.getAttribute('aria-checked'))
      ).to.deep.equal(['false', 'true', 'false']);
      expect(cards(el).map((c) => c.getAttribute('tabindex'))).to.deep.equal([
        '-1',
        '0',
        '-1',
      ]);
    });

    it('moves and chooses with the arrow keys', async () => {
      const el = await mountEditor();
      key(cards(el)[1], 'ArrowRight');
      await el.updateComplete;
      expect((el as any)._action).to.equal('allow');
      expect(cards(el)[2].getAttribute('aria-checked')).to.equal('true');
      await el.updateComplete;
      expect(el.shadowRoot?.activeElement).to.equal(cards(el)[2]);

      key(cards(el)[2], 'ArrowRight');
      await el.updateComplete;
      expect((el as any)._action).to.equal('deny');

      key(cards(el)[0], 'ArrowLeft');
      await el.updateComplete;
      expect((el as any)._action).to.equal('allow');
    });

    it('chooses the focused card with Enter or Space', async () => {
      const el = await mountEditor();
      key(cards(el)[0], ' ');
      await el.updateComplete;
      expect((el as any)._action).to.equal('deny');
      key(cards(el)[2], 'Enter');
      await el.updateComplete;
      expect((el as any)._action).to.equal('allow');
    });

    it('colours Require approval amber', async () => {
      const el = await mountEditor();
      const icon = cards(el)[1].querySelector('sl-icon');
      expect(icon?.getAttribute('style')).to.contain('--sl-color-warning-600');
    });
  });

  it('makes the AND/OR join a named button (advanced conditions)', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{ advanced_approvals: true }}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;
    await el.updateComplete;
    (el as any)._addCondition();
    await el.updateComplete;

    const join = el.shadowRoot?.querySelector(
      'button.join-toggle'
    ) as HTMLButtonElement;
    expect(join, 'expected a join button').to.exist;
    expect(join.textContent?.trim()).to.equal('AND');
    expect(join.getAttribute('aria-label')).to.equal(
      'Conditions joined with AND. Switch to OR'
    );
    join.click();
    await el.updateComplete;
    expect(join.textContent?.trim()).to.equal('OR');
    expect(join.getAttribute('aria-label')).to.equal(
      'Conditions joined with OR. Switch to AND'
    );
  });

  it('dispatches close event when Cancel is clicked', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    let closeFired = false;
    el.addEventListener('close', () => {
      closeFired = true;
    });

    const cancelBtn = el.shadowRoot?.querySelector(
      '.dialog-footer sl-button[variant="default"]'
    ) as HTMLElement;
    expect(cancelBtn).to.exist;
    cancelBtn.click();

    await el.updateComplete;
    expect(closeFired).to.be.true;
  });

  it('dispatches save-rule event when Add rule is clicked', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    let saveDetail: { rule: unknown; formData: unknown } | null = null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saveDetail = e.detail;
    }) as EventListener);

    const saveBtn = el.shadowRoot?.querySelector(
      'sl-button[variant="primary"]'
    ) as HTMLElement;
    expect(saveBtn).to.exist;
    expect(saveBtn.hasAttribute('disabled')).to.be.true;
    const scope = el.shadowRoot!.querySelector<any>(
      '[data-testid=rule-scope]'
    )!;
    scope.value = 'every';
    scope.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    saveBtn.click();

    await el.updateComplete;
    expect(saveDetail).to.exist;
    expect(saveDetail?.formData).to.exist;
    expect((saveDetail?.formData as any).action).to.equal('require_approval');
  });

  it('shows Edit label when editing existing rule', async () => {
    const existingRule = {
      id: 'rule-1',
      account_id: 'acc-1',
      tool_configuration_id: 'cfg-1',
      action: 'allow' as const,
      condition_expression: null,
      condition_type: 'simple' as const,
      priority: 0,
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    };

    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .rule=${existingRule}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const dialog = el.shadowRoot?.querySelector('sl-dialog');
    expect(dialog?.getAttribute('label')).to.include('Edit');
  });

  it('builds a matches expression for the regex operator', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const expr = (el as any)._buildConditionExpression(
      'command',
      'matches',
      'rm -rf|git push --force'
    );
    expect(expr).to.equal('args.command.matches("rm -rf|git push --force")');
  });

  it('escapes quotes and backslashes inside a regex value', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const expr = (el as any)._buildConditionExpression(
      'command',
      'matches',
      'foo"bar\\baz'
    );
    expect(expr).to.equal('args.command.matches("foo\\"bar\\\\baz")');
    expect(unescapeCelString('a\\nb')).to.equal('a\\nb');
    expect(unescapeCelString('\\d+')).to.equal('\\d+');
  });

  it('translates a path pattern into an anchored regex', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    expect(
      (el as any)._buildConditionExpression('file_path', 'glob', '.github/**')
    ).to.equal('args.file_path.matches("(^|/)\\\\.github/.*$")');
    expect(
      (el as any)._buildConditionExpression('file_path', 'glob', '*.env')
    ).to.equal('args.file_path.matches("(^|/)[^/]*\\\\.env$")');
    expect(
      (el as any)._buildConditionExpression('file_path', 'glob', '**/*.env')
    ).to.equal('args.file_path.matches("(^|/)(?:.*/)?[^/]*\\\\.env$")');
    const envRegex = new RegExp(globToAnchoredRegex('**/*.env'));
    expect(envRegex.test('.env')).to.be.true;
    expect(envRegex.test('a/b/.env')).to.be.true;
    const oneChar = new RegExp(globToAnchoredRegex('src/?'));
    expect(oneChar.test('src/a')).to.be.true;
    expect(oneChar.test('src/ab')).to.be.false;
    expect(oneChar.test('src/a/b')).to.be.false;
  });

  it('parses an existing matches expression back into the builder', async () => {
    const existingRule = {
      id: 'rule-1',
      account_id: 'acc-1',
      tool_configuration_id: 'cfg-1',
      action: 'deny' as const,
      condition_expression: 'args.command.matches("rm -rf|git push --force")',
      condition_type: 'simple' as const,
      priority: 0,
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    };

    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .rule=${existingRule}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    expect((el as any)._simpleField).to.equal('command');
    expect((el as any)._simpleOperator).to.equal('matches');
    expect((el as any)._simpleValue).to.equal('rm -rf|git push --force');

    const parsed = (el as any)._parseCelExpression(
      'args.file_path.matches("(^|/)\\\\.github/.*$")'
    );
    expect(parsed).to.exist;
    expect(parsed.conditions).to.have.lengthOf(1);
    expect(parsed.conditions[0].operator).to.equal('matches');
    expect(parsed.conditions[0].field).to.equal('file_path');
    expect(parsed.conditions[0].value).to.equal('(^|/)\\.github/.*$');
    expect(
      (el as any)._parseSingleCondition(
        'args.command.matches("foo\\"bar\\\\baz")'
      ).value
    ).to.equal('foo"bar\\baz');
  });

  it('keeps matches available in simple mode and saves the matches expression', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    const matchesOption = el.shadowRoot?.querySelector(
      'sl-option[value="matches"]'
    );
    const globOption = el.shadowRoot?.querySelector('sl-option[value="glob"]');
    expect(matchesOption).to.exist;
    expect(matchesOption?.textContent?.trim()).to.equal('matches regex');
    expect(globOption).to.exist;
    expect(globOption?.textContent?.trim()).to.equal('matches path pattern');

    (el as any)._simpleField = 'command';
    (el as any)._simpleOperator = 'matches';
    (el as any)._simpleValue = 'rm -rf';
    await el.updateComplete;

    let saveDetail = null as { rule: unknown; formData: unknown } | null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saveDetail = e.detail;
    }) as EventListener);

    (el as any)._handleSave();
    await el.updateComplete;

    expect(saveDetail).to.not.equal(null);
    const formData = (saveDetail as { rule: unknown; formData: unknown })
      .formData as {
      condition_type: string;
      condition_expression: string;
    };
    expect(formData.condition_type).to.equal('cel');
    expect(formData.condition_expression).to.equal(
      'args.command.matches("rm -rf")'
    );
  });

  it('falls back to a Path pattern sentence when the glob description is empty', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    (el as any)._simpleField = 'file_path';
    (el as any)._simpleOperator = 'glob';
    (el as any)._simpleValue = '.github/**';
    (el as any)._description = '';
    await el.updateComplete;

    let saveDetail = null as { rule: unknown; formData: unknown } | null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saveDetail = e.detail;
    }) as EventListener);

    (el as any)._handleSave();
    await el.updateComplete;

    expect(saveDetail).to.not.equal(null);
    const formData = (saveDetail as { rule: unknown; formData: unknown })
      .formData as { description: string };
    expect(formData.description).to.equal('Path pattern: .github/**');
  });

  it('does not label a catch-all as a path pattern when the field is empty', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    (el as any)._simpleField = '';
    (el as any)._simpleOperator = 'glob';
    (el as any)._simpleValue = '.github/**';
    (el as any)._description = '';
    await el.updateComplete;

    let saveDetail = null as { rule: unknown; formData: unknown } | null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saveDetail = e.detail;
    }) as EventListener);

    (el as any)._handleSave();
    expect(saveDetail).to.equal(null);
    const scope = el.shadowRoot!.querySelector<any>(
      '[data-testid=rule-scope]'
    )!;
    scope.value = 'every';
    scope.dispatchEvent(new CustomEvent('sl-change'));
    (el as any)._handleSave();
    await el.updateComplete;

    expect(saveDetail).to.not.equal(null);
    const formData = (saveDetail as { rule: unknown; formData: unknown })
      .formData as {
      description: string | null;
      condition_expression: string | null;
    };
    expect(formData.condition_expression).to.equal(null);
    expect(formData.description).to.equal(null);
  });

  it('blocks save when the regex does not compile', async () => {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .workflows=${[]}
        .features=${{}}
      ></tool-rule-editor>`
    )) as ToolRuleEditor;

    await el.updateComplete;

    (el as any)._simpleField = 'command';
    (el as any)._simpleOperator = 'matches';
    (el as any)._simpleValue = '[';
    await el.updateComplete;

    let saveDetail = null as { rule: unknown; formData: unknown } | null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saveDetail = e.detail;
    }) as EventListener);

    (el as any)._handleSave();
    await el.updateComplete;

    expect(saveDetail).to.equal(null);
    expect((el as any)._error).to.equal('That regex does not compile.');
  });
});

describe('rule save settlement', () => {
  it('keeps input and dialog open on rejection and closes only after success', async () => {
    const el = await fixture<ToolRuleEditor>(
      html`<tool-rule-editor .open=${true} .features=${{}}></tool-rule-editor>`
    );
    const editor = el as any;
    editor._scope = 'every';
    editor._description = 'Retain this input';
    let detail: any;
    let closes = 0;
    el.addEventListener('save-rule', (event: Event) => {
      detail = (event as CustomEvent).detail;
    });
    el.addEventListener('close', () => {
      closes++;
    });
    editor._handleSave();
    await el.updateComplete;
    expect(editor._saving).to.equal(true);
    editor._handleSave();
    const close = new CustomEvent('sl-request-close', { cancelable: true });
    editor._handleClose(close);
    expect(close.defaultPrevented).to.equal(true);
    expect(closes).to.equal(0);
    detail.reject('Invalid CEL condition');
    await el.updateComplete;
    expect(editor._saving).to.equal(false);
    expect(editor._description).to.equal('Retain this input');
    expect(el.shadowRoot!.textContent).to.include('Invalid CEL condition');
    expect(closes).to.equal(0);
    editor._handleSave();
    detail.resolve();
    await el.updateComplete;
    expect(closes).to.equal(1);
    expect(editor._saving).to.equal(false);
  });

  it('shows the existing rule on a duplicate and explains free-form code', async () => {
    const el = await fixture<ToolRuleEditor>(
      html`<tool-rule-editor
        .open=${true}
        .freeFormCode=${true}
      ></tool-rule-editor>`
    );
    expect(
      el.shadowRoot!.querySelector('.code-guidance')!.textContent
    ).to.include('approval for every call');
    (el as any)._scope = 'every';
    el.addEventListener('save-rule', (event) => {
      (event as CustomEvent).detail.reject(
        new DuplicateAccessRuleError('Rule already exists.', 'example-rule')
      );
    });
    (el as any)._handleSave();
    await el.updateComplete;
    const link = el.shadowRoot!.querySelector('sl-alert a')!;
    expect(link.getAttribute('href')).to.equal(
      '/console/policies?rule=example-rule'
    );
    expect(link.textContent).to.equal('Open existing rule');
  });

  it('keeps an existing complex condition in the simple editor during an action-only update', async () => {
    const expression =
      'args.id.startsWith("preview-") && args.id.endsWith("-test")';
    const rule = {
      action: 'deny',
      condition_expression: expression,
      is_enabled: true,
    };
    const el = await fixture<ToolRuleEditor>(
      html`<tool-rule-editor
        .open=${true}
        .rule=${rule}
        .features=${{}}
      ></tool-rule-editor>`
    );
    const editor = el as any;
    const draft = editor._draftForTest();
    expect(draft.condition_expression).to.equal(expression);
    expect(
      el.shadowRoot!.querySelector('.preserved-condition')!.textContent
    ).to.contain(expression);
    let form;
    el.addEventListener('save-rule', (event) => {
      form = (event as CustomEvent).detail.formData;
    });
    editor._action = 'allow';
    editor._handleSave();
    expect(form).to.include({
      action: 'allow',
      condition_expression: expression,
    });
    editor._simpleField = 'id';
    editor._simpleValue = 'prior';
    editor.rule = { ...rule, condition_expression: null };
    editor._initForm();
    expect(editor._draftForTest().condition_expression).to.equal(null);
  });

  for (const expression of ['TRUE', "record_id == 'preview'"]) {
    it(`keeps the saved simple evaluator for ${expression} on action-only edits`, async () => {
      const rule = {
        action: 'deny',
        condition_expression: expression,
        condition_type: 'simple',
        is_enabled: true,
      };
      const el = await fixture<ToolRuleEditor>(
        html`<tool-rule-editor
          .open=${true}
          .rule=${rule}
          .features=${{}}
        ></tool-rule-editor>`
      );
      const editor = el as any;
      editor._action = 'allow';
      const expected = {
        condition_expression: expression,
        condition_type: 'simple',
      };
      expect(editor._draftForTest()).to.include(expected);
      let form;
      el.addEventListener('save-rule', (event) => {
        form = (event as CustomEvent).detail.formData;
      });
      editor._handleSave();
      expect(form).to.include(expected);
    });
  }

  it('can edit a quoted single comparison and keeps its spelling until the condition changes', async () => {
    const rule = {
      action: 'deny',
      condition_expression: "args.id=='preview'",
      condition_type: 'simple',
      is_enabled: true,
    };
    const el = await fixture<ToolRuleEditor>(
      html`<tool-rule-editor
        .open=${true}
        .rule=${rule}
        .features=${{}}
      ></tool-rule-editor>`
    );
    const editor = el as any;
    expect(el.shadowRoot!.querySelector('.simple-condition')).to.exist;
    expect(editor._draftForTest().condition_expression).to.equal(
      rule.condition_expression
    );
    editor._simpleValue = 'updated';
    expect(editor._draftForTest().condition_expression).to.equal(
      'args.id == "updated"'
    );
  });

  it('passes the unsaved condition to the testing panel', async () => {
    const el = await fixture<ToolRuleEditor>(
      html`<tool-rule-editor
        .open=${true}
        .toolName=${'read_file'}
        .features=${{ policy_simulation: true }}
      ></tool-rule-editor>`
    );
    expect(el.shadowRoot!.querySelector('policy-simulator')).to.equal(null);
    (el as any)._simpleField = 'name';
    (el as any)._simpleValue = 'example';
    await el.updateComplete;
    const panel = el.shadowRoot!.querySelector('policy-simulator') as any;
    expect(panel.draftRule.condition_expression).to.equal(
      'args.name == "example"'
    );
    expect(panel.toolName).to.equal('read_file');
    expect(panel.draftRule.action).to.equal('require_approval');
    expect(panel.shadowRoot).to.equal(null);
  });
});
