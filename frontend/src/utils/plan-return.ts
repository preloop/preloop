import { announcePlanChange, type OutcomeChoice } from '../console-plan-api';
import { currentConsoleSession } from '../console-session';
import { Router } from '../router';

/**
 * A plan step opens its dialog on another page. The step's outcome travels in
 * the address (`plan=approve`), so closing the dialog can lead back to it.
 */
const KEPT = 'preloop.console.planReturn';
const OUTCOMES: readonly OutcomeChoice[] = [
  'approve',
  'review',
  'govern',
  'automate',
];

function outcome(value: string | null): OutcomeChoice | '' {
  return OUTCOMES.find((choice) => choice === value) ?? '';
}

/** The outcome whose plan opened this address, or nothing. */
export function planParam(href = location.href): OutcomeChoice | '' {
  return outcome(new URL(href, location.href).searchParams.get('plan'));
}

function kept(): OutcomeChoice | '' {
  try {
    return outcome(sessionStorage.getItem(KEPT));
  } catch {
    return '';
  }
}

/** Provider sign-in leaves the page and comes back without the address. */
export function keepPlanReturn(): void {
  try {
    const plan = planParam();
    if (plan) sessionStorage.setItem(KEPT, plan);
    else sessionStorage.removeItem(KEPT);
  } catch {
    // Without storage the person returns to the list, as before.
  }
}

export function forgetPlanReturn(): void {
  try {
    sessionStorage.removeItem(KEPT);
  } catch {
    // Nothing was kept.
  }
}

/** The plan a dialog belongs to; `resumed` also reads the kept one. */
export function planOf(resumed = false): OutcomeChoice | '' {
  return planParam() || (resumed ? kept() : '');
}

/** Keep the plan on a link to the next step. */
export function withPlan(href: string, resumed = false): string {
  const plan = planOf(resumed);
  if (!plan) return href;
  return `${href}${href.includes('?') ? '&' : '?'}plan=${plan}`;
}

/**
 * Open the plan again after its dialog closed. Returns false when the dialog
 * was not opened from a plan; the caller then stays on its page.
 */
export function backToPlan(resumed = false): boolean {
  const plan = planOf(resumed);
  if (!plan) return false;
  forgetPlanReturn();
  announcePlanChange(currentConsoleSession()?.cache);
  const path = '/console?outcome=' + plan;
  if (!Router.go(path)) {
    history.pushState(null, '', path);
    window.dispatchEvent(new PopStateEvent('popstate'));
  }
  return true;
}
