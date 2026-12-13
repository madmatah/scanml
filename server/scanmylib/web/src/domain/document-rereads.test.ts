import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import {
  canLaunchReread,
  labelRereadEngines,
  type RereadEngineLabels,
  type RereadGroup,
  type RereadOffer,
  type RereadPreview,
  type RereadSource,
  rereadOffer,
  selectRereadPages,
  shortEngineName,
  shownRereadSources,
} from './document-rereads.ts';
import { sampleDocumentReadings, sampleEngine } from './reading-engines.test-support.ts';
import type { DocumentReadings, EngineIdentity } from './reading-engines.ts';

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

  describe('The rereadOffer() function', () => {
    const situations: { situation: string; readings: DocumentReadings; rule: string; expected: RereadOffer }[] = [
      {
        situation: 'When pages read by an older version of the engine are to be re-read',
        readings: staleReadings(),
        rule: 'should offer to re-read them, counted, with the engine by its version',
        expected: { kind: 'counted', pageCount: 212, engineName: '1.8' },
      },
      {
        situation: 'When the engine cannot be reached',
        readings: staleReadings({ currentEngine: null, stalePageCount: null, rereadablePageCount: null }),
        rule: 'should show the re-read unavailable, since nothing can be re-read without the engine',
        expected: { kind: 'unavailable' },
      },
      {
        situation: 'When every stale page is kept or waits to be read',
        readings: staleReadings({ rereadablePageCount: 0 }),
        rule: 'should offer the re-read without a count, so that the kept pages can be taken',
        expected: { kind: 'uncounted' },
      },
      {
        situation: 'When the current engine read every page',
        readings: staleReadings({ stalePageCount: 0, rereadablePageCount: 0 }),
        rule: 'should offer nothing',
        expected: { kind: 'none' },
      },
    ];

    for (const { situation, readings, rule, expected } of situations) {
      describe(situation, () => {
        let offer: RereadOffer;
        beforeEach(() => {
          offer = rereadOffer(readings);
        });

        it(rule, () => {
          assert.deepEqual(offer, expected);
        });
      });
    }
  });
});
