import type { DocumentReread, PageReread } from './document-rereads.ts';
import type { DocumentStats, DocumentSummary } from './document-summary.ts';
import type { DocumentReadings, EngineIdentity } from './reading-engines.ts';

export interface DocumentDetails extends DocumentSummary {
  readonly slug: string;
  readonly notes: string;
  readonly unwarp: boolean;
  readonly folder: string;
}

export interface PageSummary {
  readonly id: string;
  readonly key: string;
  readonly status: string;
  readonly pageLabel: string | null;
  readonly numberEnd: number | null;
  readonly numberSource: string | null;
  readonly isExcluded: boolean;
  readonly duplicateOf: string | null;
  readonly isInDocument: boolean;
  readonly placement: string | null;
  readonly position: number | null;
  readonly rotation: number;
  readonly thumbnailUrl: string;
  // When its text was last read, which rewrites its illustrations in place; null until it is read.
  readonly readAt: string | null;
  // The engine that made its current reading, whatever its status, so that a page queued again still counts; null
  // until the page has a reading.
  readonly readingEngine: EngineIdentity | null;
  readonly isKept: boolean;
  readonly reread: PageReread | null;
}

// The api lists the pages in reading order (the placed pages, then those it could not place), then the pages waiting
// for their text, the excluded ones and the duplicates.
export interface DocumentWithPages extends DocumentDetails {
  readonly pages: readonly PageSummary[];
  readonly readings: DocumentReadings;
  readonly reread: DocumentReread | null;
}

export type PageGroupKind = 'placed' | 'unplaced' | 'pending' | 'excluded' | 'duplicate';

export interface PageGroup {
  readonly key: string;
  readonly kind: PageGroupKind;
  readonly pages: readonly PageSummary[];
}

const PAGES_TO_ORGANIZE = 2;

export const pageGroupOf = (page: PageSummary): PageGroupKind => {
  if (page.isInDocument) return page.placement === 'unplaced' ? 'unplaced' : 'placed';
  if (page.isExcluded) return 'excluded';
  if (page.duplicateOf !== null) return 'duplicate';
  return 'pending';
};

export const groupPages = (pages: readonly PageSummary[]): PageGroup[] => {
  const groups: { readonly kind: PageGroupKind; readonly pages: PageSummary[] }[] = [];
  for (const page of pages) {
    const kind = pageGroupOf(page);
    const last = groups.at(-1);
    if (last?.kind === kind) last.pages.push(page);
    else groups.push({ kind, pages: [page] });
  }
  const occurrences = new Map<PageGroupKind, number>();
  return groups.map(({ kind, pages: groupPages }) => {
    const occurrence = occurrences.get(kind) ?? 0;
    occurrences.set(kind, occurrence + 1);
    return { key: occurrence === 0 ? kind : `${kind}-${occurrence}`, kind, pages: groupPages };
  });
};

export const hasPlacedPages = (groups: readonly PageGroup[]): boolean => {
  return groups.some((group) => group.kind === 'placed');
};

export const hasPagesPlacedByHand = (pages: readonly PageSummary[]): boolean => {
  return pages.some((page) => page.isInDocument && page.placement === 'manual');
};

export const canOrganize = (pages: readonly PageSummary[]): boolean => {
  return pages.filter((page) => page.isInDocument).length >= PAGES_TO_ORGANIZE;
};

export const waitingPageCount = (stats: DocumentStats): number => {
  return stats.queuedCount + stats.processingCount;
};

export const isTextPending = (stats: DocumentStats): boolean => {
  return waitingPageCount(stats) > 0;
};

export const hasPagesPositionedByHand = (pages: readonly PageSummary[]): boolean => {
  return pages.some((page) => page.position !== null);
};
