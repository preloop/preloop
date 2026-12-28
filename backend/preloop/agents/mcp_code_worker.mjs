// One invocation per container. No host objects or callbacks enter the realm.
// vm limits the API. Docker and the gateway enforce isolation and budgets.
import { createInterface } from 'node:readline';
import { createContext, runInContext } from 'node:vm';

const realm = createContext(Object.create(null), {
  codeGeneration: { strings: false, wasm: false },
  microtaskMode: 'afterEvaluate',
});
const evaluate = (source) => runInContext(source, realm);
const bootstrap = `
  'use strict';
  let pending = [], result, failed = false;
  const tools = Object.freeze({
    propose: (id, args) => new Promise(resolve =>
      pending.push({id: 'propose:' + id, args, resolve: () => resolve(undefined)})),
    call: (id, args) => new Promise(resolve => pending.push({id, args, resolve})),
  });
  async function start(fn, inputs) {
    try {
      if (typeof fn !== 'function' ||
          Object.prototype.toString.call(fn) !== '[object AsyncFunction]') {
        failed = true;
        return;
      }
      const value = await fn(tools, inputs);
      result = {type: 'done', value};
    } catch { failed = true; }
  }
  function next() {
    if (!failed && pending.length) {
      const {id, args} = pending[0];
      return JSON.stringify({type: 'call', id, args});
    }
    if (!failed && result && result.value !== undefined) return JSON.stringify(result);
    return JSON.stringify({type: 'error'});
  }
`;

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
let first = true;
for await (const line of input) {
  const request = JSON.parse(line);
  if (request.v !== 1) process.exit(1);
  let frame;
  try {
    if (first) {
      evaluate(bootstrap);
      const encoded = JSON.stringify(JSON.stringify(request.inputs ?? {}));
      evaluate(`"use strict"; start((\n${request.source}\n), JSON.parse(${encoded})); void 0;`);
      first = false;
    } else {
      // Parse in the guest so even "__proto__" is just JSON data.
      const encoded = JSON.stringify(JSON.stringify(request.value));
      evaluate(`pending.shift().resolve(JSON.parse(${encoded})); void 0;`);
    }
    const message = evaluate('next()');
    if (typeof message !== 'string') throw new Error();
    frame = JSON.parse(message);
  } catch {
    frame = { type: 'error' };
  }
  process.stdout.write(JSON.stringify({ ...frame, v: 1, handle: request.handle }) + '\n');
  if (frame.type !== 'call') break;
}
