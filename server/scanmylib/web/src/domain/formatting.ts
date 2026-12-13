export type UiLanguage = 'en' | 'fr';
export type ByteUnit = 'B' | 'KB' | 'MB' | 'GB';

export interface ByteSize {
  readonly amount: number;
  readonly unit: ByteUnit;
}

export interface NumberFormatting {
  readonly formatNumber: (number: number) => string;
  readonly formatDecimal: (number: number) => string;
}

const DEFAULT_LOCALES: Readonly<Record<UiLanguage, string>> = { en: 'en-US', fr: 'fr-FR' };
const BYTE_UNITS: readonly ByteUnit[] = ['B', 'KB', 'MB', 'GB'];
const BYTES_PER_UNIT = 1024;

export const formattingLocale = (languageTag: string, language: UiLanguage): string => {
  if (!languageTag.includes('-')) return DEFAULT_LOCALES[language];
  try {
    return Intl.getCanonicalLocales(languageTag)[0] ?? DEFAULT_LOCALES[language];
  } catch {
    return DEFAULT_LOCALES[language];
  }
};

export const createNumberFormatting = (locale: string): NumberFormatting => {
  const integers = new Intl.NumberFormat(locale);
  const decimals = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  return {
    formatNumber: (number) => integers.format(number),
    formatDecimal: (number) => decimals.format(number),
  };
};

export const byteSize = (sizeBytes: number): ByteSize => {
  let amount = sizeBytes;
  let unitIndex = 0;
  while (amount >= BYTES_PER_UNIT && unitIndex < BYTE_UNITS.length - 1) {
    amount /= BYTES_PER_UNIT;
    unitIndex += 1;
  }
  return { amount, unit: BYTE_UNITS[unitIndex] ?? 'B' };
};

export const wholePercent = (ratio: number): number => {
  return Math.round(ratio * 100);
};

export const partialWholePercent = (ratio: number): number => {
  return Math.min(99, Math.max(1, wholePercent(ratio)));
};

export type RoundedDuration =
  | { readonly unit: 'under-a-minute' }
  | { readonly unit: 'minute' | 'hour'; readonly amount: number };

const SECONDS_PER_MINUTE = 60;
const MINUTES_PER_HOUR = 60;
const TENTHS_PER_UNIT = 10;

// An estimate rounds its minutes up, so that it never promises less than it takes, and gives its hours to a tenth.
export const roundedDuration = (seconds: number): RoundedDuration => {
  if (seconds < SECONDS_PER_MINUTE) return { unit: 'under-a-minute' };
  const minutes = Math.ceil(seconds / SECONDS_PER_MINUTE);
  if (minutes < MINUTES_PER_HOUR) return { unit: 'minute', amount: minutes };
  const hours = seconds / (SECONDS_PER_MINUTE * MINUTES_PER_HOUR);
  return { unit: 'hour', amount: Math.round(hours * TENTHS_PER_UNIT) / TENTHS_PER_UNIT };
};

export type RelativeTimeUnit = 'second' | 'minute' | 'hour' | 'day';

export type ElapsedTime =
  | { readonly kind: 'just-now' }
  | { readonly kind: 'relative'; readonly amount: number; readonly unit: RelativeTimeUnit }
  | { readonly kind: 'absolute' };

export type CalendarDay =
  | { readonly kind: 'today' }
  | { readonly kind: 'day'; readonly date: Date; readonly isThisYear: boolean }
  | { readonly kind: 'unknown' };

export interface DateFormatting {
  readonly formatDateTime: (date: Date) => string;
  readonly formatDay: (date: Date, includesYear: boolean) => string;
  readonly formatRelativeTime: (amount: number, unit: RelativeTimeUnit) => string;
}

const MILLISECONDS_PER_SECOND = 1000;
const JUST_NOW_SECONDS = 45;
const RELATIVE_TIME_UNITS: readonly (readonly [unit: RelativeTimeUnit, countInNextUnit: number])[] = [
  ['second', 60],
  ['minute', 60],
  ['hour', 24],
  ['day', 7],
];

export const elapsedTime = (dateMilliseconds: number, nowMilliseconds: number): ElapsedTime => {
  let amount = (dateMilliseconds - nowMilliseconds) / MILLISECONDS_PER_SECOND;
  if (Math.abs(amount) < JUST_NOW_SECONDS) return { kind: 'just-now' };
  for (const [unit, countInNextUnit] of RELATIVE_TIME_UNITS) {
    if (Math.abs(amount) < countInNextUnit) return { kind: 'relative', amount: Math.round(amount), unit };
    amount /= countInNextUnit;
  }
  return { kind: 'absolute' };
};

export const calendarDayOf = (isoDate: string, now: Date): CalendarDay => {
  const date = new Date(isoDate);
  if (Number.isNaN(date.getTime())) return { kind: 'unknown' };
  const isThisYear = date.getFullYear() === now.getFullYear();
  const isToday = isThisYear && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
  return isToday ? { kind: 'today' } : { kind: 'day', date, isThisYear };
};

export const createDateFormatting = (locale: string): DateFormatting => {
  const dateTimes = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' });
  const days = new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' });
  const daysWithYear = new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short', year: 'numeric' });
  const relativeTimes = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  return {
    formatDateTime: (date) => dateTimes.format(date),
    formatDay: (date, includesYear) => (includesYear ? daysWithYear : days).format(date),
    formatRelativeTime: (amount, unit) => relativeTimes.format(amount, unit),
  };
};

export interface LocalDate {
  getFullYear(): number;
  getMonth(): number;
  getDate(): number;
  getHours(): number;
  getMinutes(): number;
  getSeconds(): number;
  getTimezoneOffset(): number;
}

const twoDigits = (number: number): string => {
  return String(number).padStart(2, '0');
};

// A time in ISO 8601 with the browser's local time and its offset from UTC, the form of a photo's `captured_at`.
export const localIsoString = (date: LocalDate): string => {
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? '+' : '-';
  const offsetHours = twoDigits(Math.floor(Math.abs(offset) / MINUTES_PER_HOUR));
  const offsetMinutes = twoDigits(Math.abs(offset) % MINUTES_PER_HOUR);
  const day = `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`;
  const time = `${twoDigits(date.getHours())}:${twoDigits(date.getMinutes())}:${twoDigits(date.getSeconds())}`;
  return `${day}T${time}${sign}${offsetHours}:${offsetMinutes}`;
};
