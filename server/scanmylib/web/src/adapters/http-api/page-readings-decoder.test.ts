import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { SAMPLE_PAGE_ID } from '../../domain/page-details.test-support.ts';
import {
  CURRENT_READING_ID,
  EARLIER_READING_ID,
  sampleComparison,
  sampleRecordedReading,
} from '../../domain/page-readings.test-support.ts';
import type { ReadingComparison, RecordedReading } from '../../domain/page-readings.ts';
import { decodePageReadings, decodeReadingComparison } from './page-readings-decoder.ts';

const ENGINE_BODY = { name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipeline_version: 'v1.8' };

// A reading of GET /api/pages/{id}/readings, as docs/API.md gives it.
const readingBody = (changes: Record<string, unknown> = {}): Record<string, unknown> => {
  return {
    id: CURRENT_READING_ID,
    created_at: '2026-12-12T12:00:00+00:00',
    engine: ENGINE_BODY,
    rotation: 0,
    settings: { unwarp: true, detect_orientation: true, max_side_pixels: 4096 },
    current: true,
    imported: false,
    matches_page_rotation: true,
    ...changes,
  };
};

const readingsBody = (readings: readonly Record<string, unknown>[]): Record<string, unknown> => {
  return { page_id: SAMPLE_PAGE_ID, readings };
};

// GET /api/pages/{id}/readings/{reading_id}/comparison, as docs/API.md gives it.
const comparisonBody = (changes: Record<string, unknown> = {}): Record<string, unknown> => {
  return {
    current: { reading_id: CURRENT_READING_ID, html: '<p>The river had risen in the night.</p>', characters: 1000 },
    picked: { reading_id: EARLIER_READING_ID, html: '<p>The river had risen in the night.</p>', characters: 1610 },
    is_marked: true,
    ...changes,
  };
};

describe('The page readings decoder', () => {
  describe('The decodePageReadings() function', () => {
    describe('When the answer has the documented shape', () => {
      let readings: RecordedReading[];
      beforeEach(() => {
        readings = decodePageReadings(
          readingsBody([
            readingBody({
              id: EARLIER_READING_ID,
              rotation: null,
              settings: null,
              current: false,
              imported: true,
              matches_page_rotation: false,
            }),
            readingBody(),
          ]),
        );
      });

      it('should give each reading, in the api’s order, its settings unknown where the api gives none', () => {
        assert.deepEqual(readings, [
          sampleRecordedReading({
            id: EARLIER_READING_ID,
            rotation: null,
            settings: null,
            isCurrent: false,
            isImported: true,
            matchesPageRotation: false,
          }),
          sampleRecordedReading(),
        ]);
      });
    });

    const malformedRows: { situation: string; body: unknown; field: RegExp }[] = [
      { situation: 'When the readings are missing', body: { page_id: SAMPLE_PAGE_ID }, field: /readings/ },
      {
        situation: 'When a reading gives a rotation that no page can have',
        body: readingsBody([readingBody({ rotation: 45 })]),
        field: /rotation/,
      },
      {
        situation: 'When a reading gives its settings in another shape',
        body: readingsBody([readingBody({ settings: { unwarp: 'yes' } })]),
        field: /unwarp/,
      },
      {
        situation: 'When a reading does not say whether it is current',
        body: readingsBody([readingBody({ current: null })]),
        field: /current/,
      },
    ];

    for (const { situation, body, field } of malformedRows) {
      describe(situation, () => {
        let act: () => RecordedReading[];
        beforeEach(() => {
          act = () => decodePageReadings(body);
        });

        it('should refuse the answer, naming the field', () => {
          assert.throws(act, { name: 'ResponseShapeError', message: field });
        });
      });
    }
  });

  describe('The decodeReadingComparison() function', () => {
    describe('When the answer has the documented shape', () => {
      let comparison: ReadingComparison;
      beforeEach(() => {
        comparison = decodeReadingComparison(comparisonBody());
      });

      it('should give both sides, their HTML as the api wrote it, and whether they are marked', () => {
        assert.deepEqual(
          comparison,
          sampleComparison({
            picked: {
              readingId: EARLIER_READING_ID,
              sanitizedHtml: '<p>The river had risen in the night.</p>',
              characterCount: 1610,
            },
          }),
        );
      });
    });

    describe('When a side gives no length', () => {
      let act: () => ReadingComparison;
      beforeEach(() => {
        act = () =>
          decodeReadingComparison(
            comparisonBody({ picked: { reading_id: EARLIER_READING_ID, html: '', characters: null } }),
          );
      });

      it('should refuse the answer, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: /picked\.characters/ });
      });
    });
  });
});
