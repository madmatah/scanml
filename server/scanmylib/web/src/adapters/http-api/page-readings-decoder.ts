import type { ComparedSide, ReadingComparison, ReadingSettings, RecordedReading } from '../../domain/page-readings.ts';
import { readEngineIdentity } from './engine-identity-decoder.ts';
import { type ResponseFields, ResponseShapeError, readResponseFields } from './response-fields.ts';

const ROTATIONS: readonly number[] = [0, 90, 180, 270];

const readRotation = (reading: ResponseFields): number | null => {
  const rotation = reading.nullableNumber('rotation');
  if (rotation !== null && !ROTATIONS.includes(rotation)) throw new ResponseShapeError('rotation');
  return rotation;
};

const readSettings = (settings: ResponseFields): ReadingSettings => {
  return {
    shouldUnwarp: settings.boolean('unwarp'),
    shouldDetectOrientation: settings.boolean('detect_orientation'),
    maxSidePixels: settings.number('max_side_pixels'),
  };
};

const readRecordedReading = (reading: ResponseFields): RecordedReading => {
  const settings = reading.nullableObject('settings');
  return {
    id: reading.string('id'),
    createdAt: reading.string('created_at'),
    engine: readEngineIdentity(reading.object('engine')),
    rotation: readRotation(reading),
    settings: settings === null ? null : readSettings(settings),
    isCurrent: reading.boolean('current'),
    isImported: reading.boolean('imported'),
    matchesPageRotation: reading.boolean('matches_page_rotation'),
  };
};

const readComparedSide = (side: ResponseFields): ComparedSide => {
  return {
    readingId: side.string('reading_id'),
    sanitizedHtml: side.string('html'),
    characterCount: side.number('characters'),
  };
};

export const decodePageReadings = (body: unknown): RecordedReading[] => {
  return readResponseFields(body).objectList('readings').map(readRecordedReading);
};

export const decodeReadingComparison = (body: unknown): ReadingComparison => {
  const comparison = readResponseFields(body);
  return {
    current: readComparedSide(comparison.object('current')),
    picked: readComparedSide(comparison.object('picked')),
    isMarked: comparison.boolean('is_marked'),
  };
};
