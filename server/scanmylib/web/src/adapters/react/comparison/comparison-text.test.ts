// French is written only in the French catalog, so these tests compare with its entries instead of quoting it.
import assert from 'node:assert/strict';
import { before, beforeEach, describe, it } from 'node:test';

import frenchCatalog from '../../../../locales/fr.json' with { type: 'json' };
import { ApiError } from '../../../application/api-errors.ts';
import {
  CURRENT_READING_ID,
  EARLIER_READING_ID,
  sampleComparedSide,
  sampleComparison,
  sampleRecordedReading,
  sampleTimeline,
  TURNED_READING_ID,
} from '../../../domain/page-readings.test-support.ts';
import type { RecordedReading } from '../../../domain/page-readings.ts';
import { sampleEngine } from '../../../domain/reading-engines.test-support.ts';
import { CATALOGS } from '../../i18next/catalogs.ts';
import { createLocalizationFor } from '../../i18next/localization.test-support.ts';
import type { Localization } from '../../i18next/localization.ts';
import {
  type ComparisonFailureText,
  choiceRefusalText,
  comparisonFailureText,
  lengthLine,
  readingNoteText,
  readingTitle,
  settingsText,
} from './comparison-text.ts';

const NOW = new Date(2026, 11, 12, 15);
const NOT_FOUND = 404;
const SERVER_ERROR = 500;
const READING_TEXT_MISSING = 'The text of a reading of this page cannot be found in the library.';
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const SAMPLE_SETTINGS = { shouldUnwarp: true, shouldDetectOrientation: true, maxSidePixels: 4096 };

const readingOf = (readingId: string): RecordedReading => {
  const reading = sampleTimeline().find(({ id }) => id === readingId);
  if (reading === undefined) throw new Error(`The sample timeline holds no reading ${readingId}`);
  return reading;
};

