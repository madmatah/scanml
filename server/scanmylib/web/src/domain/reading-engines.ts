export interface EngineIdentity {
  readonly name: string | null;
  readonly model: string | null;
  readonly pipelineVersion: string | null;
}

export interface EngineReadings {
  readonly engine: EngineIdentity;
  readonly pageCount: number;
  readonly isCurrent: boolean | null;
}

// The api gives the current engine, whether each identity is it, and the stale pages and those a re-read would read as
// null while the current engine is unknown, rather than as no page: the sandbox does not answer, or names no engine.
export interface DocumentReadings {
  readonly currentEngine: EngineIdentity | null;
  readonly engines: readonly EngineReadings[];
  readonly stalePageCount: number | null;
  readonly rereadablePageCount: number | null;
}

export interface EngineName {
  readonly family: string;
  readonly version: string | null;
}

export interface ShownEngineLabel {
  readonly engineName: string | null;
  readonly details: readonly string[];
}

export interface DeclaredEngineLabel {
  readonly declared: EngineIdentity;
}

export type EngineLabel = ShownEngineLabel | DeclaredEngineLabel;

export interface LabeledEngineReadings extends EngineReadings {
  readonly label: EngineLabel;
}

type LabelStep = (engine: EngineIdentity) => EngineLabel;

const NAME_WITH_VERSION = /^(?<family>.+)[-_ ](?<version>[vV]?\d+(?:\.\d+)*)$/;

const declaredNameOf = (engine: EngineIdentity): string | null => {
  return engine.model ?? engine.name;
};

export const engineNameOf = (engine: EngineIdentity): EngineName | null => {
  const declared = declaredNameOf(engine);
  if (declared === null) return null;
  const parts = NAME_WITH_VERSION.exec(declared)?.groups;
  const family = parts?.family;
  const version = parts?.version;
  if (family === undefined || version === undefined) return { family: declared, version: null };
  return { family, version };
};

export const shownNameOf = (engine: EngineIdentity): string | null => {
  const name = engineNameOf(engine);
  if (name === null) return null;
  return name.version === null ? name.family : `${name.family} ${name.version}`;
};

const declaredParts = (parts: readonly (string | null)[]): string[] => {
  return parts.filter((part) => part !== null);
};

const labelByShownName: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: [] };
};

const labelWithPipelineVersion: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: declaredParts([engine.pipelineVersion]) };
};

const labelWithNameAndPipelineVersion: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: declaredParts([engine.name, engine.pipelineVersion]) };
};

// Models that differ only in their separator, such as "Foo-1.8" and "Foo_1.8", show the same name once split, and a
// model left out shows the name in its place: only every part in its own place, a missing one included, tells them all
// apart.
const labelAsDeclared: LabelStep = (engine) => {
  return { declared: engine };
};

const STEPS_APART = [labelWithPipelineVersion, labelWithNameAndPipelineVersion, labelAsDeclared];

const labelKeyOf = (label: EngineLabel): string => {
  if ('declared' in label) {
    const { name, model, pipelineVersion } = label.declared;
    return JSON.stringify({ declared: [name, model, pipelineVersion] });
  }
  return JSON.stringify([label.engineName, label.details]);
};

const setApartSharedLabels = (labeled: readonly LabeledEngineReadings[], step: LabelStep): LabeledEngineReadings[] => {
  const labelCounts = new Map<string, number>();
  for (const { label } of labeled) {
    const key = labelKeyOf(label);
    labelCounts.set(key, (labelCounts.get(key) ?? 0) + 1);
  }
  return labeled.map((entry) => {
    const isShared = (labelCounts.get(labelKeyOf(entry.label)) ?? 0) > 1;
    return isShared ? { ...entry, label: step(entry.engine) } : entry;
  });
};

export const labelEngineReadings = (engines: readonly EngineReadings[]): LabeledEngineReadings[] => {
  let labeled = engines.map((entry) => ({ ...entry, label: labelByShownName(entry.engine) }));
  for (const step of STEPS_APART) labeled = setApartSharedLabels(labeled, step);
  return labeled;
};

export const engineIdentityKey = (engine: EngineIdentity): string => {
  return JSON.stringify([engine.name, engine.model, engine.pipelineVersion]);
};

