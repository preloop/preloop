/**
 * What a person typed into a create or edit form, kept in this browser tab.
 *
 * A draft belongs to one person in one account. It is never returned to
 * anybody else, and an explicit sign-out removes it. Keys, passwords and
 * credentials are never written: each form names the fields it keeps, and the
 * values that still look like a secret are left out here.
 */
const PREFIX = 'form-draft:v1:';
const OWNER = 'form-draft-owner:v1';
/** Drafts that a form stores under its own key. */
const FORM_KEYS = ['flow-creation:', 'preloop.rule.v3:'];

/** Shown in place of a value that must not be stored. */
export const LEFT_OUT = '[left out: enter this again]';

/** A restored condition cannot be used before its value is entered again. */
export function complete(condition: string): string {
  if (condition.includes(LEFT_OUT))
    throw new Error(
      'Enter the value again where the condition says it was left out.'
    );
  return condition;
}

const SECRET_NAME = new RegExp(
  '(?:^|_)(?:' +
    'token|(?:access|auth|refresh|bearer|session|id|api)_?tokens?|' +
    '(?:password|passwd|pwd|passphrase|secret|credential|authorization|cookie|' +
    '(?:api|access|secret|private|signing|encryption)_?key|webhook_?url)s?|' +
    'key_material)(?:_(?:value|text|\\d+))?$'
);

/**
 * Whether the name of a field says that its value is a secret. Reads
 * `client_secret`, `clientSecret`, `X-Api-Key` and `headers.authorization`.
 */
export function isSecretName(name: string): boolean {
  const words = name
    .replace(/([a-z\d])([A-Z])/g, '$1_$2')
    .replace(/([A-Z])([A-Z][a-z])/g, '$1_$2')
    .replace(/[^A-Za-z\d]+/g, '_')
    .replace(/_+$/, '')
    .toLowerCase();
  return SECRET_NAME.test(words);
}

/** In `{ field: 'password', value: '…' }` the name is itself a value. */
const NAMES = ['field', 'key', 'name', 'header', 'argument_name'];
const VALUES = ['value', 'values', 'argument', 'text'];

const QUOTED = String.raw`"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'`;
const LIST = String.raw`\[(?:${QUOTED}|[^\]"'])*\]`;
/** A draft is stored while the closing quote or bracket is still missing. */
const LITERAL = String.raw`${LIST}|${QUOTED}|["'[][^\n]*`;
// Lengths are bounded so that a long text stays quick to read.
const PATH = String.raw`(?<![\w-])[A-Za-z_][\w-]{0,63}(?:\.[A-Za-z_][\w-]{0,63}|\[(?:${QUOTED})\]){0,8}`;
/** `args.password == "…"`, `"password": "…"` and `password=…` */
const COMPARED = new RegExp(
  String.raw`(${PATH})(["']?\s*(?:[=!]=|[:=])\s*)(${LITERAL}|(?!args\b)[^\s"',}()[\]]{6,})`,
  'g'
);
/** `args["password"].contains("…")` and `args.password in ["…"]` */
const TESTED = new RegExp(
  String.raw`(${PATH})(\s*\.\s*\w{1,32}\(\s*|\s+in\s+(?=\[))(${LITERAL})`,
  'g'
);
/** `"…" == args.password` */
const REVERSED = new RegExp(
  String.raw`(${QUOTED})(\s*[=!]=\s*|\s+in\s+)(${PATH})`,
  'g'
);

const SECRET_VALUES = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g,
  /\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*/g,
  /\b(?:sk|rk|pk)[-_](?=[\w-]*\d)[\w-]{12,}/g,
  /\b(?:gh[pousr]_|github_pat_|glpat-|xox[abeprs]-|xapp-|npm_|hf_|AIza)[\w-]{10,}/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\b(?:Bearer|Basic)\s+(?=[\w.~+/-]*\d)[\w.~+/-]{12,}=*/gi,
  /https?:\/\/[^\s/:@"']+:[^\s/@"']+@[^\s"']*/gi,
  /https:\/\/(?:hooks\.slack\.com|[\w.-]*discord(?:app)?\.com\/api\/webhooks|[\w.-]*webhook\.office\.com)\/[^\s"']*/gi,
];