describe('The comparison text', () => {
  let english: Localization;
  let french: Localization;
  before(async () => {
    english = await createLocalizationFor(['en-US'], CATALOGS);
    french = await createLocalizationFor(['fr-FR'], CATALOGS);
  });

  describe('The readingTitle() function', () => {
    describe('When the readings were made today and earlier this year', () => {
      let titles: string[];
      beforeEach(() => {
        titles = sampleTimeline().map((reading) => readingTitle(english.i18next.t, english.dates, reading, NOW));
      });

      it('should give each its day, "Today" for today, and its engine’s name', () => {
        assert.deepEqual(titles, ['Sep 2 · PaddleOCR-VL 1.6', 'Oct 12 · PaddleOCR-VL 1.6', 'Today · PaddleOCR-VL 1.8']);
      });
    });

    describe('When the engine of the reading declared no name', () => {
      let title: string;
      beforeEach(() => {
        const reading = sampleRecordedReading({
          engine: sampleEngine({ name: null, model: null, pipelineVersion: null }),
        });
        title = readingTitle(english.i18next.t, english.dates, reading, NOW);
      });

      it('should say that the engine is unknown', () => {
        assert.equal(title, 'Today · [unknown engine]');
      });
    });
  });

  describe('The readingNoteText() function', () => {
    describe('When the UI is in English', () => {
      let notes: (string | null)[];
      beforeEach(() => {
        notes = [
          ...sampleTimeline(),
          sampleRecordedReading({ isCurrent: false, rotation: 0, matchesPageRotation: false }),
          sampleRecordedReading({ isCurrent: false, rotation: null, matchesPageRotation: false }),
          sampleRecordedReading({ isCurrent: false, settings: null }),
          sampleRecordedReading({ isCurrent: false }),
        ].map((reading) => readingNoteText(english.i18next.t, reading));
      });

      it('should give the note of each reading, and none when nothing applies', () => {
        assert.deepEqual(notes, [
          'turned 90°: cannot be restored',
          'imported, settings unknown',
          'current',
          'not turned: cannot be restored',
          'rotation unknown: cannot be restored',
          'settings unknown',
          null,
        ]);
      });
    });

    describe('When the UI is in French', () => {
      let note: string | null;
      beforeEach(() => {
        note = readingNoteText(french.i18next.t, readingOf(TURNED_READING_ID));
      });

      it('should translate the reason the reading cannot be restored', () => {
        const rotation = frenchCatalog['turned {{degrees}}°'].replace('{{degrees}}', '90');
        assert.equal(note, frenchCatalog['{{rotation}}: cannot be restored'].replace('{{rotation}}', rotation));
      });
    });
  });

  describe('The choiceRefusalText() function', () => {
    describe('When the sample readings are picked in turn', () => {
      let refusals: (string | null)[];
      beforeEach(() => {
        refusals = sampleTimeline().map((reading) => choiceRefusalText(english.i18next.t, reading));
      });

      it('should give the reason of the reading made at another rotation alone, in place of the action', () => {
        assert.deepEqual(refusals, ['turned 90°: cannot be restored', null, null]);
      });
    });
  });

  describe('The comparisonFailureText() function', () => {
    const rows: {
      situation: string;
      failure: unknown;
      isPageMissing: boolean;
      rule: string;
      expected: ComparisonFailureText;
    }[] = [
      {
        situation: 'When the page is missing',
        failure: new ApiError(NOT_FOUND, 'page not found'),
        isPageMissing: true,
        rule: 'should say that the page is not found, with nothing to retry',
        expected: {
          title: 'Page not found',
          message: 'This page does not exist or has been deleted.',
          canRetry: false,
        },
      },
      {
        situation: 'When the api found no text of a reading of a page that is there',
        failure: new ApiError(NOT_FOUND, 'the store lacks the text of this reading'),
        isPageMissing: false,
        rule: 'should say that the text of a reading is missing, rather than the page, and let the owner retry',
        expected: { title: 'Could not load', message: READING_TEXT_MISSING, canRetry: true },
      },
      {
        situation: 'When the api failed otherwise',
        failure: new ApiError(SERVER_ERROR, 'the store is unavailable'),
        isPageMissing: false,
        rule: 'should give the api’s reason, and let the owner retry',
        expected: {
          title: 'Could not load',
          message: 'An unexpected error occurred. (the store is unavailable)',
          canRetry: true,
        },
      },
    ];

    for (const { situation, failure, isPageMissing, rule, expected } of rows) {
      describe(situation, () => {
        let text: ComparisonFailureText;
        beforeEach(() => {
          text = comparisonFailureText(english.i18next.t, { phase: 'failed', failure, isPageMissing });
        });

        it(rule, () => {
          assert.deepEqual(text, expected);
        });
      });
    }

    describe('When the UI is in French', () => {
      let text: ComparisonFailureText;
      beforeEach(() => {
        const failure = new ApiError(NOT_FOUND, 'the store lacks the text of this reading');
        text = comparisonFailureText(french.i18next.t, { phase: 'failed', failure, isPageMissing: false });
      });

      it('should translate the missing text of a reading', () => {
        assert.deepEqual(text, {
          title: frenchCatalog['Could not load'],
          message: frenchCatalog[READING_TEXT_MISSING],
          canRetry: true,
        });
      });
    });
  });

  describe('The settingsText() function', () => {
    describe('When the reading recorded its settings', () => {
      let texts: string[];
      beforeEach(() => {
        const { t } = english.i18next;
        texts = [
          settingsText(t, SAMPLE_SETTINGS, 0),
          settingsText(t, { shouldUnwarp: false, shouldDetectOrientation: false, maxSidePixels: 2048 }, 90),
        ];
      });

      it('should say what the api asked the engine for', () => {
        assert.deepEqual(texts, [
          'Curved pages flattened · orientation detected · not turned · up to 4096 px',
          'Curved pages not flattened · orientation not detected · turned 90° · up to 2048 px',
        ]);
      });
    });

    describe('When the settings of the reading are unknown', () => {
      let text: string;
      beforeEach(() => {
        text = settingsText(english.i18next.t, null, 0);
      });

      it('should say they were not recorded yet', () => {
        assert.equal(text, 'Settings unknown (read before they were recorded)');
      });
    });
  });

  describe('The lengthLine() function', () => {
    describe('When the picked reading is another version of the current engine, and longer', () => {
      let line: string | null;
      beforeEach(() => {
        line = lengthLine(
          english.i18next.t,
          { numbers: english.formatting, dates: english.dates },
          sampleTimeline(),
          sampleComparison(),
          CURRENT_ENGINE,
          NOW,
        );
      });

      it('should name it by its version', () => {
        assert.equal(line, 'The 1.6 reading was 61% longer.');
      });
    });

    describe('When both readings share their engine’s name, and the picked one is shorter', () => {
      let line: string | null;
      beforeEach(() => {
        const readings = [
          sampleRecordedReading({ id: EARLIER_READING_ID, createdAt: '2026-10-12T12:00:00', isCurrent: false }),
          sampleRecordedReading(),
        ];
        const comparison = sampleComparison({
          picked: sampleComparedSide({ readingId: EARLIER_READING_ID, characterCount: 750 }),
        });
        line = lengthLine(
          english.i18next.t,
          { numbers: english.formatting, dates: english.dates },
          readings,
          comparison,
          CURRENT_ENGINE,
          NOW,
        );
      });

      it('should name it by its day', () => {
        assert.equal(line, 'The Oct 12 reading was 25% shorter.');
      });
    });

    describe('When the current reading is shown alone', () => {
      let line: string | null;
      beforeEach(() => {
        const comparison = sampleComparison({ picked: sampleComparedSide({ readingId: CURRENT_READING_ID }) });
        line = lengthLine(
          english.i18next.t,
          { numbers: english.formatting, dates: english.dates },
          [sampleRecordedReading()],
          comparison,
          CURRENT_ENGINE,
          NOW,
        );
      });

      it('should give no line', () => {
        assert.equal(line, null);
      });
    });

    describe('When the UI is in French', () => {
      let line: string | null;
      beforeEach(() => {
        line = lengthLine(
          french.i18next.t,
          { numbers: french.formatting, dates: french.dates },
          sampleTimeline(),
          sampleComparison(),
          CURRENT_ENGINE,
          NOW,
        );
      });

      it('should translate the line', () => {
        assert.equal(
          line,
          frenchCatalog['The {{reading}} reading was {{percent}}% longer.']
            .replace('{{reading}}', '1.6')
            .replace('{{percent}}', '61'),
        );
      });
    });
  });
});
