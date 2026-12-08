import { ApiError } from '../api';
import { isHistoryUnavailable } from './history-window';

export function costSnapshotUnavailable(error: unknown): boolean {
  return (
    isHistoryUnavailable(error) ||
    (error instanceof ApiError && [401, 402, 403].includes(error.status))
  );
}
