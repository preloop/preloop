/** Scoped action discovery for the new console. No reads at module import. */
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';

type Schema = Record<string, unknown>;

export interface ActionBinding {
  apply: string;
  operation_id: string;
  status: 'existing' | 'plugin-client' | 'new';
  requires: string[];
  body_fields: string[];
  query_fields: string[];
}

export interface Action extends ActionBinding {
  id: string;
  title: string;
  phrases: string[];
  aliases: string[];
  sources: string[];
  permission: string;
  inputs: Schema & {
    properties: Record<string, Schema>;
    required: string[];
    additionalProperties: false;
  };
  preview: { sentence: string; what_this_allows: boolean };
  addable: boolean;
  held_for_agent: boolean;
  related: ActionBinding[];
  undo: {
    target: string;
    seconds: number | null;
    until_accepted: boolean;
    condition: string | null;
  }[];
}

export interface ActionCatalogue {
  version: 2;
  visibility_revision: string;
  $defs: Record<string, Schema>;
  actions: Action[];
}

export interface ActionScope {
  newConsole: boolean;
  signedInPerson: string;
  effectivePerson: string;
  account: string;
  scope: string;
  accessRevision: string;
}

interface Snapshot {
  catalogue: ActionCatalogue;
  fetchedAt: number;
}

interface CatalogueRead {
  cached?: Snapshot;
  refreshed: Promise<Snapshot | undefined>;
}

/** One active scope per frame. Clear on sign-out, switch or access loss. */
export class ActionCatalogueStore {
  private key?: string;
  private snapshot?: Snapshot;
  private pending?: CatalogueRead['refreshed'];
  private controller?: AbortController;

  /** A transient refresh failure can leave the last authorized hit usable. */
  get current(): ActionCatalogue | undefined {
    return this.snapshot?.catalogue;
  }

  clear(): void {
    this.controller?.abort();
    this.controller = undefined;
    this.key = undefined;
    this.pending = undefined;
    this.snapshot = undefined;
  }

  /** Return the scoped hit immediately and coalesce concurrent revalidations. */
  read(scope: ActionScope | null): CatalogueRead {
    if (!scope?.newConsole) {
      this.clear();
      return { refreshed: Promise.resolve(undefined) };
    }
    const key = JSON.stringify([
      scope.signedInPerson,
      scope.effectivePerson,
      scope.account,
      scope.scope,
      scope.accessRevision,
    ]);
    if (key !== this.key) {
      this.clear();
      this.key = key;
    }
    if (!this.pending) {
      this.controller = new AbortController();
      this.pending = this.refresh(this.controller.signal);
    }
    return { cached: this.snapshot, refreshed: this.pending };
  }

  private async refresh(signal: AbortSignal): CatalogueRead['refreshed'] {
    try {
      const response = await fetchWithAuth(REST_API_PREFIX + '/actions', {
        signal,
        passive: true,
      });
      if (signal.aborted) return;
      if (!response.ok) {
        if ([401, 403, 404].includes(response.status))
          this.snapshot = undefined;
        throw new Error('Could not load available actions.');
      }
      const catalogue: ActionCatalogue = await response.json();
      if (signal.aborted) return;
      if (
        catalogue.version !== 2 ||
        !catalogue.visibility_revision ||
        !Array.isArray(catalogue.actions)
      ) {
        this.snapshot = undefined;
        throw new Error('Unsupported action catalogue.');
      }
      this.snapshot = { catalogue, fetchedAt: Date.now() };
      return this.snapshot;
    } catch (error) {
      if (!signal.aborted) throw error;
    } finally {
      if (!signal.aborted) this.pending = undefined;
    }
  }
}

/** Only server-projected aliases are valid for this membership. */
export function resolveAction(
  catalogue: ActionCatalogue,
  name: string
): Action | undefined {
  return catalogue.actions.find(
    (action) => action.id === name || action.aliases.includes(name)
  );
}

export function addableActions(catalogue: ActionCatalogue): Action[] {
  return catalogue.actions.filter((action) => action.addable);
}

function normalize(text: string): string {
  return text.toLowerCase().trim().replace(/\s+/g, ' ');
}

/** Return every match so ambiguous requests can offer a choice without a model. */
export function findActions(
  catalogue: ActionCatalogue,
  text: string
): Action[] {
  const query = normalize(text);
  if (!query) return [];
  return catalogue.actions.filter((action) =>
    [action.title, ...action.phrases].some((phrase) =>
      normalize(phrase).includes(query)
    )
  );
}
