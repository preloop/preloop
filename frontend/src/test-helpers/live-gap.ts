import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import { resetLiveReturnForTest, returnTiming } from '../utils/live-return';

const saved = { ...returnTiming };
const set = (state: ConnectionState): void =>
  (
    unifiedWebSocketManager as unknown as {
      setState(state: ConnectionState): void;
    }
  ).setState(state);

/** A working connection, and reads that follow a return at once. */
export function startLive(): void {
  Object.assign(returnTiming, { settle: 0, spread: 0, floor: 0 });
  set(ConnectionState.CONNECTED);
  resetLiveReturnForTest();
}

export function dropLive(): void {
  set(ConnectionState.RECONNECTING);
}

export function returnLive(): void {
  set(ConnectionState.CONNECTED);
}

export function endLive(): void {
  Object.assign(returnTiming, saved);
  set(ConnectionState.DISCONNECTED);
  resetLiveReturnForTest();
}
