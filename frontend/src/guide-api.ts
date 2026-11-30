/**
 * The signed-in user's Overview guide state: the intent the get-started
 * wizard recorded and what was skipped or hidden in Next steps.
 *
 * A server without the endpoint answers 404; both calls then resolve to
 * `null` and the console falls back to the browser-only behaviour.
 */
import { extractErrorMessage, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type { GuideIntent } from './utils/guide-steps';

export interface GuidePreference {
  intent: GuideIntent | null;
  welcome_dismissed: boolean;
  next_steps_hidden: boolean;
  /** Step id -> the fingerprint the step had when it was skipped. */
  skipped_steps: Record<string, string>;
  legacy_migrated: boolean;
  /** The account's Delivery Report is on; null without `view_flows`. */
  delivery_report_enabled: boolean | null;
}

export interface GuidePreferenceUpdate {
  intent: GuideIntent | null;
  welcome_dismissed: boolean;
  next_steps_hidden: boolean;
  /** Replaces the whole map. */
  skipped_steps: Record<string, string>;
  legacy_migrated: boolean;
}

const PATH = `${REST_API_PREFIX}/guide/me`;

async function parse(response: Response): Promise<GuidePreference | null> {
  if (response.status === 404) return null;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(
      extractErrorMessage(body, 'Could not load or save the guide state.')
    );
  }
  return body as GuidePreference;
}

/** The caller's guide state, or `null` when this server has no guide. */
export async function getGuidePreference(): Promise<GuidePreference | null> {
  return parse(await fetchWithAuth(PATH));
}

/** Send only the keys that changed; `null` when this server has no guide. */
export async function updateGuidePreference(
  patch: Partial<GuidePreferenceUpdate>
): Promise<GuidePreference | null> {
  return parse(
    await fetchWithAuth(PATH, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    })
  );
}
