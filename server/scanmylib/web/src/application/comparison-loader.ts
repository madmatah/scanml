import type { DocumentWithPages } from '../domain/document-details.ts';
import type { PageDetails } from '../domain/page-details.ts';
import {
  canBeMadeCurrent,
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
  readonly pickedId: string | null;
  readonly comparison: ReadingComparison | null;
  readonly isComparing: boolean;
}

export interface FailedComparison {
  readonly phase: 'failed';
  readonly failure: unknown;
  readonly isPageMissing: boolean;
}

export type ComparisonLoad = { readonly phase: 'loading' } | FailedComparison | LoadedComparison;

export type ReadingChoiceOutcome =
  | { readonly kind: 'succeeded' }
  | { readonly kind: 'failed'; readonly failure: unknown };

export interface ComparisonLoaderOptions {
  readonly readPage: (signal: AbortSignal) => Promise<PageDetails>;
  readonly readDocument: (documentId: string, signal: AbortSignal) => Promise<DocumentWithPages>;
  readonly listReadings: (signal: AbortSignal) => Promise<RecordedReading[]>;
  readonly readComparison: (readingId: string, signal: AbortSignal) => Promise<ReadingComparison>;
  readonly makeReadingCurrent: (readingId: string) => Promise<void>;
  readonly leaving: AbortSignal;
  readonly onChange: (load: ComparisonLoad) => void;
  readonly onRefreshFailed: (failure: unknown) => void;
  readonly onPickFailed: (failure: unknown) => void;
  readonly onBusyChange: (isBusy: boolean) => void;
}

// A re-read that ends between the read of the readings and that of their comparison makes the comparison name a
// current reading that the readings lack: the readings are then read again. A page's re-read takes seconds, these reads
// a fraction of one, so a third read that still misses it tells a page that keeps changing, where more reads would
// keep the load from ending.
const READ_COUNT_LIMIT = 3;

export class PageKeptChanging extends Error {
  override readonly name = 'PageKeptChanging';

  constructor() {
    super('the readings of the page kept changing while they were read');
  }
}

type ComparisonRead =
  | { readonly kind: 'read'; readonly comparison: ReadingComparison | null }
  | { readonly kind: 'failed'; readonly failure: unknown };

export interface ComparisonLoader {
  load(): Promise<void>;
  pick(readingId: string): Promise<void>;
  makeCurrent(readingId: string, onOutcome: (outcome: ReadingChoiceOutcome) => void): Promise<void>;
}

const isBesideCurrentOf = (readings: readonly RecordedReading[], comparison: ReadingComparison | null): boolean => {
  return comparison === null || comparison.current.readingId === currentReadingOf(readings)?.id;
};

