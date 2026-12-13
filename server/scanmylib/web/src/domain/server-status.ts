export interface GraphicsCard {
  readonly name: string | null;
  readonly memoryUsedMebibytes: number | null;
  readonly memoryTotalMebibytes: number | null;
}

export interface EngineReport {
  readonly isReachable: boolean;
  readonly state: string | null;
  readonly backend: string | null;
  readonly lastError: string | null;
  readonly graphicsCard: GraphicsCard | null;
}

export interface QueueCounts {
  readonly queuedCount: number;
  readonly processingCount: number;
  readonly errorCount: number;
  readonly doneCount: number;
  // The re-read requests in each state: a page keeps its status while it waits for its re-read and while it is re-read.
  readonly rereadWaitingCount: number;
  readonly rereadReadingCount: number;
  readonly rereadFailedCount: number;
  // The books' re-reads under way in each state: a pause or a resume moves no request, nor a cancel of the last page.
  readonly documentRereadRunningCount: number;
  readonly documentRereadPausedCount: number;
}

export interface ServerStatus {
  readonly version: string;
  readonly engine: EngineReport;
  readonly queue: QueueCounts;
  readonly libraryDirectory: string;
}

export const countPendingPages = (queue: QueueCounts): number => {
  return queue.queuedCount + queue.processingCount;
};

export type QueueKeyOf = (status: ServerStatus | null) => string | null;

export const pageQueueKeyOf: QueueKeyOf = (status) => {
  if (status === null) return null;
  const { queuedCount, processingCount, doneCount, errorCount } = status.queue;
  return [queuedCount, processingCount, doneCount, errorCount].join('/');
};

export const queueKeyOf: QueueKeyOf = (status) => {
  if (status === null) return null;
  const { queue } = status;
  return [
    pageQueueKeyOf(status),
    queue.rereadWaitingCount,
    queue.rereadReadingCount,
    queue.rereadFailedCount,
    queue.documentRereadRunningCount,
    queue.documentRereadPausedCount,
  ].join('/');
};

export const hasQueueMoved = (previousKey: string | null, key: string): boolean => {
  return previousKey !== null && key !== previousKey;
};
