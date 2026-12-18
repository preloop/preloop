/** Synthetic claims let browser tests distinguish renewal from membership changes. */
export function memberToken(
  version: number,
  sub = 'member',
  account_id = 'account'
): string {
  return 'x.' + btoa(JSON.stringify({ sub, account_id, version })) + '.x';
}

/** Deliver the same storage notification as a renewal in another tab. */
export function renewMember(next: string): void {
  const key = 'accessToken';
  const oldValue = localStorage.getItem(key);
  localStorage.setItem(key, next);
  window.dispatchEvent(
    new StorageEvent('storage', { key, oldValue, newValue: next })
  );
}
