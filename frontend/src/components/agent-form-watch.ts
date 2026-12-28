/**
 * Notice when a form the Preloop agent opened is gone again.
 *
 * The card in the conversation must not speak of a draft the person already
 * cancelled. A form counts as closed once it was on the screen and neither it
 * nor any dialog or form page is there any more: a review step inside the same
 * dialog hides the fields and is not the end of it.
 */
import { openForm, restoredForm } from './agent-fill';
import { formInProgress } from './agent-suggestion';

const LOOK_EVERY_MS = 400;

let timer: number | undefined;

export function stopFormWatch(): void {
  window.clearTimeout(timer);
  timer = undefined;
}

/** Call `closed` once, when the form was open and is gone. */
export function watchForm(form: string, closed: () => void): void {
  stopFormWatch();
  let seen = false;
  const look = (): void => {
    if (openForm(form) || restoredForm(form)) seen = true;
    else if (seen && !formInProgress()) {
      timer = undefined;
      closed();
      return;
    }
    timer = window.setTimeout(look, LOOK_EVERY_MS);
  };
  look();
}