export const hasReadings = (readings: DocumentReadings): boolean => {
  return readings.engines.length > 0;
};

export interface ReadPage {
  readonly readingEngine: EngineIdentity | null;
}

export interface FilteredPage extends ReadPage {
  readonly isKept: boolean;
}

export type PageFilter = 'all' | 'stale' | 'kept';

export interface StalePageMark {
  readonly version: string | null;
  readonly label: EngineLabel;
}

export type StalePageMarks = ReadonlyMap<string, StalePageMark>;

export type FilterableReadings = DocumentReadings & { readonly stalePageCount: number };

export const versionBesideCurrent = (engine: EngineIdentity, currentEngine: EngineIdentity | null): string | null => {
  if (currentEngine === null) return null;
  const name = engineNameOf(engine);
  const currentName = engineNameOf(currentEngine);
  if (name === null || currentName === null || currentName.version === null) return null;
  const isAnotherVersionOfTheFamily = name.family === currentName.family && name.version !== currentName.version;
  return isAnotherVersionOfTheFamily ? name.version : null;
};

export const markStalePages = (readings: DocumentReadings): StalePageMarks => {
  return new Map(
    labelEngineReadings(readings.engines)
      .filter(({ isCurrent }) => isCurrent === false)
      .map(({ engine, label }) => [
        engineIdentityKey(engine),
        { version: versionBesideCurrent(engine, readings.currentEngine), label },
      ]),
  );
};

export const stalePageMarkOf = (page: ReadPage, marks: StalePageMarks): StalePageMark | null => {
  if (page.readingEngine === null) return null;
  return marks.get(engineIdentityKey(page.readingEngine)) ?? null;
};

export const canFilterStalePages = (readings: DocumentReadings): readings is FilterableReadings => {
  return readings.stalePageCount !== null && readings.stalePageCount > 0;
};

export const countKeptPages = (pages: readonly FilteredPage[]): number => {
  return pages.reduce((keptPageCount, page) => (page.isKept ? keptPageCount + 1 : keptPageCount), 0);
};

export type OfferedPageFilter =
  | { readonly filter: 'all'; readonly isAvailable: boolean }
  | { readonly filter: 'stale' | 'kept'; readonly pageCount: number; readonly isAvailable: boolean };

const offerCountedFilter = (filter: 'stale' | 'kept', pageCount: number): OfferedPageFilter => {
  return { filter, pageCount, isAvailable: pageCount > 0 };
};

export const offeredPageFilters = (readings: DocumentReadings, keptPageCount: number): OfferedPageFilter[] => {
  const all: OfferedPageFilter = { filter: 'all', isAvailable: true };
  const kept = offerCountedFilter('kept', keptPageCount);
  if (canFilterStalePages(readings)) return [all, offerCountedFilter('stale', readings.stalePageCount), kept];
  return keptPageCount > 0 ? [all, kept] : [];
};

export const pageFilterInEffect = (
  chosenFilter: PageFilter,
  readings: DocumentReadings,
  keptPageCount: number,
): PageFilter => {
  switch (chosenFilter) {
    case 'all':
      return 'all';
    case 'stale':
      return canFilterStalePages(readings) ? 'stale' : 'all';
    case 'kept':
      return keptPageCount > 0 ? 'kept' : 'all';
  }
};

export const filterPages = <Page extends FilteredPage>(
  pages: readonly Page[],
  filter: PageFilter,
  staleMarks: StalePageMarks,
): readonly Page[] => {
  switch (filter) {
    case 'all':
      return pages;
    case 'stale':
      return pages.filter((page) => stalePageMarkOf(page, staleMarks) !== null);
    case 'kept':
      return pages.filter((page) => page.isKept);
  }
};

export interface RereadLabels {
  readonly engine: string | null;
  readonly reading: string | null;
}

// A re-read records no engine: the current engine reads it, whichever it is when the page's turn comes.
export const labelReread = (
  currentEngine: EngineIdentity | null,
  readingEngine: EngineIdentity | null,
): RereadLabels => {
  const engine = currentEngine === null ? null : shownNameOf(currentEngine);
  if (readingEngine === null) return { engine, reading: null };
  return { engine, reading: versionBesideCurrent(readingEngine, currentEngine) ?? shownNameOf(readingEngine) };
};