export interface DraftOwner {
  person: string;
  account: string | null;
  actingFor: string | null;
}

interface Envelope {
  owner: DraftOwner;
  data: unknown;
  leftOut?: boolean;
}

export interface StoredDraft<T> {
  data: T;
  /** A value looked like a secret and was not kept. */
  leftOut: boolean;
}

/** The signed-in person, or null when the credential cannot say who it is. */
export function draftOwner(
  token: string | null = localStorage.getItem('accessToken')
): DraftOwner | null {
  try {
    const part = token!.split('.')[1];
    const claims = JSON.parse(
      atob(part.replace(/-/g, '+').replace(/_/g, '/'))
    ) as Record<string, unknown>;
    if (typeof claims.sub !== 'string' || !claims.sub) return null;
    return {
      person: claims.sub,
      account: typeof claims.account_id === 'string' ? claims.account_id : null,
      actingFor: claims.impersonated_by ? String(claims.impersonated_by) : null,
    };
  } catch {
    return null;
  }
}

/** The same person, in the same account, acting in the same way. */
export function sameOwner(
  a: DraftOwner | null | undefined,
  b: DraftOwner | null | undefined
): boolean {
  return (
    !!a &&
    !!b &&
    a.person === b.person &&
    a.actingFor === b.actingFor &&
    // An older session may not name its account.
    (a.account === b.account || a.account === null || b.account === null)
  );
}