export const createComparisonLoader = ({
  readPage,
  readDocument,
  listReadings,
  readComparison,
  makeReadingCurrent,
  leaving,
  onChange,
  onRefreshFailed,
  onPickFailed,
  onBusyChange,
}: ComparisonLoaderOptions): ComparisonLoader => {
  let shown: LoadedComparison | null = null;
  // The last load or pick whose comparison came, which a failed pick goes back to.
  let settled: LoadedComparison | null = null;
  // Each load and each pick supersedes the ones before it, whose answers, if they come later, are dropped.
  let lastRequest = 0;
  let lastRequestController: AbortController | null = null;
  // Set at once, so that a second click that comes before the first choice's render is dropped.
  let isChoosing = false;

  leaving.addEventListener('abort', () => lastRequestController?.abort(), { once: true });

  const startRequest = (): { readonly request: number; readonly signal: AbortSignal } => {
    lastRequestController?.abort();
    lastRequestController = new AbortController();
    if (leaving.aborted) lastRequestController.abort();
    lastRequest += 1;
    return { request: lastRequest, signal: lastRequestController.signal };
  };

  const show = (load: LoadedComparison): void => {
    shown = load;
    if (!load.isComparing) settled = load;
    onChange(load);
  };

  const compare = (
    readings: readonly RecordedReading[],
    pickedId: string | null,
    signal: AbortSignal,
  ): Promise<ReadingComparison | null> => {
    const current = currentReadingOf(readings);
    return current === null ? Promise.resolve(null) : readComparison(pickedId ?? current.id, signal);
  };

  const readComparisonOf = async (
    readings: readonly RecordedReading[],
    pickedId: string | null,
    signal: AbortSignal,
  ): Promise<ComparisonRead> => {
    try {
      return { kind: 'read', comparison: await compare(readings, pickedId, signal) };
    } catch (failure) {
      return { kind: 'failed', failure };
    }
  };

  const showLoadFailure = (request: number, failure: unknown, isPageMissing: boolean): void => {
    if (leaving.aborted || request !== lastRequest) return;
    if (shown === null || isPageMissing) {
      onChange({ phase: 'failed', failure, isPageMissing });
      return;
    }
    if (shown.isComparing && settled !== null) show(settled);
    // While the api cannot be reached, the banner of the engine's status says so, and the last readings stay shown.
    if (!(failure instanceof NetworkError)) onRefreshFailed(failure);
  };

  const loadPicking = async (wantedPickId: string | null): Promise<void> => {
    const { request, signal } = startRequest();
    try {
      for (let readCount = 1; readCount <= READ_COUNT_LIMIT; readCount += 1) {
        const [page, readings] = await Promise.all([readPage(signal), listReadings(signal)]);
        const pickedId = keptPickOf(readings, wantedPickId);
        const [document, comparisonRead] = await Promise.all([
          readDocument(page.documentId, signal),
          readComparisonOf(readings, pickedId, signal),
        ]);
        if (comparisonRead.kind === 'failed') {
          showLoadFailure(request, comparisonRead.failure, false);
          return;
        }
        if (request !== lastRequest) return;
        const { comparison } = comparisonRead;
        if (isBesideCurrentOf(readings, comparison)) {
          show({ phase: 'loaded', page, document, readings, pickedId, comparison, isComparing: false });
          return;
        }
      }
      showLoadFailure(request, new PageKeptChanging(), false);
    } catch (failure) {
      showLoadFailure(request, failure, isNotFound(failure));
    }
  };

  const load = (): Promise<void> => loadPicking(shown?.pickedId ?? null);

  const pick = async (readingId: string): Promise<void> => {
    const before = shown;
    const fallback = settled;
    if (isChoosing || before === null || fallback === null || before.pickedId === readingId) return;
    const picked = findReading(before.readings, readingId);
    if (picked === null || picked.isCurrent) return;
    const { request, signal } = startRequest();
    show({ ...before, pickedId: readingId, isComparing: true });
    try {
      const comparison = await compare(before.readings, readingId, signal);
      if (request !== lastRequest) return;
      if (!isBesideCurrentOf(before.readings, comparison)) {
        await loadPicking(readingId);
        return;
      }
      show({ ...before, pickedId: readingId, comparison, isComparing: false });
    } catch (failure) {
      if (leaving.aborted || request !== lastRequest) return;
      show(fallback);
      onPickFailed(failure);
    }
  };

  const setChoosing = (isNowChoosing: boolean): void => {
    isChoosing = isNowChoosing;
    onBusyChange(isNowChoosing);
  };

  const makeCurrent = async (readingId: string, onOutcome: (outcome: ReadingChoiceOutcome) => void): Promise<void> => {
    const before = shown;
    if (isChoosing || before === null || before.isComparing) return;
    const chosen = findReading(before.readings, readingId);
    if (chosen === null || !canBeMadeCurrent(chosen)) return;
    const left = currentReadingOf(before.readings);
    setChoosing(true);
    let nextPickId = before.pickedId;
    try {
      await makeReadingCurrent(readingId);
      nextPickId = left?.id ?? null;
      onOutcome({ kind: 'succeeded' });
    } catch (failure) {
      onOutcome({ kind: 'failed', failure });
    }
    // A load tells its own failures, so it never rejects; the choice stays unavailable until the page shows its outcome.
    await loadPicking(nextPickId);
    setChoosing(false);
  };

  return { load, pick, makeCurrent };
};
