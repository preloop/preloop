import { html, render } from 'lit';
import { getAIModel, getAIModels, updateAIModel } from '../../api';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import type { AIModel, AIModelUsedByResponse } from '../../types';
import { readModel } from './model-data';

/** The model whose default is changed. An account has one default per kind. */
export interface DefaultTarget {
  id: string;
  name: string;
  kind: string;
}

/** Who follows the default now, and the built-in models that can take over. */
export interface DefaultRemoval {
  impact: AIModelUsedByResponse;
  builtIn: string[];
}

const kindOf = (model: AIModel): string => model.model_kind || 'llm';

/** The consumers a change of default reaches, as "Set default" previews them. */
export function readDefaultFollowers(
  id: string,
  signal: AbortSignal
): Promise<AIModelUsedByResponse> {
  return readModel(
    '/' + encodeURIComponent(id) + '/used-by?following_default=true',
    signal
  );
}

/** Names of the deployment's built-in models of this kind. */
export async function readBuiltIn(kind: string): Promise<string[]> {
  const models = await getAIModels({ includeExecutorEligibility: false });
  return models
    .filter((model) => model.is_built_in && kindOf(model) === kind)
    .map((model) => model.name);
}

/** Who follows the default. The server lists flows, never audio callers. */
export function defaultFollowers(
  kind: string,
  impact: AIModelUsedByResponse
): string {
  if (kind !== 'llm') return 'Audio requests that do not name a model';
  const names = impact.flows.map((flow) => flow.name).join(', ');
  return `Visible flows without a pinned model · ${names || 'None listed'}${
    impact.truncated ? ' · More may be affected' : ''
  }`;
}

/**
 * What the followers use once the account has no default of its own.
 *
 * A built-in model takes over only when the deployment marks it as default,
 * and the server hides that mark while the account has its own default. So
 * this states the condition. The message after the change states the result.
 */
export function afterRemoval(kind: string, builtIn: string[]): string {
  const llm = kind === 'llm';
  const nothing = 'nothing is the default until you choose one.';
  const next = builtIn.length
    ? `If the deployment’s default is ${
        builtIn.length === 1
          ? 'its built-in model ' + builtIn[0]
          : 'one of its built-in models'
      }, they use that next. Otherwise ${nothing}`
    : 'N' + nothing.slice(1);
  return `${next} ${
    llm
      ? 'Preloop’s own summaries and checks may then use another model with a stored key. Pinned flows keep their model.'
      : 'Without a default, audio requests work only while the account has exactly one model of this kind.'
  }`;
}

async function currentDefault(kind: string): Promise<AIModel | undefined> {
  const models = await getAIModels({
    defaultOnly: true,
    includeExecutorEligibility: false,
  });
  return models.find((model) => kindOf(model) === kind);
}

/**
 * Clear the default and read the model again. Says what is used instead.
 *
 * @throws When the server does not confirm that it is no longer the default.
 */
export async function removeDefault(target: DefaultTarget): Promise<string> {
  await updateAIModel(target.id, { is_default: false }, true);
  if ((await getAIModel(target.id)).is_default)
    throw new Error('The model is still the default.');
  const done = target.name + ' is no longer the default.';
  try {
    const next = await currentDefault(target.kind);
    return next
      ? `${done} ${next.name} is used instead.`
      : done + ' Nothing is the default until you choose one.';
  } catch {
    // The removal is confirmed. Only what follows it is not known.
    return done;
  }
}

/** Undo a removal, unless someone has chosen another default meanwhile. */
export async function restoreDefault(target: DefaultTarget): Promise<string> {
  const now = await currentDefault(target.kind);
  if (now && !now.is_built_in && now.id !== target.id)
    return `${now.name} was made the default meanwhile. It stays the default.`;
  await updateAIModel(target.id, { is_default: true }, true);
  if (!(await getAIModel(target.id)).is_default)
    throw new Error('The model is not the default.');
  return target.name + ' is the default again.';
}

const unconfirmed =
  'Could not confirm the change. Check the current state and try again.';

/** Review, apply and offer Undo, for pages without a review of their own. */
export async function reviewDefaultRemoval(
  target: DefaultTarget,
  signal: AbortSignal,
  changed: () => unknown
): Promise<void> {
  let removal: DefaultRemoval;
  try {
    const [impact, builtIn] = await Promise.all([
      readDefaultFollowers(target.id, signal),
      readBuiltIn(target.kind),
    ]);
    removal = { impact, builtIn };
  } catch {
    if (!signal.aborted)
      showToast(
        'Could not check what follows the default. Try again.',
        'danger'
      );
    return;
  }
  const { impact, builtIn } = removal;
  const content = document.createElement('div');
  content.style.overflowWrap = 'anywhere';
  render(
    html`<p>${defaultFollowers(target.kind, impact)}</p>
      <p>${afterRemoval(target.kind, builtIn)}</p>`,
    content
  );
  const confirmed = await confirmDialog({
    title: 'Remove default?',
    message: target.name + ' stops being the account default.',
    content,
    confirmLabel: 'Remove default',
    signal,
  });
  if (!confirmed || signal.aborted) return;
  try {
    showToast(await removeDefault(target), 'success', {
      label: 'Undo',
      onClick: () =>
        void restoreDefault(target)
          .then(
            (message) => showToast(message, 'success'),
            () => showToast(unconfirmed, 'danger')
          )
          .then(changed),
    });
  } catch {
    showToast(unconfirmed, 'danger');
  }
  changed();
}
