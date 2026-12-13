import { hasQueueMoved, type QueueKeyOf, type ServerStatus } from '../domain/server-status.ts';
import type { EngineStatus } from './engine-status.ts';

export interface QueueWatchStart {
  readonly from: ServerStatus | null;
  readonly keyOf: QueueKeyOf;
}

export const watchQueueMoves = (
  engineStatus: Pick<EngineStatus, 'subscribe' | 'getSnapshot'>,
  onMove: () => void,
  { from, keyOf }: QueueWatchStart,
): (() => void) => {
  let lastKey = keyOf(from);
  return engineStatus.subscribe(() => {
    const key = keyOf(engineStatus.getSnapshot().status);
    if (key === null) return;
    if (hasQueueMoved(lastKey, key)) onMove();
    lastKey = key;
  });
};
