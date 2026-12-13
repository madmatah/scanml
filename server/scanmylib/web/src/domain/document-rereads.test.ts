import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import {
  canLaunchReread,
  countKeptStalePages,
  type DocumentReread,
  labelRereadEngines,
  type MarkedPage,
  markPages,
  type PageMark,
  pageMarkOf,
  type RereadEngineLabels,
  type RereadGroup,
  type RereadOffer,
  type RereadPreview,
  type RereadSource,
  rereadOffer,
  rereadProgressRatio,
  rereadSourcesOf,
  type StaleCandidatePage,
  selectRereadPages,
  shortEngineName,
  shownRereadSources,
} from './document-rereads.ts';
import { sampleDocumentReadings, sampleEngine } from './reading-engines.test-support.ts';
import type { DocumentReadings, EngineIdentity, StalePageMark } from './reading-engines.ts';

const OLDER_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
const OLDEST_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.5', pipelineVersion: 'v1.5' });
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const OTHER_FAMILY_ENGINE = sampleEngine({ name: 'example-engine', model: 'ExampleOCR-2', pipelineVersion: '2' });
const SAME_MODEL_OTHER_PIPELINE = sampleEngine({
  name: 'paddleocr-vl',
  model: 'PaddleOCR-VL-1.8',
  pipelineVersion: 'v1.7',
});

const group = (changes: Partial<RereadGroup> = {}): RereadGroup => {
  return { sources: [], pageCount: 0, addedBytes: 0, estimatedSeconds: 0, ...changes };
};

// A 212-page book read by 1.6, with 3 more pages kept by their owner, 2 of them read by 1.5.
const samplePreview = (changes: Partial<RereadPreview> = {}): RereadPreview => {
  return {
    engine: CURRENT_ENGINE,
    secondsPerPage: 2.4,
    pages: group({
      sources: [{ engine: OLDER_ENGINE, pageCount: 212 }],
      pageCount: 212,
      addedBytes: 31000000,
      estimatedSeconds: 508.5,
    }),
    keptPages: group({
      sources: [
        { engine: OLDEST_ENGINE, pageCount: 2 },
        { engine: OLDER_ENGINE, pageCount: 1 },
      ],
      pageCount: 3,
      addedBytes: 438679,
      estimatedSeconds: 7.5,
    }),
    ...changes,
  };
};

// A re-read of 212 pages, 87 of them done with, 2 of those failed.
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

const staleReadings = (changes: Partial<DocumentReadings> = {}): DocumentReadings => {
  return sampleDocumentReadings({
    currentEngine: CURRENT_ENGINE,
    engines: [
      { engine: OLDER_ENGINE, pageCount: 215, isCurrent: false },
      { engine: CURRENT_ENGINE, pageCount: 30, isCurrent: true },
    ],
    stalePageCount: 215,
    rereadablePageCount: 212,
    ...changes,
  });
};

