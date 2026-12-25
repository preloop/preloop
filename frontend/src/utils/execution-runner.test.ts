import { expect } from '@open-wc/testing';
import { render } from 'lit';
import { renderExecutionRunner } from './execution-presentation';

it('keeps the words of the runner apart, wherever it is drawn', () => {
  const box = document.createElement('div');
  render(
    renderExecutionRunner({ kind: 'private', name: 'build-1', pool: 'linux' }),
    box
  );
  expect(box.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
    'build-1 Private linux'
  );
});
