import type { ComparedSide, ReadingComparison, RecordedReading } from './page-readings.ts';
import { sampleEngine } from './reading-engines.test-support.ts';

export const CURRENT_READING_ID = '3f5e2a10-6c1d-4b7e-9a2f-1c8d0e4b6a21';
export const EARLIER_READING_ID = '8b2c4d6e-1f3a-4c5b-8d7e-9f0a1b2c3d4e';
export const TURNED_READING_ID = '5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d';

export const sampleRecordedReading = (changes: Partial<RecordedReading> = {}): RecordedReading => {
  return {
    id: CURRENT_READING_ID,
    createdAt: '2026-12-12T12:00:00+00:00',
    engine: sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' }),
    rotation: 0,
    settings: { unwarp: true, detectOrientation: true, maxSidePixels: 4096 },
    isCurrent: true,
    isImported: false,
    matchesPageRotation: true,
    ...changes,
  };
};

// The readings of a sample page: one made before a quarter turn, one imported, and today's, current.
export const sampleTimeline = (): RecordedReading[] => {
  const olderEngine = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
  return [
    sampleRecordedReading({
      id: TURNED_READING_ID,
      createdAt: '2026-09-02T12:00:00+00:00',
      engine: olderEngine,
      rotation: 90,
      settings: null,
      isCurrent: false,
      matchesPageRotation: false,
    }),
    sampleRecordedReading({
      id: EARLIER_READING_ID,
      createdAt: '2026-10-12T12:00:00+00:00',
      engine: olderEngine,
      settings: null,
      isCurrent: false,
      isImported: true,
    }),
    sampleRecordedReading(),
  ];
};

export const sampleComparedSide = (changes: Partial<ComparedSide> = {}): ComparedSide => {
  return {
    readingId: CURRENT_READING_ID,
    sanitizedHtml: '<p>The river had risen in the night.</p>',
    characterCount: 1000,
    ...changes,
  };
};

export const sampleComparison = (changes: Partial<ReadingComparison> = {}): ReadingComparison => {
  return {
    current: sampleComparedSide(),
    picked: sampleComparedSide({ readingId: EARLIER_READING_ID, characterCount: 1610 }),
    isMarked: true,
    ...changes,
  };
};
