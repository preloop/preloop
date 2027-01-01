/**
 * The Sensitive data tab writes only the `sensitive_data` block. These
 * tests pin the YAML a form produces, that loading it back gives the same
 * form, and that keys and rules the form does not know survive a save.
 */
import { expect } from '@open-wc/testing';
import { parse } from 'yaml';
import {
  blockToForm,
  emptyForm,
  formErrors,
  formToBlock,
  isValidJsonPath,
  readSensitiveData,
  rekeyType,
  storedForm,
  summarize,
  withSensitiveData,
  scannedTypes,
} from './sensitive-data-policy';

describe('sensitive-data-policy', () => {
  it('turns a checked type and action into one console rule', () => {
    const form = emptyForm();
    form.types.email = 'redact';
    form.types.credit_card = 'deny';
    form.types.iban = 'deny';
    expect(formToBlock(form, undefined)).to.deep.equal({
      rules: [
        {
          id: 'console-deny',
          on: ['model.request', 'model.response', 'tool.args', 'tool.result'],
          types: ['credit_card', 'iban'],
          action: 'deny',
        },
        {
          id: 'console-redact',
          on: ['model.request', 'model.response', 'tool.args', 'tool.result'],
          types: ['email'],
          action: 'redact',
        },
      ],
    });
  });

  it('writes scope, locales, patterns, keywords and reference-only entries', () => {
    const form = emptyForm();
    form.types.national_id = 'notify';
    form.locales = ['de'];
    form.customPatterns = [{ name: 'employee_id', regex: 'EMP-\\d{6}' }];
    form.keywords = [{ name: 'codenames', terms: [' Bluebird', 'Nightjar '] }];
    form.scopeMode = 'targets';
    form.scope = {
      agents: ['agent-1'],
      tools: ['get_patient_record'],
      servers: [],
    };
    form.on = ['tool.args'];
    form.referenceOnly = [
      {
        id: 'patient-tools',
        scope: { agents: [], tools: ['get_patient_record'], servers: ['ehr'] },
        keepFields: ['$.consent_id', ''],
        approverView: 'original_until_decided',
      },
    ];
    expect(formToBlock(form, undefined)).to.deep.equal({
      detectors: {
        locales: ['de'],
        custom_patterns: [{ name: 'employee_id', regex: 'EMP-\\d{6}' }],
        keywords: [{ name: 'codenames', terms: ['Bluebird', 'Nightjar'] }],
      },
      rules: [
        {
          id: 'console-notify',
          on: ['tool.args'],
          types: ['national_id'],
          action: 'notify',
          scope: { agents: ['agent-1'], tools: ['get_patient_record'] },
        },
      ],
      reference_only: [
        {
          id: 'patient-tools',
          scope: { tools: ['get_patient_record'], servers: ['ehr'] },
          keep_fields: ['$.consent_id'],
          approver_view: 'original_until_decided',
        },
      ],
    });
  });

  it('round trips a stored block and keeps fields it does not show', () => {
    const stored = {
      future_setting: { level: 3 },
      detectors: {
        types: ['email'],
        medical_record_number_pattern: '\\d{8}',
        custom_patterns: [{ name: 'emp', regex: 'E\\d+', flags: ['i'] }],
      },
      rules: [
        {
          id: 'console-redact',
          on: ['tool.args'],
          types: ['email'],
          action: 'redact',
          redact_upstream: true,
          detector_timeout_ms: 900,
          scope: { agents: ['a1'] },
        },
        { id: 'hand-written', on: ['tool.result'], action: 'deny', extra: 1 },
      ],
      reference_only: [
        {
          id: 'refs',
          scope: { tools: ['t'] },
          keep_fields: ['$.id'],
          approver_view: 'redacted',
          salt_hint: 'x',
        },
      ],
    };
    const form = blockToForm(stored);
    expect(form.types).to.deep.equal({ email: 'redact' });
    expect(form.on).to.deep.equal(['tool.args']);
    expect(form.scopeMode).to.equal('agents');
    expect(form.scope.agents).to.deep.equal(['a1']);
    expect(form.customPatterns).to.deep.equal([
      { name: 'emp', regex: 'E\\d+' },
    ]);
    expect(form.referenceOnly[0].keepFields).to.deep.equal(['$.id']);
    expect(formToBlock(form, stored)).to.deep.equal(stored);
  });

  it('leaves the default approver view out unless it was written', () => {
    const form = emptyForm();
    form.referenceOnly = [
      {
        id: 'refs',
        scope: { agents: [], tools: ['t'], servers: [] },
        keepFields: [],
        approverView: 'redacted',
      },
    ];
    expect(formToBlock(form, undefined)).to.deep.equal({
      reference_only: [{ id: 'refs', scope: { tools: ['t'] } }],
    });
    form.referenceOnly[0].keepFields = Array.from(
      { length: 33 },
      (_, i) => `$.f${i}`
    );
    expect(formErrors(form)['ref-0-fields']).to.equal(
      'Keep at most 32 fields per entry.'
    );
  });

  it('drops the console rule when its last type is unchecked', () => {
    const stored = {
      rules: [
        {
          id: 'console-redact',
          on: ['tool.args'],
          types: ['email'],
          action: 'redact',
        },
      ],
    };
    const form = blockToForm(stored);
    delete form.types.email;
    expect(formToBlock(form, stored)).to.equal(null);
  });

  it('replaces only the sensitive_data key of the policy document', () => {
    const policy =
      'version: "1.0"\n# keep me\ntools: []\nsensitive_data:\n  rules: []\n';
    const out = withSensitiveData(policy, {
      rules: [{ id: 'console-redact' }],
    });
    expect(out).to.contain('# keep me');
    expect(parse(out)).to.deep.equal({
      version: '1.0',
      tools: [],
      sensitive_data: { rules: [{ id: 'console-redact' }] },
    });
    expect(readSensitiveData(out)).to.deep.equal({
      rules: [{ id: 'console-redact' }],
    });
    expect(parse(withSensitiveData(policy, null))).to.deep.equal({
      version: '1.0',
      tools: [],
    });
  });

  it('quotes the on key so YAML 1.1 readers do not see a boolean', () => {
    const out = withSensitiveData('version: "1.0"\n', {
      rules: [{ id: 'console-redact', on: ['tool.args'], action: 'redact' }],
    });
    expect(out).to.contain('"on":');
    expect(out).not.to.match(/^\s+on:/m);
  });

  it('accepts the JSON path subset and flags anything else', () => {
    for (const path of [
      '$.consent_id',
      '$.call.id',
      '$.items[0].id',
      '$.a[*]',
      '$result.consent_id',
      '$result.grant.scope',
      '$result.items[0].id',
    ]) {
      expect(isValidJsonPath(path), path).to.equal(true);
    }
    for (const path of [
      'consent_id',
      '$',
      '$result',
      '$results.id',
      'result.id',
      '$..id',
      '$.a b',
      '$.[0]',
      "$['a']",
    ]) {
      expect(isValidJsonPath(path), path).to.equal(false);
    }
    const form = emptyForm();
    form.referenceOnly = [
      {
        id: 'r',
        scope: { agents: [], tools: ['t'], servers: [] },
        keepFields: ['$.ok', 'not a path', '$result.consent_id'],
        approverView: 'redacted',
      },
    ];
    expect(formErrors(form)).to.deep.equal({
      'ref-0-field-1':
        'Use a path like $.consent_id, $.items[0].id or $result.consent_id.',
    });
  });

  it('rejects custom names the server would reject', () => {
    const form = emptyForm();
    const tooLong = `a${'b'.repeat(64)}`;
    const atCap = `a${'b'.repeat(63)}`;
    form.customPatterns = [
      { name: tooLong, regex: 'x' },
      { name: 'email', regex: 'x' },
      { name: 'Email', regex: 'x' },
      { name: atCap, regex: 'x' },
      { name: 'codename', regex: 'x' },
    ];
    form.keywords = [
      { name: 'email', terms: ['x'] },
      { name: 'codename', terms: ['y'] },
    ];
    const errors = formErrors(form, ['email', 'credit_card']);
    expect(errors[`name-0-${tooLong}`]).to.equal(
      `"${tooLong}" must be 1-64 lower case letters, digits and underscores.`
    );
    expect(errors['name-1-email']).to.equal(
      '"email" is a built-in type; pick another name.'
    );
    expect(errors['name-2-Email']).to.equal(
      '"Email" must be 1-64 lower case letters, digits and underscores.'
    );
    expect(errors[`name-3-${atCap}`]).to.equal(undefined);
    expect(errors['name-4-codename']).to.equal(undefined);
    expect(errors['name-5-email']).to.equal(
      '"email" is a built-in type; pick another name.'
    );
    expect(errors['name-6-codename']).to.equal('"codename" is used twice.');
  });

  it('describes the form in plain language', () => {
    const form = emptyForm();
    form.types.credit_card = 'deny';
    form.types.iban = 'deny';
    form.types.email = 'redact';
    form.on = ['tool.args'];
    form.referenceOnly = [
      {
        id: 'r',
        scope: { agents: [], tools: ['get_patient_record'], servers: [] },
        keepFields: ['$.consent_id', '$result.grant_id'],
        approverView: 'redacted',
      },
    ];
    expect(
      summarize(form, {
        credit_card: 'Card number',
        iban: 'IBAN',
        email: 'Email address',
      })
    ).to.equal(
      'Card number and IBAN matches in tool inputs are blocked. ' +
        'Email address matches in tool inputs are stored as [REDACTED:email]. ' +
        'Calls to get_patient_record keep only consent_id and ' +
        'grant_id (from the result) and a fingerprint.'
    );
  });

  it('re-keys a renamed type and drops a cleared one', () => {
    const form = emptyForm();
    form.types.emp = 'redact';
    rekeyType(form, 'emp', 'employee_id');
    expect(form.types).to.deep.equal({ employee_id: 'redact' });
    rekeyType(form, 'employee_id', '  ');
    expect(form.types).to.deep.equal({});
  });

  it('computes the stored form from spans and actions', () => {
    const text = 'mail a@example.com or 555-0100';
    const matches = [
      { type: 'email', start: 5, end: 18 },
      { type: 'phone', start: 22, end: 30 },
    ];
    expect(
      storedForm(text, matches, { email: 'redact', phone: 'notify' })
    ).to.deep.equal({
      blocked: false,
      text: 'mail [REDACTED:email] or 555-0100',
    });
    expect(
      storedForm(text, matches, { email: 'redact', phone: 'deny' }).blocked
    ).to.equal(true);
  });
});

