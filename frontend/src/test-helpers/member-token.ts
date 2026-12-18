/** Synthetic claims let browser tests distinguish renewal from membership changes. */
export function memberToken(
  version: number,
  sub = 'member',
  account_id = 'account'
): string {
  return 'x.' + btoa(JSON.stringify({ sub, account_id, version })) + '.x';
}
