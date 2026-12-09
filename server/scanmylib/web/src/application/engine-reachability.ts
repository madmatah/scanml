import type { DocumentReadings } from '../domain/reading-engines.ts';
import type { ServerStatus } from '../domain/server-status.ts';
import type { EngineStatus, EngineStatusState } from './engine-status.ts';

export interface ReachabilityWatchStart {
  readonly from: EngineStatusState;
  // The readings of the book on screen, null until it loads.
  readonly shownReadings: () => DocumentReadings | null;
}

const reachabilityOf = (status: ServerStatus | null): boolean | null => {
  return status === null ? null : status.engine.isReachable;
};

// The api names the current engine only while it can reach it.
const reachabilityReadWith = (readings: DocumentReadings | null): boolean | null => {
  return readings === null ? null : readings.currentEngine !== null;
};

export const watchEngineReachability = (
  engineStatus: Pick<EngineStatus, 'subscribe' | 'getSnapshot'>,
  onChange: () => void,
  { from, shownReadings }: ReachabilityWatchStart,
): (() => void) => {
  let lastReachability = reachabilityOf(from.status);
  let wasApiUnreachable = from.connection === 'offline';
  let isFirstLoadChecked = false;
  return engineStatus.subscribe(() => {
    const { connection, status } = engineStatus.getSnapshot();
    if (connection === 'offline') {
      wasApiUnreachable = true;
      return;
    }
    const reachability = reachabilityOf(status);
    if (reachability === null) return;
    const firstLoadReachability = isFirstLoadChecked ? null : reachabilityReadWith(shownReadings());
    if (firstLoadReachability !== null) isFirstLoadChecked = true;
    const hasFirstLoadFallenBehind = firstLoadReachability !== null && reachability !== firstLoadReachability;
    const hasReachabilityChanged = lastReachability !== null && reachability !== lastReachability;
    if (hasReachabilityChanged || hasFirstLoadFallenBehind || wasApiUnreachable) onChange();
    wasApiUnreachable = false;
    lastReachability = reachability;
  });
};
