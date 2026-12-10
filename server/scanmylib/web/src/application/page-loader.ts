import type { DocumentWithPages } from '../domain/document-details.ts';
import { hasPendingReading, type PageDetails } from '../domain/page-details.ts';
import { NetworkError } from './api-errors.ts';
import { isNotFound } from './document-loader.ts';
import type { CancelTask, Scheduler } from './scheduler.ts';

export type PageLoad =
  | { readonly phase: 'loading' }
  | { readonly phase: 'failed'; readonly failure: unknown }
  | {
      readonly phase: 'loaded';
      readonly page: PageDetails;
      readonly document: DocumentWithPages;
      readonly sanitizedHtml: string;
    };

export interface PageLoaderOptions {
  readonly readPage: (signal: AbortSignal) => Promise<PageDetails>;
  readonly readDocument: (documentId: string, signal: AbortSignal) => Promise<DocumentWithPages>;
  readonly readPageHtml: (signal: AbortSignal) => Promise<string>;
  readonly scheduler: Scheduler;
  readonly leaving: AbortSignal;
  readonly onChange: (load: PageLoad) => void;
  readonly onRefreshFailed: (failure: unknown) => void;
}

interface ShownPreview {
  readonly documentId: string;
  readonly markdown: string;
  readonly sanitizedHtml: string;
}

export interface PageLoader {
  load(): Promise<void>;
}

// While the PC reads the text of the page, or reads it again, the page refreshes itself at the pace of the engine's
// status.
export const REFRESH_INTERVAL_MILLISECONDS = 3000;

export const createPageLoader = ({
  readPage,
  readDocument,
  readPageHtml,
  scheduler,
  leaving,
  onChange,
  onRefreshFailed,
}: PageLoaderOptions): PageLoader => {
  let shownPage: PageDetails | null = null;
  let loading: Promise<void> | null = null;
  let isReloadQueued = false;
  let cancelRefresh: CancelTask | null = null;
  let shownPreview: ShownPreview | null = null;

  const stopRefresh = (): void => {
    cancelRefresh?.();
    cancelRefresh = null;
  };

  // The api renders the HTML of a page's text under a lock that every preview shares, so a refresh that finds the same
  // text keeps the HTML it read.
  const readPreview = async (page: PageDetails): Promise<string> => {
    if (page.status !== 'done') return '';
    if (shownPreview?.documentId === page.documentId && shownPreview.markdown === page.markdown) {
      return shownPreview.sanitizedHtml;
    }
    const sanitizedHtml = await readPageHtml(leaving);
    shownPreview = { documentId: page.documentId, markdown: page.markdown, sanitizedHtml };
    return sanitizedHtml;
  };

  const fetchPage = async (): Promise<void> => {
    stopRefresh();
    let pageRead: PageDetails | null = null;
    try {
      const page = await readPage(leaving);
      pageRead = page;
      const [document, sanitizedHtml] = await Promise.all([readDocument(page.documentId, leaving), readPreview(page)]);
      shownPage = page;
      onChange({ phase: 'loaded', page, document, sanitizedHtml });
    } catch (failure) {
      if (leaving.aborted) return;
      if (shownPage === null || isNotFound(failure)) {
        onChange({ phase: 'failed', failure });
        return;
      }
      // While the api cannot be reached, the banner of the engine's status says so, and the last page stays on screen.
      if (!(failure instanceof NetworkError)) onRefreshFailed(failure);
    }
    if ([shownPage, pageRead].some((page) => page !== null && hasPendingReading(page))) {
      cancelRefresh = scheduler.schedule(() => {
        void load();
      }, REFRESH_INTERVAL_MILLISECONDS);
    }
  };

  const load = (): Promise<void> => {
    if (loading !== null) {
      isReloadQueued = true;
      return loading;
    }
    const current = fetchPage().finally(() => {
      loading = null;
      if (isReloadQueued && !leaving.aborted) {
        isReloadQueued = false;
        void load();
      }
    });
    loading = current;
    return current;
  };

  leaving.addEventListener('abort', stopRefresh, { once: true });

  return { load };
};
