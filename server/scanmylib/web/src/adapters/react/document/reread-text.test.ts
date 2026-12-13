import assert from 'node:assert/strict';
import { before, beforeEach, describe, it } from 'node:test';

import type { TFunction } from 'i18next';
import type { DocumentReread, RereadGroup, RereadOffer, RereadPreview } from '../../../domain/document-rereads.ts';
import { createNumberFormatting, type NumberFormatting } from '../../../domain/formatting.ts';
import { sampleDocumentReadings, sampleEngine } from '../../../domain/reading-engines.test-support.ts';
import type { DocumentReadings } from '../../../domain/reading-engines.ts';
import { CATALOGS } from '../../i18next/catalogs.ts';
import { createLocalizationFor } from '../../i18next/localization.test-support.ts';
import {
  durationText,
  type RereadButton,
  type RereadDialogText,
  type RereadProgressText,
  rereadButton,
  rereadDialogText,
  rereadDialogTitle,
  rereadProgressText,
} from './reread-text.ts';

const OLDER_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const OTHER_FAMILY_ENGINE = sampleEngine({ name: 'example-engine', model: 'ExampleOCR-2', pipelineVersion: '2' });
const MEBIBYTE = 1024 * 1024;

const group = (changes: Partial<RereadGroup> = {}): RereadGroup => {
  return { sources: [], pageCount: 0, addedBytes: 0, estimatedSeconds: 0, ...changes };
};

// A 212-page book read by 1.6, with 3 more pages kept by their owner.
const samplePreview = (changes: Partial<RereadPreview> = {}): RereadPreview => {
  return {
    engine: CURRENT_ENGINE,
    secondsPerPage: 2.4,
    pages: group({
      sources: [{ engine: OLDER_ENGINE, pageCount: 212 }],
      pageCount: 212,
      addedBytes: 31 * MEBIBYTE,
      estimatedSeconds: 508.8,
    }),
    keptPages: group({
      sources: [{ engine: OLDER_ENGINE, pageCount: 3 }],
      pageCount: 3,
      addedBytes: 438679,
      estimatedSeconds: 7.2,
    }),
    ...changes,
  };
};

const previewWithoutTime = (): RereadPreview => {
  const preview = samplePreview();
  return {
    ...preview,
    secondsPerPage: null,
    pages: { ...preview.pages, estimatedSeconds: null },
    keptPages: group(),
  };
};

