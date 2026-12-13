import {
  type DocumentReadings,
  type EngineIdentity,
  type EngineLabel,
  engineIdentityKey,
  engineNameOf,
  labelEngineReadings,
  markStalePages,
  type ReadPage,
  type StalePageMark,
  type StalePageMarks,
  shownNameOf,
  stalePageMarkOf,
  versionBesideCurrent,
} from './reading-engines.ts';

export const REREAD_STATES = ['waiting', 'reading', 'failed'] as const;

export type RereadState = (typeof REREAD_STATES)[number];

// The request to read a page again, its own or one page of its book's re-read.
export interface PageReread {
  readonly state: RereadState;
  readonly error: string | null;
  // The book's re-read that the request is one page of, null for the page's own.
  readonly documentRereadId: number | null;
}

export interface RereadSource {
  readonly engine: EngineIdentity;
  readonly pageCount: number;
}

// The pages a re-read of a book takes, the identities their readings leave, and what reading them costs.
export interface RereadGroup {
  readonly sources: readonly RereadSource[];
  readonly pageCount: number;
  readonly addedBytes: number;
  readonly estimatedSeconds: number | null;
}

export interface RereadPreview {
  readonly engine: EngineIdentity;
  readonly secondsPerPage: number | null;
  readonly pages: RereadGroup;
  readonly keptPages: RereadGroup;
}

export interface RereadLaunch {
  readonly engine: EngineIdentity;
  readonly includesKept: boolean;
}

export const DOCUMENT_REREAD_STATES = ['running', 'paused'] as const;

export type DocumentRereadState = (typeof DOCUMENT_REREAD_STATES)[number];

// The re-read of a book while it is under way: the api gives none before it, nor once it is over.
export interface DocumentReread {
  // Each launch of the book gets a new one, which a change names, so that it never reaches a re-read launched since.
  readonly id: number;
  readonly state: DocumentRereadState;
  readonly engine: EngineIdentity;
  readonly pageCount: number;
  readonly doneCount: number;
  readonly failedCount: number;
  readonly secondsLeft: number | null;
  readonly startedAt: string;
}

export type RereadChange = 'pause' | 'resume' | 'cancel';

export interface LabeledRereadSource extends RereadSource {
  readonly label: EngineLabel;
  readonly version: string | null;
}

export interface RereadEngineLabels {
  readonly sources: readonly LabeledRereadSource[];
  readonly engine: EngineLabel;
}

export type RereadOffer =
  | { readonly kind: 'none' }
  | { readonly kind: 'unavailable' }
  | { readonly kind: 'uncounted' }
  | { readonly kind: 'counted'; readonly pageCount: number; readonly engineName: string | null };

const addSources = (first: readonly RereadSource[], second: readonly RereadSource[]): RereadSource[] => {
  const sources = new Map<string, RereadSource>();
  for (const { engine, pageCount } of [...first, ...second]) {
    const key = engineIdentityKey(engine);
    sources.set(key, { engine, pageCount: (sources.get(key)?.pageCount ?? 0) + pageCount });
  }
  return [...sources.values()].sort((left, right) => right.pageCount - left.pageCount);
};

const addEstimates = (first: number | null, second: number | null): number | null => {
  return first === null || second === null ? null : first + second;
};

export const selectRereadPages = (preview: RereadPreview, includesKept: boolean): RereadGroup => {
  const { pages, keptPages } = preview;
  if (!includesKept) return pages;
  return {
    sources: addSources(pages.sources, keptPages.sources),
    pageCount: pages.pageCount + keptPages.pageCount,
    addedBytes: pages.addedBytes + keptPages.addedBytes,
    estimatedSeconds: addEstimates(pages.estimatedSeconds, keptPages.estimatedSeconds),
  };
};

export const canLaunchReread = (selection: RereadGroup): boolean => {
  return selection.pageCount > 0;
};

// Before the kept pages are taken, the identities they leave are the only ones the launch can still change.
export const shownRereadSources = (preview: RereadPreview, selection: RereadGroup): readonly RereadSource[] => {
  return canLaunchReread(selection) ? selection.sources : preview.keptPages.sources;
};

// Beside pages that other versions of its family read, the engine that re-reads them goes by its version alone.
export const shortEngineName = (engine: EngineIdentity, sources: readonly EngineIdentity[]): string | null => {
  const version = engineNameOf(engine)?.version ?? null;
  const isBesideItsFamily =
    sources.length > 0 && sources.every((source) => versionBesideCurrent(source, engine) !== null);
  return isBesideItsFamily && version !== null ? version : shownNameOf(engine);
};

