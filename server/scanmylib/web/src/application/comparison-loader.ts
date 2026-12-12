import type { DocumentWithPages } from '../domain/document-details.ts';
import type { PageDetails } from '../domain/page-details.ts';
import {
  currentReadingOf,
  findReading,
  keptPickOf,
  type ReadingComparison,
  type RecordedReading,
} from '../domain/page-readings.ts';
import { NetworkError } from './api-errors.ts';
import { isNotFound } from './document-loader.ts';

export interface LoadedComparison {
  readonly phase: 'loaded';
  readonly page: PageDetails;
  readonly document: DocumentWithPages;
  readonly readings: readonly RecordedReading[];
  // The reading picked in the timeline, which the comparison shows once it is read; none beside a single reading.
  readonly pickedId: string | null;
  // The current reading beside the picked one, or beside itself when none is picked; none without a current reading.
  readonly comparison: ReadingComparison | null;
  readonly isComparing: boolean;
}

export type ComparisonLoad =
  | { readonly phase: 'loading' }
  | { readonly phase: 'failed'; readonly failure: unknown }
  | LoadedComparison;

export interface ComparisonLoaderOptions {
  readonly readPage: (signal: AbortSignal) => Promise<PageDetails>;
  readonly readDocument: (documentId: string, signal: AbortSignal) => Promise<DocumentWithPages>;
  readonly listReadings: (signal: AbortSignal) => Promise<RecordedReading[]>;
  readonly readComparison: (readingId: string, signal: AbortSignal) => Promise<ReadingComparison>;
  readonly leaving: AbortSignal;
  readonly onChange: (load: ComparisonLoad) => void;
  readonly onRefreshFailed: (failure: unknown) => void;
  readonly onPickFailed: (failure: unknown) => void;
}

export interface ComparisonLoader {
  load(): Promise<void>;
  pick(readingId: string): Promise<void>;
}

export const createComparisonLoader = ({
  readPage,
  readDocument,
  listReadings,
  readComparison,
  leaving,
  onChange,
  onRefreshFailed,
  onPickFailed,
}: ComparisonLoaderOptions): ComparisonLoader => {
  let shown: LoadedComparison | null = null;
  // The last load or pick whose comparison came, which a failed pick goes back to.
  let settled: LoadedComparison | null = null;
  // Each load and each pick supersedes the ones before it, whose answers, if they come later, are dropped.
  let lastRequest = 0;

  const show = (load: LoadedComparison): void => {
    shown = load;
    if (!load.isComparing) settled = load;
    onChange(load);
  };

  const compare = (
    readings: readonly RecordedReading[],
    pickedId: string | null,
  ): Promise<ReadingComparison | null> => {
    const current = currentReadingOf(readings);
    return current === null ? Promise.resolve(null) : readComparison(pickedId ?? current.id, leaving);
  };

  const load = async (): Promise<void> => {
    lastRequest += 1;
    const request = lastRequest;
    try {
      const [page, readings] = await Promise.all([readPage(leaving), listReadings(leaving)]);
      const pickedId = keptPickOf(readings, shown?.pickedId ?? null);
      const [document, comparison] = await Promise.all([
        readDocument(page.documentId, leaving),
        compare(readings, pickedId),
      ]);
      if (request !== lastRequest) return;
      show({ phase: 'loaded', page, document, readings, pickedId, comparison, isComparing: false });
    } catch (failure) {
      if (leaving.aborted || request !== lastRequest) return;
      if (shown === null || isNotFound(failure)) {
        onChange({ phase: 'failed', failure });
        return;
      }
      // While the api cannot be reached, the banner of the engine's status says so, and the last readings stay shown.
      if (!(failure instanceof NetworkError)) onRefreshFailed(failure);
    }
  };

  const pick = async (readingId: string): Promise<void> => {
    const before = shown;
    const fallback = settled;
    if (before === null || fallback === null || before.pickedId === readingId) return;
    const picked = findReading(before.readings, readingId);
    if (picked === null || picked.isCurrent) return;
    lastRequest += 1;
    const request = lastRequest;
    show({ ...before, pickedId: readingId, isComparing: true });
    try {
      const comparison = await compare(before.readings, readingId);
      if (request !== lastRequest) return;
      show({ ...before, pickedId: readingId, comparison, isComparing: false });
    } catch (failure) {
      if (leaving.aborted || request !== lastRequest) return;
      show(fallback);
      onPickFailed(failure);
    }
  };

  return { load, pick };
};