describe('The re-read text', () => {
  let englishT: TFunction;
  let formatting: NumberFormatting;
  before(async () => {
    englishT = (await createLocalizationFor(['en-US'], CATALOGS)).i18next.t;
    formatting = createNumberFormatting('en-US');
  });

  describe('The rereadButton() function', () => {
    const situations: { situation: string; offer: RereadOffer; rule: string; expected: RereadButton | null }[] = [
      {
        situation: 'When pages are to be re-read',
        offer: { kind: 'counted', pageCount: 212, engineName: '1.8' },
        rule: 'should count them and name the engine that re-reads them',
        expected: { label: 'Re-read 212 pages with 1.8', isAvailable: true },
      },
      {
        situation: 'When the engine cannot be reached',
        offer: { kind: 'unavailable' },
        rule: 'should show the re-read, unavailable, without a count',
        expected: { label: 'Re-read…', isAvailable: false },
      },
      {
        situation: 'When only kept pages or pages waiting to be read are left',
        offer: { kind: 'uncounted' },
        rule: 'should offer the re-read without a count',
        expected: { label: 'Re-read…', isAvailable: true },
      },
      {
        situation: 'When the current engine read every page',
        offer: { kind: 'none' },
        rule: 'should show no button',
        expected: null,
      },
    ];

    for (const { situation, offer, rule, expected } of situations) {
      describe(situation, () => {
        let button: RereadButton | null;
        beforeEach(() => {
          button = rereadButton(englishT, offer);
        });

        it(rule, () => {
          assert.deepEqual(button, expected);
        });
      });
    }
  });

  describe('The durationText() function', () => {
    const situations: { situation: string; seconds: number; rule: string; expected: string }[] = [
      {
        situation: 'When the duration is shorter than a minute',
        seconds: 7.2,
        rule: 'should say under a minute',
        expected: 'under a minute',
      },
      {
        situation: 'When the duration takes minutes',
        seconds: 508.8,
        rule: 'should give its minutes, rounded up',
        expected: 'about 9 minutes',
      },
      {
        situation: 'When the duration takes hours',
        seconds: 5700,
        rule: 'should give its hours to a tenth',
        expected: 'about 1.6 hours',
      },
    ];

    for (const { situation, seconds, rule, expected } of situations) {
      describe(situation, () => {
        let text: string;
        beforeEach(() => {
          text = durationText(englishT, seconds);
        });

        it(rule, () => {
          assert.equal(text, expected);
        });
      });
    }
  });

  describe('The rereadDialogTitle() function', () => {
    describe('When the book is named', () => {
      let title: string;
      beforeEach(() => {
        title = rereadDialogTitle(englishT, 'Example Book');
      });

      it('should ask whether to re-read it, quoting its title', () => {
        assert.equal(title, 'Re-read “Example Book”?');
      });
    });
  });

  describe('The rereadDialogText() function', () => {
    describe('When the current engine has read enough pages to tell its time', () => {
      let text: RereadDialogText;
      beforeEach(() => {
        text = rereadDialogText(englishT, formatting, samplePreview(), false);
      });

      it('should name the identities left and the engine that re-reads', () => {
        assert.deepEqual([text.sources, text.engine], ['PaddleOCR-VL 1.6', 'PaddleOCR-VL 1.8']);
      });

      it('should give the pages, the time and the disk space, in that order', () => {
        assert.deepEqual(
          text.rows.map(({ label, text: rowText }) => `${label}: ${rowText}`),
          ['Pages: 212 read by 1.6', 'Time: about 9 minutes (2.4 s a page with 1.8)', 'Disk space: about 31 MB more'],
        );
      });

      it('should say how many kept pages it leaves out, and offer to take them', () => {
        assert.deepEqual([text.keptNotice, text.keptChoice], ['3 pages kept by you are left out.', 'Re-read them too']);
      });

      it('should say what the book keeps meanwhile, and that a restore point is saved first', () => {
        assert.equal(
          text.explanation,
          'The book keeps its current text until each page is re-read. Pages you scan meanwhile are read first. A restore point is saved before it starts.',
        );
      });

      it('should count the pages on the launch', () => {
        assert.equal(text.launchLabel, 'Re-read 212 pages');
      });
    });

    describe('When the kept pages are taken too', () => {
      let text: RereadDialogText;
      beforeEach(() => {
        text = rereadDialogText(englishT, formatting, samplePreview(), true);
      });

      it('should count them in the pages and on the launch', () => {
        assert.deepEqual([text.rows[0]?.text, text.launchLabel], ['215 read by 1.6', 'Re-read 215 pages']);
      });
    });

    describe('When the current engine has read too few pages to tell its time', () => {
      let text: RereadDialogText;
      beforeEach(() => {
        text = rereadDialogText(englishT, formatting, previewWithoutTime(), false);
      });

      it('should say that the time is unknown until the engine has read a few pages', () => {
        assert.equal(text.rows[1]?.text, 'unknown until PaddleOCR-VL 1.8 has read a few pages');
      });

      it('should say nothing of kept pages, since none is left out', () => {
        assert.equal(text.keptNotice, null);
      });
    });

    describe('When a page left was read by another family of engines', () => {
      let text: RereadDialogText;
      beforeEach(() => {
        const preview = samplePreview();
        const sources = [...preview.pages.sources, { engine: OTHER_FAMILY_ENGINE, pageCount: 4 }];
        text = rereadDialogText(englishT, formatting, { ...preview, pages: { ...preview.pages, sources } }, false);
      });

      it('should name the other family in full, and the engine that re-reads in full too', () => {
        assert.deepEqual(
          text.rows.slice(0, 2).map(({ text: rowText }) => rowText),
          ['212 read by 1.6, 4 read by ExampleOCR 2', 'about 9 minutes (2.4 s a page with PaddleOCR-VL 1.8)'],
        );
      });
    });

    describe('When every page left to re-read is kept', () => {
      let text: RereadDialogText;
      beforeEach(() => {
        text = rereadDialogText(englishT, formatting, samplePreview({ pages: group() }), false);
      });

      it('should name the identities of the kept pages, which the launch can still take', () => {
        assert.equal(text.sources, 'PaddleOCR-VL 1.6');
      });

      it('should show no cost and no count until the kept pages are taken', () => {
        assert.deepEqual({ rows: text.rows, launchLabel: text.launchLabel }, { rows: [], launchLabel: 'Re-read…' });
      });
    });
  });

  describe('The rereadProgressText() function', () => {
    // A re-read of 212 pages, 87 of them done with, 2 of those failed, and about 5 minutes left.
    const sampleReread = (changes: Partial<DocumentReread> = {}): DocumentReread => {
      return {
        id: 7,
        state: 'running',
        engine: CURRENT_ENGINE,
        pageCount: 212,
        doneCount: 87,
        failedCount: 2,
        secondsLeft: 300,
        startedAt: '2026-12-06T14:02:00+00:00',
        ...changes,
      };
    };
    const sampleReadings = (changes: Partial<DocumentReadings> = {}): DocumentReadings => {
      return sampleDocumentReadings({
        currentEngine: CURRENT_ENGINE,
        engines: [
          { engine: OLDER_ENGINE, pageCount: 125, isCurrent: false },
          { engine: CURRENT_ENGINE, pageCount: 117, isCurrent: true },
        ],
        stalePageCount: 125,
        rereadablePageCount: 123,
        ...changes,
      });
    };

    describe('When the re-read runs', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        text = rereadProgressText(englishT, sampleReread(), sampleReadings());
      });

      it('should name the engine it re-reads with, the pages done with and the time left', () => {
        assert.equal(
          `${text.heading} · ${text.details}`,
          'Re-reading with PaddleOCR-VL 1.8 · 87 of 212 · about 5 minutes left',
        );
      });

      it('should count the failed re-reads, naming the text their pages keep', () => {
        assert.equal(text.failedNotice, '2 re-reads failed: those pages keep their 1.6 text.');
      });

      it('should not say that it is paused', () => {
        assert.equal(text.pausedNotice, null);
      });
    });

    describe('When the re-read is paused', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        text = rereadProgressText(englishT, sampleReread({ state: 'paused' }), sampleReadings());
      });

      it('should say that it is paused, with the pages done with and no time left', () => {
        assert.equal(`${text.heading} · ${text.details}`, 'Re-read paused · 87 of 212');
      });

      it('should say that it stays paused until it is resumed', () => {
        assert.equal(text.pausedNotice, 'It stays paused, even after a restart, until you resume it.');
      });
    });

    describe('When the time left is unknown', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        text = rereadProgressText(englishT, sampleReread({ secondsLeft: null }), sampleReadings());
      });

      it('should give the pages done with alone', () => {
        assert.equal(text.details, '87 of 212');
      });
    });

    describe('When no re-read failed', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        text = rereadProgressText(englishT, sampleReread({ failedCount: 0 }), sampleReadings());
      });

      it('should say nothing of failures', () => {
        assert.equal(text.failedNotice, null);
      });
    });

    describe('When one re-read failed', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        text = rereadProgressText(englishT, sampleReread({ failedCount: 1 }), sampleReadings());
      });

      it('should speak of that page alone', () => {
        assert.equal(text.failedNotice, '1 re-read failed: that page keeps its 1.6 text.');
      });
    });

    describe('When the pages left were read by several engines', () => {
      let text: RereadProgressText;
      beforeEach(() => {
        const readings = sampleReadings({
          engines: [
            { engine: OLDER_ENGINE, pageCount: 120, isCurrent: false },
            { engine: OTHER_FAMILY_ENGINE, pageCount: 5, isCurrent: false },
            { engine: CURRENT_ENGINE, pageCount: 117, isCurrent: true },
          ],
        });
        text = rereadProgressText(englishT, sampleReread(), readings);
      });

      it('should say that the failed pages keep their text, without naming one engine', () => {
        assert.equal(text.failedNotice, '2 re-reads failed: those pages keep their text.');
      });
    });
  });
});
