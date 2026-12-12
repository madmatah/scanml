import { type EngineIdentity, labelReread, shownNameOf } from './reading-engines.ts';

// What the api asked the engine for; null on a reading made before the readings recorded it, or imported.
export interface ReadingSettings {
  readonly unwarp: boolean;
  readonly detectOrientation: boolean;
  readonly maxSidePixels: number;
}

// A reading of a page that the api records, its current one or an earlier one: a reading never changes once made.
export interface RecordedReading {
  readonly id: string;
  readonly createdAt: string;
  readonly engine: EngineIdentity;
  readonly rotation: number | null;
  readonly settings: ReadingSettings | null;
  readonly isCurrent: boolean;
  readonly isImported: boolean;
  readonly matchesPageRotation: boolean;
}

// A reading's text as the api's sanitizer wrote it, with what the other reading lacks marked, and its length.
export interface ComparedSide {
  readonly readingId: string;
  readonly sanitizedHtml: string;
  readonly characterCount: number;
}

// The api marks nothing when the texts are too long or too costly to compare.
export interface ReadingComparison {
  readonly current: ComparedSide;
  readonly picked: ComparedSide;
  readonly isMarked: boolean;
}

export type ReadingNote =
  | { readonly kind: 'current' }
  | { readonly kind: 'other-rotation'; readonly rotation: number | null }
  | { readonly kind: 'imported' }
  | { readonly kind: 'settings-unknown' }
  | { readonly kind: 'none' };

export type ReadingDay =
  | { readonly kind: 'today' }
  | { readonly kind: 'day'; readonly date: Date; readonly isThisYear: boolean }
  | { readonly kind: 'unknown' };

export type LengthChange =
  | { readonly kind: 'longer'; readonly percent: number }
  | { readonly kind: 'shorter'; readonly percent: number }
  | { readonly kind: 'same' };

export type LengthLineName = { readonly kind: 'engine'; readonly name: string } | { readonly kind: 'day' };

export const currentReadingOf = (readings: readonly RecordedReading[]): RecordedReading | null => {
  return readings.find((reading) => reading.isCurrent) ?? null;
};

export const findReading = (readings: readonly RecordedReading[], readingId: string): RecordedReading | null => {
  return readings.find((reading) => reading.id === readingId) ?? null;
};

// The api lists the readings oldest first: the newest that is not current is the one a re-read replaced.
export const defaultPickOf = (readings: readonly RecordedReading[]): string | null => {
  return readings.findLast((reading) => !reading.isCurrent)?.id ?? null;
};

// The api makes current only a reading made at the page's rotation: another would not match the page as it is turned.
export const canBeMadeCurrent = (reading: RecordedReading): boolean => {
  return !reading.isCurrent && reading.matchesPageRotation;
};

// A pick that a new load still lists, and that has not become the current reading, stays picked.
export const keptPickOf = (readings: readonly RecordedReading[], pickedId: string | null): string | null => {
  if (pickedId === null) return defaultPickOf(readings);
  const picked = findReading(readings, pickedId);
  return picked === null || picked.isCurrent ? defaultPickOf(readings) : picked.id;
};

// The first that applies: a reading made at another rotation is the reason it cannot be restored, which matters more
// than what is known of its settings.
export const readingNoteOf = (reading: RecordedReading): ReadingNote => {
  if (reading.isCurrent) return { kind: 'current' };
  if (!reading.matchesPageRotation) return { kind: 'other-rotation', rotation: reading.rotation };
  if (reading.isImported) return { kind: 'imported' };
  if (reading.settings === null) return { kind: 'settings-unknown' };
  return { kind: 'none' };
};

export const readingDayOf = (createdAt: string, now: Date): ReadingDay => {
  const date = new Date(createdAt);
  if (Number.isNaN(date.getTime())) return { kind: 'unknown' };
  const isThisYear = date.getFullYear() === now.getFullYear();
  const isToday = isThisYear && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
  return isToday ? { kind: 'today' } : { kind: 'day', date, isThisYear };
};

// The picked reading measured against the current one; nothing to measure against an empty current text.
export const lengthChangeOf = ({ current, picked }: ReadingComparison): LengthChange | null => {
  if (current.characterCount <= 0) return null;
  const ratio = picked.characterCount / current.characterCount - 1;
  const percent = Math.round(Math.abs(ratio) * 100);
  if (percent === 0) return { kind: 'same' };
  return ratio > 0 ? { kind: 'longer', percent } : { kind: 'shorter', percent };
};

// The picked reading by its version alone beside a current engine of the same family and another version, by its
// engine's name otherwise, and by its day when the two readings share their engine's name, or it names none.
export const lengthLineNameOf = (
  picked: RecordedReading,
  current: RecordedReading,
  currentEngine: EngineIdentity | null,
): LengthLineName => {
  const pickedName = shownNameOf(picked.engine);
  if (pickedName === null || pickedName === shownNameOf(current.engine)) return { kind: 'day' };
  return { kind: 'engine', name: labelReread(currentEngine, picked.engine).reading ?? pickedName };
};
