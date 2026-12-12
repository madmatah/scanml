import type { ReadingComparison, RecordedReading } from '../domain/page-readings.ts';

export interface PageReadingsStore {
  listReadings(pageId: string, signal: AbortSignal): Promise<RecordedReading[]>;
  readComparison(pageId: string, readingId: string, signal: AbortSignal): Promise<ReadingComparison>;
  makeReadingCurrent(pageId: string, readingId: string): Promise<void>;
}
