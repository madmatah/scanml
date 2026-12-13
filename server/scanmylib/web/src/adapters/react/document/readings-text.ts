import type { TFunction } from 'i18next';

import type { PageMark } from '../../../domain/document-rereads.ts';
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

export type PageMarkTone = 'stale' | 'pending' | 'failed' | 'reread';

export interface PageMarkText extends StalePageMarkText {
  readonly tone: PageMarkTone;
}

export interface PageFilterButton {
  readonly filter: PageFilter;
  readonly label: string;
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

export const pageMarkText = (t: TFunction, mark: PageMark): PageMarkText => {
  switch (mark.kind) {
    case 'stale':
      return { ...stalePageMarkText(t, mark.reading), tone: 'stale' };
    case 'rereading':
      return { text: t('re-reading'), title: t('Being re-read'), tone: 'pending' };
    case 'waiting': {
      if (mark.reading === null) return { text: t('waiting'), title: t('Waiting for its re-read'), tone: 'pending' };
      const { text: engine } = stalePageMarkText(t, mark.reading);
      return {
        text: t('waiting · {{engine}}', { engine }),
        title: t('Waiting for its re-read, with the text of {{engine}} meanwhile', {
          engine: engineLabelText(t, mark.reading.label),
        }),
        tone: 'pending',
      };
    }
    case 'failed': {
      if (mark.reading === null) {
        return { text: t('re-read failed'), title: t('Its re-read failed: it keeps its text'), tone: 'failed' };
      }
      const { text: engine } = stalePageMarkText(t, mark.reading);
      return {
        text: t('re-read failed · {{engine}}', { engine }),
        title: t('Its re-read failed: it keeps the text of {{engine}}', {
          engine: engineLabelText(t, mark.reading.label),
        }),
        tone: 'failed',
      };
    }
    case 'reread': {
      const engine = engineLabelText(t, mark.label);
      return {
        text: mark.engineName ?? engine,
        title: t('Read by {{engine}}, which re-reads the book', { engine }),
        tone: 'reread',
      };
    }
  }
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
    isAvailable: offered.isAvailable,
  }));
};