// #2824: hand-written rules are read, never duplicated by the console.
describe('live redaction', () => {
  const stored = (on: string[], live?: boolean) => ({
    rules: [
      {
        id: 'console-redact',
        on,
        types: ['email'],
        action: 'redact',
        ...(live === undefined ? {} : { redact_upstream: live }),
      },
      {
        id: 'by-hand',
        on: ['tool.result'],
        types: ['iban'],
        action: 'redact',
        redact_upstream: true,
      },
    ],
  });
  const redactRule = (block: any) =>
    block.rules.find((rule: any) => rule.id === 'console-redact');

  it('is off by default and written only when chosen', () => {
    const form = emptyForm();
    form.types.email = 'redact';
    form.types.iban = 'deny';
    expect(form.redactLive).to.equal(false);
    expect(JSON.stringify(formToBlock(form, undefined))).not.to.contain(
      'redact_upstream'
    );
    form.redactLive = true;
    const block = formToBlock(form, undefined)!;
    expect(redactRule(block).redact_upstream).to.equal(true);
    expect(
      block.rules.find((rule: any) => rule.id === 'console-deny')
    ).not.to.have.property('redact_upstream');
  });

  it('reads the console rule, not a hand-written one, and keeps both', () => {
    for (const live of [undefined, false, true]) {
      const block = stored(['tool.args', 'tool.result'], live);
      const form = blockToForm(block);
      expect(form.redactLive).to.equal(live === true);
      expect(formToBlock(form, block)).to.deep.equal(block);
    }
  });

  it('keeps destinations only for live result redaction', () => {
    const block = stored(['tool.result'], true);
    const routes = [{ server: 'records', tool: 'send', arguments: ['email'] }];
    redactRule(block).restore_to = routes;
    const form = blockToForm(block);
    expect(form.restoreTo).to.deep.equal(routes);
    expect(formToBlock(form, block)).to.deep.equal(block);
    form.redactLive = false;
    expect(redactRule(formToBlock(form, block))).not.to.have.property(
      'restore_to'
    );
  });

  it('turns off without touching the hand-written rule', () => {
    const block = stored(['tool.args'], true);
    const form = blockToForm(block);
    form.redactLive = false;
    const next = formToBlock(form, block)!;
    expect(redactRule(next)).not.to.have.property('redact_upstream');
    expect(next.rules[1]).to.deep.equal(block.rules[1]);
  });

  it('is never written for model replies alone, which the server refuses', () => {
    const block = stored(['tool.args', 'model.response'], true);
    const form = blockToForm(block);
    form.on = ['model.response'];
    expect(redactRule(formToBlock(form, block))).not.to.have.property(
      'redact_upstream'
    );
  });

  it('says in the summary who gets the placeholder', () => {
    const form = emptyForm();
    form.types.email = 'redact';
    form.on = ['tool.args', 'tool.result', 'model.response'];
    expect(summarize(form)).not.to.contain('placeholder');
    form.redactLive = true;
    expect(summarize(form)).to.contain(
      'The tool and the agent get the placeholder instead of the value.'
    );
    form.on = ['tool.args'];
    expect(summarize(form)).to.contain(
      'The tool gets the placeholder instead of the value.'
    );
  });
});

