import { expect } from '@open-wc/testing';
import type { ApprovalEditForm } from '../types';
import {
  changesOf,
  fieldsOf,
  namesInWords,
  readField,
  shownValue,
  textOf,
} from './argument-edit';

const form = (
  args: Record<string, unknown>,
  properties: Record<string, unknown> = {},
  extra: Partial<ApprovalEditForm> = {}
): ApprovalEditForm => ({
  request_id: 'r',
  arguments_version: 0,
  arguments: args,
  schema: { type: 'object', properties, required: Object.keys(args) },
  ...extra,
});

const only = (value: unknown, schema: Record<string, unknown> = {}) =>
  fieldsOf(form({ x: value }, { x: schema }))[0];

describe('the fields of a held call', () => {
  it('follows the type in the tool definition', () => {
    const kinds = (value: unknown, schema: Record<string, unknown>) =>
      only(value, schema).kind;
    expect(kinds('a', { type: 'string' })).to.equal('text');
    expect(kinds(1, { type: 'integer' })).to.equal('integer');
    expect(kinds(1, { type: 'number' })).to.equal('number');
    expect(kinds(true, { type: 'boolean' })).to.equal('boolean');
    expect(kinds('b', { enum: ['a', 'b'] })).to.equal('choice');
    expect(kinds(['a'], { type: 'array' })).to.equal('json');
    expect(kinds('a', { type: ['string', 'null'] })).to.equal('text');
    expect(
      kinds(null, { anyOf: [{ type: 'number' }, { type: 'null' }] })
    ).to.equal('number');
    // Two real types: the type of the value. Not allowed there: exact JSON.
    expect(kinds('a', { type: ['string', 'number'] })).to.equal('text');
    expect(kinds(5, { type: ['string', 'number'] })).to.equal('number');
    expect(kinds('12', { type: 'number' })).to.equal('json');
    expect(kinds('a', {})).to.equal('text');
  });

  it('gives a long text more than one line', () => {
    expect(only('short', { type: 'string' }).long).to.equal(false);
    expect(only('two\nlines', { type: 'string' }).long).to.equal(true);
    expect(only('x'.repeat(61), { type: 'string' }).long).to.equal(true);
    expect(
      fieldsOf(form({ body: 'Hi' }, { body: { type: 'string' } }))[0].long
    ).to.equal(true);
  });

  it('takes any name as a plain name', () => {
    const args = JSON.parse('{"__proto__": "a", "constructor": "b"}');
    const fields = fieldsOf(form(args));
    expect(fields.map(({ name }) => name)).to.deep.equal([
      '__proto__',
      'constructor',
    ]);
    const texts = Object.create(null);
    texts['__proto__'] = 'c';
    const { edited, names } = changesOf(fields, texts);
    expect(names).to.deep.equal(['__proto__']);
    expect(JSON.stringify(edited)).to.equal('{"__proto__":"c"}');
  });

  it('reads an untouched field as unchanged, whatever its line ends are', () => {
    for (const value of ['a\r\nb', 'a\rb', '', null, 5, { b: 1, a: [2] }]) {
      const field = only(value, {});
      expect(changesOf([field], { x: textOf(field) }).names).to.deep.equal([]);
    }
  });

  it('keeps Windows line ends in an edited text', () => {
    const field = only('Dear Jane,\r\nthanks.', { type: 'string' });
    expect(readField(field, 'Dear John,\nthanks.')).to.equal(
      'Dear John,\r\nthanks.'
    );
  });

  it('reads numbers strictly', () => {
    const number = only(1.5, { type: 'number' });
    expect(readField(number, ' 120.50 ')).to.equal(120.5);
    expect(readField(number, '1e3')).to.equal(1000);
    for (const text of ['', '1,000', '0x10', 'Infinity', 'ten', '1 2'])
      expect(() => readField(number, text), text).to.throw('Enter a number');
    expect(() => readField(number, '9007199254740993')).to.throw('too long');
    const whole = only(1, { type: 'integer' });
    expect(() => readField(whole, '1.5')).to.throw('whole number');
  });

  it('reads JSON and says what is wrong with it', () => {
    const field = only({ a: 1 }, { type: 'object' });
    expect(readField(field, '{"a": 2}')).to.deep.equal({ a: 2 });
    expect(() => readField(field, '{a: 2}')).to.throw('not valid JSON');
    expect(() => readField(field, '{"a": 9007199254740993}')).to.throw(
      'too long'
    );
  });

  it('returns the value of a choice with its own type', () => {
    const field = only(2, { enum: [1, 2, '2'] });
    expect(textOf(field)).to.equal('1');
    expect(readField(field, '2')).to.equal('2');
    expect(() => readField(field, '')).to.throw('Choose');
  });

  it('keeps an empty text apart from no value', () => {
    expect(readField(only('a', { type: 'string' }), '')).to.equal('');
    const maybe = { type: ['number', 'null'] };
    expect(readField(only(4, maybe), '')).to.equal(null);
    expect(shownValue('')).to.equal('empty');
    expect(shownValue(null)).to.equal('no value');
    expect(shownValue(undefined)).to.equal('not set');
  });

  it('collects changes, removals and errors, and leaves fixed fields alone', () => {
    const fields = fieldsOf(
      form(
        { to: 'a@example.com', amount: 5, note: 'x', id: 1 },
        {
          to: { type: 'string' },
          amount: { type: 'number' },
          note: { type: 'string' },
          id: { type: 'integer' },
          cc: { type: 'string' },
        },
        { fixed: { id: 'Too long.' } }
      )
    );
    const result = changesOf(fields, {
      to: 'jane@example.com',
      amount: 'five',
      note: null,
      id: '2',
      cc: null,
    });
    expect(result.edited).to.deep.equal({ to: 'jane@example.com' });
    expect(result.removed).to.deep.equal(['note']);
    expect(Object.keys(result.errors)).to.deep.equal(['amount']);
    expect(result.names).to.deep.equal(['to', 'amount', 'note']);
  });

  it('writes out hidden characters and shortens long lists of names', () => {
    expect(shownValue('a\u202eb')).to.equal('a\\u{202E}b');
    expect(namesInWords(['to'])).to.equal('to');
    expect(namesInWords(['to', 'cc'])).to.equal('to and cc');
    expect(namesInWords(['a', 'b', 'c', 'd'])).to.equal('a, b and 2 more');
  });
});