describe('The re-reads of a document', () => {
  describe('The selectRereadPages() function', () => {
    describe('When the kept pages are left out', () => {
      let selection: RereadGroup;
      beforeEach(() => {
        selection = selectRereadPages(samplePreview(), false);
      });

      it('should take the pages that the launch takes by default, as they are', () => {
        assert.deepEqual(selection, samplePreview().pages);
      });
    });

    describe('When the kept pages are re-read too', () => {
      let selection: RereadGroup;
      beforeEach(() => {
        selection = selectRereadPages(samplePreview(), true);
      });

      it('should add the pages, the disk space and the time of the two groups', () => {
        assert.deepEqual(
          { pageCount: selection.pageCount, addedBytes: selection.addedBytes, seconds: selection.estimatedSeconds },
          { pageCount: 215, addedBytes: 31438679, seconds: 516 },
        );
      });

      it('should count each identity once, the most pages first', () => {
        assert.deepEqual(selection.sources, [
          { engine: OLDER_ENGINE, pageCount: 213 },
          { engine: OLDEST_ENGINE, pageCount: 2 },
        ]);
      });
    });

    describe('When the time of a page is unknown', () => {
      let selection: RereadGroup;
      beforeEach(() => {
        const preview = samplePreview();
        selection = selectRereadPages(
          {
            ...preview,
            secondsPerPage: null,
            pages: { ...preview.pages, estimatedSeconds: null },
            keptPages: { ...preview.keptPages, estimatedSeconds: null },
          },
          true,
        );
      });

      it('should leave the time of the whole unknown', () => {
        assert.equal(selection.estimatedSeconds, null);
      });
    });
  });

  describe('The canLaunchReread() function', () => {
    describe('When every page left to re-read is kept, and the kept pages are left out', () => {
      let canLaunch: boolean;
      beforeEach(() => {
        canLaunch = canLaunchReread(selectRereadPages(samplePreview({ pages: group() }), false));
      });

      it('should wait for the kept pages to be taken', () => {
        assert.equal(canLaunch, false);
      });
    });

    describe('When the kept pages are taken', () => {
      let canLaunch: boolean;
      beforeEach(() => {
        canLaunch = canLaunchReread(selectRereadPages(samplePreview({ pages: group() }), true));
      });

      it('should let the re-read launch', () => {
        assert.equal(canLaunch, true);
      });
    });
  });

  describe('The shownRereadSources() function', () => {
    describe('When the launch takes pages', () => {
      let sources: readonly RereadSource[];
      beforeEach(() => {
        const preview = samplePreview();
        sources = shownRereadSources(preview, selectRereadPages(preview, false));
      });

      it('should name the identities that those pages leave', () => {
        assert.deepEqual(sources, [{ engine: OLDER_ENGINE, pageCount: 212 }]);
      });
    });

    describe('When only the kept pages are left to re-read, and they are left out', () => {
      let sources: readonly RereadSource[];
      beforeEach(() => {
        const preview = samplePreview({ pages: group() });
        sources = shownRereadSources(preview, selectRereadPages(preview, false));
      });

      it('should name the identities that the kept pages leave, which the launch can still take', () => {
        assert.deepEqual(sources, samplePreview().keptPages.sources);
      });
    });
  });

  describe('The shortEngineName() function', () => {
    const situations: { situation: string; sources: EngineIdentity[]; rule: string; expected: string }[] = [
      {
        situation: 'When every page left was read by another version of the same family',
        sources: [OLDER_ENGINE, OLDEST_ENGINE],
        rule: 'should name the engine by its version alone',
        expected: '1.8',
      },
      {
        situation: 'When a page left was read by another family',
        sources: [OLDER_ENGINE, OTHER_FAMILY_ENGINE],
        rule: 'should name the engine in full, since its version alone would read as the other family’s',
        expected: 'PaddleOCR-VL 1.8',
      },
      {
        situation: 'When a page left was read by the same version, with another pipeline',
        sources: [SAME_MODEL_OTHER_PIPELINE],
        rule: 'should name the engine in full, since its version tells it apart from nothing',
        expected: 'PaddleOCR-VL 1.8',
      },
    ];

    for (const { situation, sources, rule, expected } of situations) {
      describe(situation, () => {
        let name: string | null;
        beforeEach(() => {
          name = shortEngineName(CURRENT_ENGINE, sources);
        });

        it(rule, () => {
          assert.equal(name, expected);
        });
      });
    }
  });

  describe('The labelRereadEngines() function', () => {
    describe('When the pages left were read by older versions of the same family', () => {
      let labels: RereadEngineLabels;
      beforeEach(() => {
        labels = labelRereadEngines(CURRENT_ENGINE, [
          { engine: OLDER_ENGINE, pageCount: 212 },
          { engine: OLDEST_ENGINE, pageCount: 2 },
        ]);
      });

      it('should label each engine by its shown name', () => {
        assert.deepEqual(
          { sources: labels.sources.map(({ label }) => label), engine: labels.engine },
          {
            sources: [
              { engineName: 'PaddleOCR-VL 1.6', details: [] },
              { engineName: 'PaddleOCR-VL 1.5', details: [] },
            ],
            engine: { engineName: 'PaddleOCR-VL 1.8', details: [] },
          },
        );
      });

      it('should give each identity left its version beside the engine that re-reads, with its pages', () => {
        assert.deepEqual(
          labels.sources.map(({ pageCount, version }) => ({ pageCount, version })),
          [
            { pageCount: 212, version: '1.6' },
            { pageCount: 2, version: '1.5' },
          ],
        );
      });
    });

    describe('When a page left was read by the same model with another pipeline', () => {
      let labels: RereadEngineLabels;
      beforeEach(() => {
        labels = labelRereadEngines(CURRENT_ENGINE, [{ engine: SAME_MODEL_OTHER_PIPELINE, pageCount: 4 }]);
      });

      it('should tell the two apart by their pipelines', () => {
        assert.deepEqual(
          [labels.sources[0]?.label, labels.engine],
          [
            { engineName: 'PaddleOCR-VL 1.8', details: ['v1.7'] },
            { engineName: 'PaddleOCR-VL 1.8', details: ['v1.8'] },
          ],
        );
      });
    });
  });

  describe('The countKeptStalePages() function', () => {
    const page = (changes: Partial<StaleCandidatePage> = {}): StaleCandidatePage => {
      return { status: 'done', isKept: true, readingEngine: OLDER_ENGINE, ...changes };
    };
    const situations: {
      situation: string;
      pages: StaleCandidatePage[];
      currentEngine: EngineIdentity | null;
      rule: string;
      expected: number;
    }[] = [
      {
        situation: 'When kept pages that an older engine read are done',
        pages: [page(), page({ readingEngine: OLDEST_ENGINE }), page({ isKept: false })],
        currentEngine: CURRENT_ENGINE,
        rule: 'should count them, and only the kept ones',
        expected: 2,
      },
      {
        situation: 'When the kept pages that an older engine read wait to be read or failed',
        pages: [page({ status: 'queued' }), page({ status: 'error' })],
        currentEngine: CURRENT_ENGINE,
        rule: 'should count none, since the re-read leaves them out',
        expected: 0,
      },
      {
        situation: 'When the current engine read the kept pages',
        pages: [page({ readingEngine: CURRENT_ENGINE }), page({ readingEngine: null })],
        currentEngine: CURRENT_ENGINE,
        rule: 'should count none, since none is stale',
        expected: 0,
      },
      {
        situation: 'When the engine cannot be reached',
        pages: [page()],
        currentEngine: null,
        rule: 'should count none, since no page can be told stale',
        expected: 0,
      },
    ];

    for (const { situation, pages, currentEngine, rule, expected } of situations) {
      describe(situation, () => {
        let keptStalePageCount: number;
        beforeEach(() => {
          keptStalePageCount = countKeptStalePages(pages, currentEngine);
        });

        it(rule, () => {
          assert.equal(keptStalePageCount, expected);
        });
      });
    }
  });

  describe('The rereadOffer() function', () => {
    const situations: {
      situation: string;
      readings: DocumentReadings;
      keptStalePageCount: number;
      rule: string;
      expected: RereadOffer;
    }[] = [
      {
        situation: 'When pages read by an older version of the engine are to be re-read',
        readings: staleReadings(),
        keptStalePageCount: 3,
        rule: 'should offer to re-read them, counted, with the engine by its version',
        expected: { kind: 'counted', pageCount: 212, engineName: '1.8' },
      },
      {
        situation: 'When the engine cannot be reached',
        readings: staleReadings({ currentEngine: null, stalePageCount: null, rereadablePageCount: null }),
        keptStalePageCount: 0,
        rule: 'should show the re-read unavailable, since nothing can be re-read without the engine',
        expected: { kind: 'unavailable' },
      },
      {
        situation: 'When the only stale pages that a re-read takes are kept',
        readings: staleReadings({ rereadablePageCount: 0 }),
        keptStalePageCount: 3,
        rule: 'should offer the re-read without a count, so that the kept pages can be taken',
        expected: { kind: 'uncounted' },
      },
      {
        situation: 'When every stale page waits to be read or failed, none of them kept',
        readings: staleReadings({ rereadablePageCount: 0 }),
        keptStalePageCount: 0,
        rule: 'should offer nothing, since a re-read would have no page to take',
        expected: { kind: 'none' },
      },
      {
        situation: 'When the current engine read every page',
        readings: staleReadings({ stalePageCount: 0, rereadablePageCount: 0 }),
        keptStalePageCount: 0,
        rule: 'should offer nothing',
        expected: { kind: 'none' },
      },
    ];

    for (const { situation, readings, keptStalePageCount, rule, expected } of situations) {
      describe(situation, () => {
        let offer: RereadOffer;
        beforeEach(() => {
          offer = rereadOffer(readings, keptStalePageCount);
        });

        it(rule, () => {
          assert.deepEqual(offer, expected);
        });
      });
    }
  });

  describe('The rereadProgressRatio() function', () => {
    const situations: { situation: string; reread: DocumentReread; rule: string; expected: number }[] = [
      {
        situation: 'When pages are left to re-read',
        reread: sampleReread({ pageCount: 200, doneCount: 50 }),
        rule: 'should give the share of the pages done with',
        expected: 0.25,
      },
      {
        situation: 'When every page is done with, some of them failed',
        reread: sampleReread({ pageCount: 212, doneCount: 212, failedCount: 2 }),
        rule: 'should give the whole bar, since a failed page is done with too',
        expected: 1,
      },
      {
        situation: 'When the counts go past the pages of the launch',
        reread: sampleReread({ pageCount: 212, doneCount: 213 }),
        rule: 'should keep the bar whole',
        expected: 1,
      },
    ];

    for (const { situation, reread, rule, expected } of situations) {
      describe(situation, () => {
        let ratio: number;
        beforeEach(() => {
          ratio = rereadProgressRatio(reread);
        });

        it(rule, () => {
          assert.equal(ratio, expected);
        });
      });
    }
  });

  describe('The rereadSourcesOf() function', () => {
    describe('When the book holds pages of the re-read’s engine and of older ones', () => {
      let sources: RereadSource[];
      beforeEach(() => {
        const readings = staleReadings({
          engines: [
            { engine: OLDER_ENGINE, pageCount: 125, isCurrent: false },
            { engine: CURRENT_ENGINE, pageCount: 87, isCurrent: true },
            { engine: OLDEST_ENGINE, pageCount: 3, isCurrent: false },
          ],
        });
        sources = rereadSourcesOf(sampleReread({ engine: CURRENT_ENGINE }), readings);
      });

      it('should give the older ones, with their pages, in the order of the readings', () => {
        assert.deepEqual(sources, [
          { engine: OLDER_ENGINE, pageCount: 125 },
          { engine: OLDEST_ENGINE, pageCount: 3 },
        ]);
      });
    });
  });

  describe('The pageMarkOf() function', () => {
    const olderMark: StalePageMark = { version: '1.6', label: { engineName: 'PaddleOCR-VL 1.6', details: [] } };
    const rereadEngineMark: PageMark = {
      kind: 'reread',
      engineName: '1.8',
      label: { engineName: 'PaddleOCR-VL 1.8', details: [] },
    };
    const situations: {
      situation: string;
      page: MarkedPage;
      reread: DocumentReread | null;
      rule: string;
      expected: PageMark | null;
    }[] = [
      {
        situation: 'When the page is being re-read',
        page: { readingEngine: OLDER_ENGINE, reread: { state: 'reading', error: null, documentRereadId: null } },
        reread: sampleReread(),
        rule: 'should mark it as being re-read',
        expected: { kind: 'rereading' },
      },
      {
        situation: 'When the page waits for its re-read',
        page: { readingEngine: OLDER_ENGINE, reread: { state: 'waiting', error: null, documentRereadId: null } },
        reread: sampleReread(),
        rule: 'should mark it as waiting, with the older engine whose text it keeps meanwhile',
        expected: { kind: 'waiting', reading: olderMark },
      },
      {
        situation: 'When the re-read of the page failed',
        page: { readingEngine: OLDER_ENGINE, reread: { state: 'failed', error: 'refused', documentRereadId: null } },
        reread: null,
        rule: 'should mark it as failed, with the older engine whose text it keeps, even once the book’s re-read is over',
        expected: { kind: 'failed', reading: olderMark },
      },
      {
        situation: 'When the page waits for a re-read by the engine that read it',
        page: { readingEngine: CURRENT_ENGINE, reread: { state: 'waiting', error: null, documentRereadId: null } },
        reread: null,
        rule: 'should mark it as waiting, without an older engine',
        expected: { kind: 'waiting', reading: null },
      },
      {
        situation: 'When an older engine read the page, and no re-read of it is asked',
        page: { readingEngine: OLDER_ENGINE, reread: null },
        reread: sampleReread(),
        rule: 'should mark it with the older engine',
        expected: { kind: 'stale', reading: olderMark },
      },
      {
        situation: 'When the engine of the book’s re-read read the page, while the re-read runs',
        page: { readingEngine: CURRENT_ENGINE, reread: null },
        reread: sampleReread(),
        rule: 'should mark it with the engine of the re-read, by its version beside its family',
        expected: rereadEngineMark,
      },
      {
        situation: 'When the engine of the book’s re-read read the page, while the re-read is paused',
        page: { readingEngine: CURRENT_ENGINE, reread: null },
        reread: sampleReread({ state: 'paused' }),
        rule: 'should mark it with the engine of the re-read',
        expected: rereadEngineMark,
      },
      {
        situation: 'When the current engine read the page, and no re-read of the book is under way',
        page: { readingEngine: CURRENT_ENGINE, reread: null },
        reread: null,
        rule: 'should not mark it',
        expected: null,
      },
      {
        situation: 'When the page has no reading',
        page: { readingEngine: null, reread: null },
        reread: sampleReread(),
        rule: 'should not mark it',
        expected: null,
      },
    ];

    for (const { situation, page, reread, rule, expected } of situations) {
      describe(situation, () => {
        let mark: PageMark | null;
        beforeEach(() => {
          mark = pageMarkOf(page, markPages(staleReadings(), reread));
        });

        it(rule, () => {
          assert.deepEqual(mark, expected);
        });
      });
    }
  });
});
