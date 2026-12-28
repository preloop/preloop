import { expect } from '@open-wc/testing';
import {
  deliberatePressesOnly,
  ignoreHeldKeys,
  typingRun,
} from './deliberate-press';

describe('deliberate presses', () => {
  let host: HTMLElement;
  let presses: string[];
  const button = () => host.querySelector('button')!;
  beforeEach(() => {
    presses = [];
    host = document.createElement('div');
    host.innerHTML = '<button>Approve</button><textarea></textarea>';
    document.body.append(host);
    button().addEventListener('click', () => presses.push('click'));
    host.addEventListener('keydown', (event) => presses.push(event.key));
  });
  afterEach(() => host.remove());

  const key = (
    target: Element,
    name: string,
    repeat: boolean
  ): KeyboardEvent => {
    const event = new KeyboardEvent('keydown', {
      key: name,
      repeat,
      bubbles: true,
      composed: true,
      cancelable: true,
    });
    target.dispatchEvent(event);
    return event;
  };

  it('drops the repeats of a held Enter or Space on a control', () => {
    ignoreHeldKeys(host);
    expect(key(button(), 'Enter', false).defaultPrevented).to.equal(false);
    expect(key(button(), 'Enter', true).defaultPrevented).to.equal(true);
    expect(key(button(), ' ', true).defaultPrevented).to.equal(true);
    expect(presses).to.deep.equal(['Enter']);
  });

  it('leaves held arrows and held keys in a text alone', () => {
    ignoreHeldKeys(host);
    key(button(), 'ArrowDown', true);
    const enter = key(host.querySelector('textarea')!, 'Enter', true);
    expect(enter.defaultPrevented).to.equal(false);
    expect(presses).to.deep.equal(['ArrowDown', 'Enter']);
  });

  it('takes the first click of a double click, and no more', () => {
    deliberatePressesOnly(host);
    for (const detail of [1, 2, 3])
      button().dispatchEvent(
        new MouseEvent('click', { detail, bubbles: true, cancelable: true })
      );
    // A press from the keyboard or from code has no click count.
    button().click();
    expect(presses).to.deep.equal(['click', 'click']);
  });

  it('treats keys after a field went away as text until a pause', () => {
    let field = true;
    const typing = typingRun(() => field);
    const press = (name: string) =>
      typing(new KeyboardEvent('keydown', { key: name }));
    expect(press('b')).to.equal(true);
    field = false;
    expect(press('j')).to.equal(true);
    // Leaving on purpose ends the text.
    expect(press('Escape')).to.equal(true);
    expect(press('j')).to.equal(false);
  });
});
