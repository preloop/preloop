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

/**
 * What the followers use once the account has no default of its own.
 *
 * The server does not say which built-in model it would pick while the account
 * has a default, so only a single one is named.
 */
export function afterRemoval(kind: string, builtIn: string[]): string {
  const llm = kind === 'llm';
  const followers = llm
    ? 'Flows that follow the default'
    : 'Audio requests that follow the default';
  if (builtIn.length)
    return `${followers} will use ${
      builtIn.length === 1
        ? 'the built-in model ' + builtIn[0]
        : 'the built-in default model'
    } on their next run.`;
  return (
    `Nothing is the default until you choose one. ${followers} have none until then.` +
    (llm
      ? ' Preloop’s own summaries and checks may use another model with a stored key.'
      : '')
  );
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
    html`<p>
        Visible flows without a pinned model ·
        ${impact.flows.map((flow) => flow.name).join(', ') || 'None listed'}${impact.truncated ? ' · More may be affected' : ''}
      </p>
      <p>
        ${afterRemoval(target.kind, builtIn)} Pinned flows keep their model.
      </p>`,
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