describe('hand-written rule coverage', () => {
  const block = {
    rules: [
      {
        id: 'mask-mail',
        on: ['tool.result'],
        types: ['email'],
        action: 'redact',
      },
      { id: 'off', enabled: false, types: ['iban'], action: 'deny' },
    ],
  };

  it('records the types enabled hand-written rules cover', () => {
    const form = blockToForm(block);
    expect(form.handWritten).to.deep.equal({
      email: { ruleId: 'mask-mail', action: 'redact' },
    });
    expect(form.types).to.deep.equal({});
  });

  it('never adds a covered type to a console rule', () => {
    const form = blockToForm(block);
    form.types.email = 'notify';
    form.types.iban = 'deny';
    const rules = formToBlock(form, block)!.rules as Array<{
      id: string;
      types?: string[];
    }>;
    expect(rules.map((rule) => rule.id)).to.deep.equal([
      'console-deny',
      'mask-mail',
      'off',
    ]);
    expect(rules[0].types).to.deep.equal(['iban']);
  });
});

describe('scannedTypes', () => {
  it('scans hand-written types whatever their action', () => {
    const form = blockToForm({
      rules: [
        { id: 'ask', types: ['iban'], action: 'require_approval' },
        { id: 'console-notify', types: ['email'], action: 'notify' },
      ],
    });
    expect(scannedTypes(form).sort()).to.deep.equal(['email', 'iban']);
  });
});