export const labelRereadEngines = (engine: EngineIdentity, sources: readonly RereadSource[]): RereadEngineLabels => {
  const labeled = labelEngineReadings([
    { engine, pageCount: 0, isCurrent: true },
    ...sources.map((source) => ({ ...source, isCurrent: false })),
  ]);
  const labels = new Map(labeled.map(({ engine: identity, label }) => [engineIdentityKey(identity), label]));
  const labelOf = (identity: EngineIdentity): EngineLabel => {
    return labels.get(engineIdentityKey(identity)) ?? { declared: identity };
  };
  return {
    sources: sources.map((source) => ({
      ...source,
      label: labelOf(source.engine),
      version: versionBesideCurrent(source.engine, engine),
    })),
    engine: labelOf(engine),
  };
};

export interface StaleCandidatePage {
  readonly status: string;
  readonly isKept: boolean;
  readonly readingEngine: EngineIdentity | null;
}

// The document counts only the pages that a re-read takes without the kept pages: the kept ones that it would take
// are told from the pages, as the api tells them.
export const countKeptStalePages = (
  pages: readonly StaleCandidatePage[],
  currentEngine: EngineIdentity | null,
): number => {
  if (currentEngine === null) return 0;
  const currentKey = engineIdentityKey(currentEngine);
  return pages.filter(
    ({ status, isKept, readingEngine }) =>
      isKept && status === 'done' && readingEngine !== null && engineIdentityKey(readingEngine) !== currentKey,
  ).length;
};

export const rereadOffer = (readings: DocumentReadings, keptStalePageCount: number): RereadOffer => {
  const { currentEngine, stalePageCount, rereadablePageCount } = readings;
  if (currentEngine === null || stalePageCount === null || rereadablePageCount === null) return { kind: 'unavailable' };
  if (stalePageCount === 0) return { kind: 'none' };
  if (rereadablePageCount === 0) return keptStalePageCount > 0 ? { kind: 'uncounted' } : { kind: 'none' };
  const sources = readings.engines.filter(({ isCurrent }) => isCurrent === false).map(({ engine }) => engine);
  return { kind: 'counted', pageCount: rereadablePageCount, engineName: shortEngineName(currentEngine, sources) };
};

// The pages whose re-read failed count as done with, so that the bar reaches its end.
export const rereadProgressRatio = (reread: DocumentReread): number => {
  if (reread.pageCount <= 0) return 1;
  return Math.min(Math.max(reread.doneCount / reread.pageCount, 0), 1);
};

export const rereadSourcesOf = (reread: DocumentReread, readings: DocumentReadings): RereadSource[] => {
  const rereadKey = engineIdentityKey(reread.engine);
  return readings.engines
    .filter(({ engine }) => engineIdentityKey(engine) !== rereadKey)
    .map(({ engine, pageCount }) => ({ engine, pageCount }));
};

export interface MarkedPage extends ReadPage {
  readonly reread: PageReread | null;
}

export interface RereadEngineMark {
  readonly key: string;
  readonly engineName: string | null;
  readonly label: EngineLabel;
}

export interface PageMarks {
  readonly staleMarks: StalePageMarks;
  readonly rereadEngine: RereadEngineMark | null;
}

export type PageMark =
  | { readonly kind: 'stale'; readonly reading: StalePageMark }
  | { readonly kind: 'rereading' }
  | { readonly kind: 'waiting' | 'failed'; readonly reading: StalePageMark | null }
  | { readonly kind: 'reread'; readonly engineName: string | null; readonly label: EngineLabel };

const markRereadEngine = (reread: DocumentReread, readings: DocumentReadings): RereadEngineMark => {
  const sources = rereadSourcesOf(reread, readings);
  return {
    key: engineIdentityKey(reread.engine),
    engineName: shortEngineName(
      reread.engine,
      sources.map(({ engine }) => engine),
    ),
    label: labelRereadEngines(reread.engine, sources).engine,
  };
};

export const markPages = (readings: DocumentReadings, reread: DocumentReread | null): PageMarks => {
  return {
    staleMarks: markStalePages(readings),
    rereadEngine: reread === null ? null : markRereadEngine(reread, readings),
  };
};

// A page's request says more than the engine of its reading, and the engine of a re-read is marked only while it runs.
export const pageMarkOf = (page: MarkedPage, marks: PageMarks): PageMark | null => {
  const reading = stalePageMarkOf(page, marks.staleMarks);
  if (page.reread?.state === 'reading') return { kind: 'rereading' };
  if (page.reread?.state === 'waiting' || page.reread?.state === 'failed') return { kind: page.reread.state, reading };
  if (reading !== null) return { kind: 'stale', reading };
  const { rereadEngine } = marks;
  const isReadByTheRereadEngine =
    rereadEngine !== null && page.readingEngine !== null && engineIdentityKey(page.readingEngine) === rereadEngine.key;
  return isReadByTheRereadEngine
    ? { kind: 'reread', engineName: rereadEngine.engineName, label: rereadEngine.label }
    : null;
};
