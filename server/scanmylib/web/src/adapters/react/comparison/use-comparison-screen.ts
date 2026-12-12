import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  type ComparisonLoad,
  type ComparisonLoader,
  createComparisonLoader,
} from '../../../application/comparison-loader.ts';
import type { DocumentStore } from '../../../application/document-store.ts';
import type { PageReadingsStore } from '../../../application/page-readings-store.ts';
import type { PageStore } from '../../../application/page-store.ts';
import { pageTitle } from '../../i18next/page-labels.ts';
import { errorMessage } from '../shell/error-message.ts';
import { documentTitle } from '../shell/navigation.ts';
import type { Toasts } from '../shell/toasts.ts';

export interface ComparisonScreenServices {
  readonly pages: Pick<PageStore, 'readPage'>;
  readonly documents: Pick<DocumentStore, 'readDocument'>;
  readonly readings: PageReadingsStore;
  readonly toasts: Toasts;
}

export interface ComparisonScreenState {
  readonly load: ComparisonLoad;
  // The day the screen opened, against which each reading's day reads "Today".
  readonly now: Date;
  readonly onRetry: () => void;
  readonly onPick: (readingId: string) => void;
}

export const useComparisonScreen = (
  pageId: string,
  { pages, documents, readings, toasts }: ComparisonScreenServices,
): ComparisonScreenState => {
  const { t } = useTranslation();
  const [load, setLoad] = useState<ComparisonLoad>({ phase: 'loading' });
  const [now] = useState(() => new Date());
  const loader = useRef<ComparisonLoader | null>(null);
  const screenTitle =
    load.phase === 'loaded' ? `${t('Compare readings')} · ${pageTitle(t, load.page)} · ${load.document.title}` : null;

  // The title of the previous screen stays until the page's own is known.
  useEffect(() => {
    if (screenTitle !== null) document.title = documentTitle(screenTitle);
  }, [screenTitle]);

  useEffect(() => {
    const leaving = new AbortController();
    const comparisonLoader = createComparisonLoader({
      readPage: (signal) => pages.readPage(pageId, signal),
      readDocument: (documentId, signal) => documents.readDocument(documentId, signal),
      listReadings: (signal) => readings.listReadings(pageId, signal),
      readComparison: (readingId, signal) => readings.readComparison(pageId, readingId, signal),
      leaving: leaving.signal,
      onChange: setLoad,
      onRefreshFailed: (failure) => toasts.show(errorMessage(t, failure, t('Could not refresh the page.')), 'error'),
      onPickFailed: (failure) => toasts.show(errorMessage(t, failure, t('Could not compare the readings.')), 'error'),
    });
    loader.current = comparisonLoader;
    void comparisonLoader.load();
    return () => leaving.abort();
  }, [pageId, pages, documents, readings, toasts, t]);

  return {
    load,
    now,
    onRetry: () => void loader.current?.load(),
    onPick: (readingId) => void loader.current?.pick(readingId),
  };
};