describe('Exact tool exceptions', () => {
  it('rejects unfinished tool selections even with an agent selected', () => {
    const form = blockToForm({
      reference_only: [{ id: 'r', scope: { agents: ['agent'] } }],
    });
    const entry = form.referenceOnly[0];
    expect(formErrors(form)['ref-0-scope']).not.to.exist;
    for (const mode of ['targets', 'except'] as const) {
      entry.scopeMode = mode;
      expect(formErrors(form)['ref-0-scope']).to.exist;
    }
    entry.scope.exclude_servers = ['Mail'];
    expect(formErrors(form)['ref-0-scope']).not.to.exist;
  });

  it('keeps distinct scopes on unrelated edits', () => {
    const original = {
      rules: [
        {
          id: 'console-deny',
          types: ['iban'],
          on: ['tool.args'],
          action: 'deny',
        },
        {
          id: 'console-redact',
          types: ['email'],
          on: ['tool.args'],
          action: 'redact',
          scope: { exclude_servers: ['Mail'] },
        },
      ],
    };
    const form = blockToForm(original);
    form.locales = ['de'];
    expect(formToBlock(form, original)?.rules).to.eql(original.rules);
  });
  it('round trips the form and YAML without expanding inventory', () => {
    const form = emptyForm();
    form.types.email = 'redact';
    form.scopeMode = 'except';
    expect(formErrors(form).scope).to.exist;
    form.scope.exclude_tools = [{ server: 'Mail', tool: 'send-email' }];
    const block = formToBlock(form, undefined);
    const loaded = blockToForm(
      readSensitiveData(withSensitiveData("version: '1.0'\n", block))
    );
    expect(loaded.scopeMode).to.equal('except');
    expect(loaded.scope.exclude_tools).to.eql(form.scope.exclude_tools);
    expect(summarize(loaded)).to.contain('All tools except send-email');
    loaded.scopeMode = 'all';
    expect(JSON.stringify(formToBlock(loaded, block))).not.to.contain(
      'exclude_tools'
    );
  });
});
