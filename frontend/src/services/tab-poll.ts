import { getConsoleReaderIdentity } from '../utils/console-auth-identity';

/**
 * Share simultaneous background reads, never interactive refreshes or writes.
 * A slow, frozen or closed leader cannot hold other tabs indefinitely. No
 * token or result is persisted. Each participating tab closes its channel.
 */
export async function tabPoll<T>(
  kind: 'runner-notices' | 'bypass' | 'kill-switch' | 'release',
  read: () => Promise<T>
): Promise<T> {
  const reader = getConsoleReaderIdentity();
  if (
    !reader ||
    !navigator.locks ||
    !globalThis.BroadcastChannel ||
    !globalThis.crypto?.subtle
  )
    return read();
  const scope = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(reader)
  );
  const key =
    'preloop:poll:' + kind + ':' + Array.from(new Uint8Array(scope)).join('.');
  const current = () => reader === getConsoleReaderIdentity();
  if (!current()) throw new Error('Session changed before poll');
  let channel: BroadcastChannel;
  try {
    channel = new BroadcastChannel(key);
  } catch {
    return read();
  }
  let timer: number | undefined;
  let entered = false;
  try {
    const peer = new Promise<{ value: T } | null>((resolve) => {
      channel.onmessage = (event) => resolve(event.data);
      timer = window.setTimeout(() => resolve(null), 2000);
    });
    return await navigator.locks.request(
      key,
      { ifAvailable: true },
      async (lock) => {
        entered = true;
        if (!lock) {
          const message = await peer;
          if (!current()) throw new Error('Session changed during poll');
          if (message) return message.value;
        }
        if (!current()) throw new Error('Session changed before read');
        const value = await read();
        if (!current()) throw new Error('Session changed during read');
        if (lock) channel.postMessage({ value });
        return value;
      }
    );
  } catch (error) {
    if (entered || !current()) throw error;
    return read();
  } finally {
    clearTimeout(timer);
    channel.close();
  }
}