/** Copy a value without anything that is, or looks like, a secret. */
export function forStorage<T>(value: T): StoredDraft<T> {
  let leftOut = false;
  const copy = (item: unknown): unknown => {
    if (typeof item === 'string') {
      let text = item;
      for (const pattern of SECRET_VALUES)
        text = text.replace(pattern, () => {
          leftOut = true;
          return LEFT_OUT;
        });
      const hide = (literal: string): string => {
        const quote = /^["']/.exec(literal)?.[0] ?? '';
        if (!literal.replace(/[\s"'[\]]/g, '')) return literal;
        leftOut = true;
        return literal.startsWith('[')
          ? `["${LEFT_OUT}"]`
          : quote + LEFT_OUT + quote;
      };
      const hideAfter = (
        whole: string,
        path: string,
        between: string,
        literal: string
      ): string =>
        !isSecretName(path) || literal === LEFT_OUT
          ? whole
          : path + between + hide(literal);
      return text
        .replace(COMPARED, hideAfter)
        .replace(TESTED, hideAfter)
        .replace(REVERSED, (whole, literal, between, path) =>
          isSecretName(path) ? hide(literal) + between + path : whole
        );
    }
    if (Array.isArray(item)) return item.map(copy);
    if (!item || typeof item !== 'object') return item;
    const about = item as Record<string, unknown>;
    const secret = NAMES.some(
      (name) => typeof about[name] === 'string' && isSecretName(about[name])
    );
    return Object.fromEntries(
      Object.entries(item).flatMap(([key, inner]) => {
        // Blank, not a placeholder: the form then asks for the value again.
        if (secret && VALUES.includes(key)) {
          if (inner) leftOut = true;
          return [[key, '']];
        }
        if (!isSecretName(key)) return [[key, copy(inner)]];
        // How an argument of that name is matched is kept, not its text.
        if (inner && typeof inner === 'object' && 'operator' in inner) {
          leftOut = true;
          return [[key, { operator: inner.operator, text: '' }]];
        }
        if (inner) leftOut = true;
        return [];
      })
    );
  };
  const data = copy(value) as T;
  return { data, leftOut };
}

/** An address is kept only when nothing in it can carry a credential. */
export function plainAddress(value: string): string {
  try {
    const url = new URL(value);
    return url.username || url.password || url.search || url.hash ? '' : value;
  } catch {
    return /[?#@]/.test(value) ? '' : value;
  }
}

const keyFor = (kind: string, target: string): string =>
  PREFIX + kind + ':' + target;

/** Store a draft. False when the browser or the credential does not allow it. */
export function writeDraft(
  kind: string,
  target: string,
  data: unknown
): boolean {
  const owner = draftOwner();
  if (!owner) return false;
  const safe = forStorage(data);
  const envelope: Envelope = { owner, data: safe.data };
  if (safe.leftOut) envelope.leftOut = true;
  try {
    sessionStorage.setItem(keyFor(kind, target), JSON.stringify(envelope));
    return true;
  } catch {
    return false;
  }
}

/** The draft of this person. A draft of anybody else is removed, not shown. */
export function readDraft<T>(
  kind: string,
  target: string
): StoredDraft<T> | undefined {
  try {
    const raw = sessionStorage.getItem(keyFor(kind, target));
    if (!raw) return undefined;
    const stored = JSON.parse(raw) as Envelope;
    if (sameOwner(stored.owner, draftOwner()) && stored.data)
      return { data: stored.data as T, leftOut: !!stored.leftOut };
  } catch {
    // An unreadable draft is of no use to anybody.
  }
  dropDraft(kind, target);
  return undefined;
}

export function dropDraft(kind: string, target: string): void {
  try {
    sessionStorage.removeItem(keyFor(kind, target));
  } catch {
    // Storage is unavailable, so nothing was kept either.
  }
}

/** Name the person behind the drafts that a form stores under its own key. */
export function claimDrafts(): void {
  const owner = draftOwner();
  try {
    if (owner) sessionStorage.setItem(OWNER, JSON.stringify(owner));
    else sessionStorage.removeItem(OWNER);
  } catch {
    // Without storage there is no draft to claim.
  }
}

/** Track a form that stores its draft under its own key at its own address. */
export function trackOwnDraft(key: () => string): () => void {
  return trackForm({
    address: () => location.pathname + location.search + location.hash,
    kept: () => {
      try {
        return !!key() && sessionStorage.getItem(key()) !== null;
      } catch {
        return false;
      }
    },
  });
}

/** Whether a session that just ended may leave its drafts for a return. */
export function draftsOutliveSession(): boolean {
  if (localStorage.getItem('accessToken')) return false;
  try {
    return !!sessionStorage.getItem(OWNER);
  } catch {
    return false;
  }
}

function removeWhere(remove: (key: string) => boolean): void {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i -= 1) {
      const key = sessionStorage.key(i);
      if (key && remove(key)) sessionStorage.removeItem(key);
    }
  } catch {
    // Storage is unavailable.
  }
}

const ownKey = (key: string): boolean =>
  FORM_KEYS.some((prefix) => key.startsWith(prefix));

/** An explicit sign-out leaves nothing behind for the next person. */
export function dropAllDrafts(): void {
  removeWhere((key) => key.startsWith(PREFIX) || key === OWNER || ownKey(key));
}

/** Once somebody signs in, only that person's drafts stay in this tab. */
export function dropForeignDrafts(): void {
  const current = draftOwner();
  if (!localStorage.getItem('accessToken')) return;
  const owned = (raw: string | null, read: (value: never) => unknown) => {
    try {
      return sameOwner(
        read(JSON.parse(raw ?? '') as never) as DraftOwner,
        current
      );
    } catch {
      return false;
    }
  };
  removeWhere(
    (key) =>
      key.startsWith(PREFIX) &&
      !owned(sessionStorage.getItem(key), (value: Envelope) => value.owner)
  );
  try {
    const claimed = sessionStorage.getItem(OWNER);
    if (!claimed || owned(claimed, (value: DraftOwner) => value)) return;
    sessionStorage.removeItem(OWNER);
    removeWhere(ownKey);
  } catch {
    // Storage is unavailable.
  }
}

/** A form that is open now and where it can be opened again. */
export interface OpenForm {
  /** Path and query of the form, or '' when it opens inside another one. */
  address: () => string;
  /** Whether the person's work is in storage. */
  kept: () => boolean;
}

const open = new Set<OpenForm>();

export function trackForm(form: OpenForm): () => void {
  open.add(form);
  return () => open.delete(form);
}

/** Where sign-in returns to, read before the session's pages are cleared. */
export function openFormAddress(): { address: string; kept: boolean } {
  const kept = [...open].filter((form) => form.kept());
  const address = kept.map((form) => form.address()).find(Boolean) || '';
  return { address, kept: kept.length > 0 };
}
