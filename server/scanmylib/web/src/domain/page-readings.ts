import { type EngineIdentity, labelReread, shownNameOf } from './reading-engines.ts';

export interface ReadingSettings {
  readonly shouldUnwarp: boolean;
  readonly shouldDetectOrientation: boolean;
  readonly maxSidePixels: number;
}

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

export interface ComparedSide {
  readonly readingId: string;
  readonly sanitizedHtml: string;
  readonly characterCount: number;
}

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

export type ChoiceRefusal = { readonly kind: 'other-rotation'; readonly rotation: number | null };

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

export const canBeMadeCurrent = (reading: RecordedReading): boolean => {
  return !reading.isCurrent && reading.matchesPageRotation;
};

export const choiceRefusalOf = (reading: RecordedReading): ChoiceRefusal | null => {
  if (reading.isCurrent || reading.matchesPageRotation) return null;
  return { kind: 'other-rotation', rotation: reading.rotation };
};

export const keptPickOf = (readings: readonly RecordedReading[], pickedId: string | null): string | null => {
  if (pickedId === null) return defaultPickOf(readings);
  const picked = findReading(readings, pickedId);
  return picked === null || picked.isCurrent ? defaultPickOf(readings) : picked.id;
};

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

export const lengthLineNameOf = (
  picked: RecordedReading,
  current: RecordedReading,
  currentEngine: EngineIdentity | null,
): LengthLineName => {
  const pickedName = shownNameOf(picked.engine);
  if (pickedName === null || pickedName === shownNameOf(current.engine)) return { kind: 'day' };
  return { kind: 'engine', name: labelReread(currentEngine, picked.engine).reading ?? pickedName };
};
