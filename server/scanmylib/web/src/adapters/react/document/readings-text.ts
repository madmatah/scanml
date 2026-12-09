import type { TFunction } from 'i18next';

import {
  type DocumentReadings,
  type EngineLabel,
  engineIdentityKey,
  labelEngineReadings,
} from '../../../domain/reading-engines.ts';

export type ReadingTagTone = 'older' | 'current';

export interface ReadingTag {
  readonly tone: ReadingTagTone;
  readonly text: string;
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
