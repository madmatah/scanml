import type { TFunction } from 'i18next';

import {
  type DocumentReadings,
  type EngineLabel,
  engineIdentityKey,
  labelEngineReadings,
  type OfferedPageFilter,
  offeredPageFilters,
  type PageFilter,
  type StalePageMark,
} from '../../../domain/reading-engines.ts';

export type ReadingTagTone = 'older' | 'current';

export interface ReadingTag {
  readonly tone: ReadingTagTone;
  readonly text: string;
}

export interface StalePageMarkText {
  readonly text: string;
  readonly title: string;
}

export interface PageFilterButton {
  readonly filter: PageFilter;
  readonly label: string;
  // A filter of no page stays in its place, unavailable, rather than show an empty grid.
  readonly isAvailable: boolean;
}

export interface ReadingLine {
  readonly key: string;
  readonly label: string;
  readonly tag: ReadingTag | null;
  readonly pageCountText: string;
}

const labelText = (t: TFunction, engineName: string, details: readonly string[]): string => {
  if (details.length === 0) return engineName;
  return t('{{engine}} ({{details}})', { engine: engineName, details: details.join(', ') });
};

export const engineLabelText = (t: TFunction, label: EngineLabel): string => {
  if ('declared' in label) {
    const { name, model, pipelineVersion } = label.declared;
    return labelText(t, model ?? t('[unknown model]'), [
      name ?? t('[unknown name]'),
      pipelineVersion ?? t('[unknown pipeline version]'),
    ]);
  }
  return labelText(t, label.engineName ?? t('[unknown engine]'), label.details);
};

const tagReading = (t: TFunction, isCurrent: boolean | null): ReadingTag | null => {
  if (isCurrent === null) return null;
  return isCurrent ? { tone: 'current', text: t('current engine') } : { tone: 'older', text: t('older engine') };
};

export const readingLines = (t: TFunction, readings: DocumentReadings): ReadingLine[] => {
  return labelEngineReadings(readings.engines).map(({ engine, pageCount, isCurrent, label }) => ({
    key: engineIdentityKey(engine),
    label: engineLabelText(t, label),
    tag: tagReading(t, isCurrent),
    pageCountText: t('{{count, number}} page', {
      count: pageCount,
      defaultValue_one: '{{count, number}} page',
      defaultValue_other: '{{count, number}} pages',
    }),
  }));
};

export const readingsNotice = (t: TFunction, readings: DocumentReadings): string | null => {
  if (readings.currentEngine !== null) return null;
  return t('The OCR engine cannot be reached, so which pages an older engine read is unknown for now.');
};

export const stalePageMarkText = (t: TFunction, mark: StalePageMark): StalePageMarkText => {
  const engine = engineLabelText(t, mark.label);
  return { text: mark.version ?? engine, title: t('Read by {{engine}}, an older engine', { engine }) };
};

const pageFilterLabel = (t: TFunction, offered: OfferedPageFilter): string => {
  switch (offered.filter) {
    case 'all':
      return t('All', { context: 'pages' });
    case 'stale':
      return t('Read by an older engine · {{count, number}}', {
        count: offered.pageCount,
        defaultValue_one: 'Read by an older engine · {{count, number}}',
        defaultValue_other: 'Read by an older engine · {{count, number}}',
      });
    case 'kept':
      return t('Kept by you · {{count, number}}', {
        count: offered.pageCount,
        defaultValue_one: 'Kept by you · {{count, number}}',
        defaultValue_other: 'Kept by you · {{count, number}}',
      });
  }
};

export const pageFilterButtons = (
  t: TFunction,
  readings: DocumentReadings,
  keptPageCount: number,
): PageFilterButton[] => {
  return offeredPageFilters(readings, keptPageCount).map((offered) => ({
    filter: offered.filter,
    label: pageFilterLabel(t, offered),
    isAvailable: offered.filter === 'all' || offered.pageCount > 0,
  }));
};
