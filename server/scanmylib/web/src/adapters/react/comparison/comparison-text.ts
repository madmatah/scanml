import type { TFunction } from 'i18next';

import type { DateFormatting, NumberFormatting } from '../../../domain/formatting.ts';
import {
  findReading,
  lengthChangeOf,
  lengthLineNameOf,
  type ReadingComparison,
  type ReadingSettings,
  type RecordedReading,
  readingDayOf,
  readingNoteOf,
} from '../../../domain/page-readings.ts';
import { type EngineIdentity, shownNameOf } from '../../../domain/reading-engines.ts';

export interface ComparisonFormatting {
  readonly numbers: NumberFormatting;
  readonly dates: DateFormatting;
}

const NO_VALUE = '—';

const engineLabel = (t: TFunction, engine: EngineIdentity): string => {
  return shownNameOf(engine) ?? t('[unknown engine]');
};

const dayText = (t: TFunction, dates: DateFormatting, createdAt: string, now: Date): string => {
  const day = readingDayOf(createdAt, now);
  switch (day.kind) {
    case 'today':
      return t('Today');
    case 'day':
      return dates.formatDay(day.date, !day.isThisYear);
    case 'unknown':
      return NO_VALUE;
  }
};

const rotationText = (t: TFunction, rotation: number | null): string => {
  if (rotation === null) return t('rotation unknown');
  return rotation === 0 ? t('not turned') : t('turned {{degrees}}°', { degrees: rotation });
};

export const readingTitle = (t: TFunction, dates: DateFormatting, reading: RecordedReading, now: Date): string => {
  return t('{{day}} · {{engine}}', {
    day: dayText(t, dates, reading.createdAt, now),
    engine: engineLabel(t, reading.engine),
  });
};

export const readingNoteText = (t: TFunction, reading: RecordedReading): string | null => {
  const note = readingNoteOf(reading);
  switch (note.kind) {
    case 'current':
      return t('current', { context: 'reading' });
    case 'other-rotation':
      return t('{{rotation}}: cannot be restored', { rotation: rotationText(t, note.rotation) });
    case 'imported':
      return t('imported, settings unknown');
    case 'settings-unknown':
      return t('settings unknown');
    case 'none':
      return null;
  }
};

// Why the picked reading cannot be made current, in place of the action; none when it can.
export const choiceRefusalText = (t: TFunction, reading: RecordedReading): string | null => {
  if (reading.isCurrent || reading.matchesPageRotation) return null;
  return t('{{rotation}}: cannot be restored', { rotation: rotationText(t, reading.rotation) });
};

export const settingsText = (t: TFunction, settings: ReadingSettings | null, rotation: number | null): string => {
  if (settings === null) return t('Settings unknown (read before they were recorded)');
  return [
    settings.unwarp ? t('Curved pages flattened') : t('Curved pages not flattened'),
    settings.detectOrientation ? t('orientation detected') : t('orientation not detected'),
    rotationText(t, rotation),
    t('up to {{pixels}} px', { pixels: settings.maxSidePixels }),
  ].join(' · ');
};

// A sentence reads "The 12 Oct reading", never "The Today reading".
const dayInSentence = (dates: DateFormatting, createdAt: string, now: Date): string => {
  const day = readingDayOf(createdAt, now);
  switch (day.kind) {
    case 'today':
      return dates.formatDay(now, false);
    case 'day':
      return dates.formatDay(day.date, !day.isThisYear);
    case 'unknown':
      return NO_VALUE;
  }
};

const lengthLineReadingName = (
  dates: DateFormatting,
  picked: RecordedReading,
  current: RecordedReading,
  currentEngine: EngineIdentity | null,
  now: Date,
): string => {
  const name = lengthLineNameOf(picked, current, currentEngine);
  return name.kind === 'engine' ? name.name : dayInSentence(dates, picked.createdAt, now);
};

// How much longer or shorter the picked reading is than the current one; nothing beside the current reading alone.
export const lengthLine = (
  t: TFunction,
  { numbers, dates }: ComparisonFormatting,
  readings: readonly RecordedReading[],
  comparison: ReadingComparison,
  currentEngine: EngineIdentity | null,
  now: Date,
): string | null => {
  const picked = findReading(readings, comparison.picked.readingId);
  const current = findReading(readings, comparison.current.readingId);
  const change = lengthChangeOf(comparison);
  if (picked === null || current === null || picked.id === current.id || change === null) return null;
  const reading = lengthLineReadingName(dates, picked, current, currentEngine, now);
  switch (change.kind) {
    case 'longer':
      return t('The {{reading}} reading was {{percent}}% longer.', {
        reading,
        percent: numbers.formatNumber(change.percent),
      });
    case 'shorter':
      return t('The {{reading}} reading was {{percent}}% shorter.', {
        reading,
        percent: numbers.formatNumber(change.percent),
      });
    case 'same':
      return t('The {{reading}} reading was the same length.', { reading });
  }
};
