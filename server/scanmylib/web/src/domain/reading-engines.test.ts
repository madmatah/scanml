import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { sampleDocumentReadings, sampleEngine } from './reading-engines.test-support.ts';
import {
  canFilterStalePages,
  countKeptPages,
  type DocumentReadings,
  type EngineIdentity,
  type EngineLabel,
  type EngineName,
  engineIdentityKey,
  engineNameOf,
  type FilteredPage,
  filterPages,
  hasReadings,
  labelEngineReadings,
  labelReread,
  markStalePages,
  type OfferedPageFilter,
  offeredPageFilters,
  type PageFilter,
  pageFilterInEffect,
  type RereadLabels,
  type StalePageMark,
  stalePageMarkOf,
} from './reading-engines.ts';

interface SamplePage extends FilteredPage {
  readonly id: string;
}

const ENGINE_NAME = 'example-engine';
const PIPELINE_VERSION = '1';
const PAGE_COUNT = 3;
const STALE_PAGE_COUNT = 212;
const CURRENT_PAGE_COUNT = 30;
const KEPT_PAGE_COUNT = 2;
const NO_KEPT_PAGE = 0;
const OLDER_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const UNKNOWN_ENGINE = sampleEngine({ name: null, model: null, pipelineVersion: null });

const readingsAgainstCurrent = (olderEngine: EngineIdentity, currentEngine: EngineIdentity): DocumentReadings => {
  return sampleDocumentReadings({
    currentEngine,
    engines: [
      { engine: olderEngine, pageCount: STALE_PAGE_COUNT, isCurrent: false },
      { engine: currentEngine, pageCount: CURRENT_PAGE_COUNT, isCurrent: true },
    ],
    stalePageCount: STALE_PAGE_COUNT,
  });
};

const readingsWithoutCurrent = (olderEngine: EngineIdentity, currentEngine: EngineIdentity): DocumentReadings => {
  return sampleDocumentReadings({
    currentEngine: null,
    engines: [
      { engine: olderEngine, pageCount: STALE_PAGE_COUNT, isCurrent: null },
      { engine: currentEngine, pageCount: CURRENT_PAGE_COUNT, isCurrent: null },
    ],
    stalePageCount: null,
  });
};

const labelsOf = (engines: readonly EngineIdentity[]): EngineLabel[] => {
  return labelEngineReadings(engines.map((engine) => ({ engine, pageCount: PAGE_COUNT, isCurrent: null }))).map(
    ({ label }) => label,
  );
};

describe('The reading engines', () => {
  describe('The engineNameOf() function', () => {
    const rows: { situation: string; engine: EngineIdentity; expected: EngineName | null }[] = [
      {
        situation: 'When the model ends with a hyphen and a dotted version',
        engine: sampleEngine({ model: 'PaddleOCR-VL-1.8' }),
        expected: { family: 'PaddleOCR-VL', version: '1.8' },
      },
      {
        situation: 'When the model ends with a hyphen and a whole version',
        engine: sampleEngine({ model: 'FakeOCR-2' }),
        expected: { family: 'FakeOCR', version: '2' },
      },
      {
        situation: 'When the model ends with an underscore and a version of three parts',
        engine: sampleEngine({ model: 'Foo_1.8.2' }),
        expected: { family: 'Foo', version: '1.8.2' },
      },
      {
        situation: 'When the model ends with a space and a version',
        engine: sampleEngine({ model: 'Foo 3' }),
        expected: { family: 'Foo', version: '3' },
      },
      {
        situation: 'When the version starts with a lowercase v',
        engine: sampleEngine({ model: 'Foo-v2' }),
        expected: { family: 'Foo', version: 'v2' },
      },
      {
        situation: 'When the version starts with an uppercase V',
        engine: sampleEngine({ model: 'Foo-V2' }),
        expected: { family: 'Foo', version: 'V2' },
      },
      {
        situation: 'When the family ends in digits',
        engine: sampleEngine({ model: 'GPT4-2' }),
        expected: { family: 'GPT4', version: '2' },
      },
      {
        situation: 'When the model has no version',
        engine: sampleEngine({ model: 'FakeOCR' }),
        expected: { family: 'FakeOCR', version: null },
      },
      {
        situation: 'When the model is only a version, with no family before it',
        engine: sampleEngine({ model: '1.8' }),
        expected: { family: '1.8', version: null },
      },
      {
        situation: 'When the model ends with a separator',
        engine: sampleEngine({ model: 'Foo-' }),
        expected: { family: 'Foo-', version: null },
      },
      {
        situation: 'When the engine declares no model',
        engine: sampleEngine({ name: 'example-engine-3', model: null }),
        expected: { family: 'example-engine', version: '3' },
      },
      {
        situation: 'When the engine declares neither its model nor its name',
        engine: sampleEngine({ name: null, model: null }),
        expected: null,
      },
    ];

    for (const { situation, engine, expected } of rows) {
      describe(situation, () => {
        let engineName: EngineName | null;
        beforeEach(() => {
          engineName = engineNameOf(engine);
        });

        it('should split it into its family and its version only where a family precedes a separator and a version', () => {
          assert.deepEqual(engineName, expected);
        });
      });
    }
  });

  describe('The labelEngineReadings() function', () => {
    describe('When each engine shows a label of its own', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ model: 'PaddleOCR-VL-1.6' }),
          sampleEngine({ model: 'PaddleOCR-VL-1.8' }),
          sampleEngine({ model: 'FakeOCR' }),
        ]);
      });

      it('should show each name with its version apart, and nothing more', () => {
        assert.deepEqual(labels, [
          { engineName: 'PaddleOCR-VL 1.6', details: [] },
          { engineName: 'PaddleOCR-VL 1.8', details: [] },
          { engineName: 'FakeOCR', details: [] },
        ]);
      });
    });

    describe('When the engine declares neither its model nor its name', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([sampleEngine({ name: null, model: null })]);
      });

      it('should give no name, which the screen calls an unknown engine', () => {
        assert.deepEqual(labels, [{ engineName: null, details: [] }]);
      });
    });

    describe('When two engines differ only in the case of their model', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([sampleEngine({ model: 'FakeOCR-2' }), sampleEngine({ model: 'fakeocr-2' })]);
      });

      it('should keep them as they are, since the comparison of labels is case-sensitive and they show apart', () => {
        assert.deepEqual(labels, [
          { engineName: 'FakeOCR 2', details: [] },
          { engineName: 'fakeocr 2', details: [] },
        ]);
      });
    });

    describe('When two engines share a label and differ in their pipeline version', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ model: 'FakeOCR', pipelineVersion: '0' }),
          sampleEngine({ model: 'FakeOCR', pipelineVersion: PIPELINE_VERSION }),
          sampleEngine({ model: 'PaddleOCR-VL-1.8' }),
        ]);
      });

      it('should add their pipeline version to theirs only', () => {
        assert.deepEqual(labels, [
          { engineName: 'FakeOCR', details: ['0'] },
          { engineName: 'FakeOCR', details: [PIPELINE_VERSION] },
          { engineName: 'PaddleOCR-VL 1.8', details: [] },
        ]);
      });
    });

    describe('When two engines share a label and their pipeline version, and differ in their name', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ name: 'fake-ocr', model: 'FakeOCR', pipelineVersion: PIPELINE_VERSION }),
          sampleEngine({ name: 'other-ocr', model: 'FakeOCR', pipelineVersion: PIPELINE_VERSION }),
        ]);
      });

      it('should add their name and their pipeline version', () => {
        assert.deepEqual(labels, [
          { engineName: 'FakeOCR', details: ['fake-ocr', PIPELINE_VERSION] },
          { engineName: 'FakeOCR', details: ['other-ocr', PIPELINE_VERSION] },
        ]);
      });
    });

    describe('When two engines share a label and declare no pipeline version', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ name: 'fake-ocr', model: 'FakeOCR', pipelineVersion: null }),
          sampleEngine({ name: 'other-ocr', model: 'FakeOCR', pipelineVersion: null }),
        ]);
      });

      it('should leave the missing part out of what tells them apart', () => {
        assert.deepEqual(labels, [
          { engineName: 'FakeOCR', details: ['fake-ocr'] },
          { engineName: 'FakeOCR', details: ['other-ocr'] },
        ]);
      });
    });

    describe('When two unknown engines differ in their pipeline version', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ name: null, model: null, pipelineVersion: '0' }),
          sampleEngine({ name: null, model: null, pipelineVersion: PIPELINE_VERSION }),
        ]);
      });

      it('should tell them apart by their pipeline version', () => {
        assert.deepEqual(labels, [
          { engineName: null, details: ['0'] },
          { engineName: null, details: [PIPELINE_VERSION] },
        ]);
      });
    });

    describe('When two models differ only in their separator, with the same name and pipeline version', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ name: ENGINE_NAME, model: 'Foo-1.8', pipelineVersion: PIPELINE_VERSION }),
          sampleEngine({ name: ENGINE_NAME, model: 'Foo_1.8', pipelineVersion: PIPELINE_VERSION }),
        ]);
      });

      it('should show each identity as declared, so that no two lines read the same', () => {
        assert.deepEqual(labels, [
          { declared: { name: ENGINE_NAME, model: 'Foo-1.8', pipelineVersion: PIPELINE_VERSION } },
          { declared: { name: ENGINE_NAME, model: 'Foo_1.8', pipelineVersion: PIPELINE_VERSION } },
        ]);
      });
    });

    describe('When an engine declares no model and another declares its name as theirs, with the same pipeline version', () => {
      let labels: EngineLabel[];
      beforeEach(() => {
        labels = labelsOf([
          sampleEngine({ name: 'Foo', model: null, pipelineVersion: PIPELINE_VERSION }),
          sampleEngine({ name: 'Foo', model: 'Foo', pipelineVersion: PIPELINE_VERSION }),
        ]);
      });

      it('should show each identity as declared, so that the missing model tells them apart', () => {
        assert.deepEqual(labels, [
          { declared: { name: 'Foo', model: null, pipelineVersion: PIPELINE_VERSION } },
          { declared: { name: 'Foo', model: 'Foo', pipelineVersion: PIPELINE_VERSION } },
        ]);
      });
    });
  });

  describe('The engineIdentityKey() function', () => {
    describe('When two identities differ in one part only', () => {
      let keys: string[];
      beforeEach(() => {
        keys = [sampleEngine({ pipelineVersion: '0' }), sampleEngine({ pipelineVersion: PIPELINE_VERSION })].map(
          engineIdentityKey,
        );
      });

      it('should give them different keys', () => {
        assert.notEqual(keys[0], keys[1]);
      });
    });

    describe('When a part is missing or written as the word null', () => {
      let keys: string[];
      beforeEach(() => {
        keys = [sampleEngine({ pipelineVersion: null }), sampleEngine({ pipelineVersion: 'null' })].map(
          engineIdentityKey,
        );
      });

      it('should give them different keys, so that a declared word never stands for a missing part', () => {
        assert.notEqual(keys[0], keys[1]);
      });
    });
  });

  describe('The hasReadings() function', () => {
    describe('When no page of the document has a reading', () => {
      let isRead: boolean;
      beforeEach(() => {
        isRead = hasReadings(sampleDocumentReadings({ engines: [] }));
      });

      it('should say so, so that the screen shows no readings', () => {
        assert.equal(isRead, false);
      });
    });

    describe('When one page of the document has a reading', () => {
      let isRead: boolean;
      beforeEach(() => {
        isRead = hasReadings(
          sampleDocumentReadings({ engines: [{ engine: sampleEngine(), pageCount: 1, isCurrent: true }] }),
        );
      });

      it('should say that the document has readings to show', () => {
        assert.equal(isRead, true);
      });
    });
  });

  describe('The stalePageMarkOf() function', () => {
    const rows: {
      situation: string;
      olderEngine: EngineIdentity;
      currentEngine: EngineIdentity;
      expected: StalePageMark;
    }[] = [
      {
        situation: 'When the older engine is of the current engine’s family, both with a version',
        olderEngine: OLDER_ENGINE,
        currentEngine: CURRENT_ENGINE,
        expected: { version: '1.6', label: { engineName: 'PaddleOCR-VL 1.6', details: [] } },
      },
      {
        situation: 'When the older engine is of another family',
        olderEngine: sampleEngine({ model: 'FakeOCR-2' }),
        currentEngine: CURRENT_ENGINE,
        expected: { version: null, label: { engineName: 'FakeOCR 2', details: [] } },
      },
      {
        situation: 'When the families differ only in their case',
        olderEngine: sampleEngine({ model: 'paddleocr-vl-1.6' }),
        currentEngine: CURRENT_ENGINE,
        expected: { version: null, label: { engineName: 'paddleocr-vl 1.6', details: [] } },
      },
      {
        situation: 'When the older engine has no version',
        olderEngine: sampleEngine({ model: 'FakeOCR' }),
        currentEngine: sampleEngine({ model: 'FakeOCR-2' }),
        expected: { version: null, label: { engineName: 'FakeOCR', details: [] } },
      },
      {
        situation: 'When the current engine has no version',
        olderEngine: sampleEngine({ model: 'FakeOCR-2' }),
        currentEngine: sampleEngine({ model: 'FakeOCR' }),
        expected: { version: null, label: { engineName: 'FakeOCR 2', details: [] } },
      },
      {
        situation: 'When the older engine’s model is only a version, with no family',
        olderEngine: sampleEngine({ model: '1.6' }),
        currentEngine: sampleEngine({ model: '1.8' }),
        expected: { version: null, label: { engineName: '1.6', details: [] } },
      },
      {
        situation: 'When the older engine declared nothing',
        olderEngine: UNKNOWN_ENGINE,
        currentEngine: CURRENT_ENGINE,
        expected: { version: null, label: { engineName: null, details: [] } },
      },
      {
        situation: 'When the older engine has the current engine’s family and version, and another pipeline version',
        olderEngine: sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.7' }),
        currentEngine: CURRENT_ENGINE,
        expected: { version: null, label: { engineName: 'PaddleOCR-VL 1.8', details: ['v1.7'] } },
      },
      {
        situation: 'When the older engine has the current engine’s family and version, and another name',
        olderEngine: sampleEngine({ name: ENGINE_NAME, model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' }),
        currentEngine: CURRENT_ENGINE,
        expected: { version: null, label: { engineName: 'PaddleOCR-VL 1.8', details: [ENGINE_NAME, 'v1.8'] } },
      },
      {
        situation: 'When the older engine shares the current engine’s label',
        olderEngine: sampleEngine({ model: 'FakeOCR', pipelineVersion: '0' }),
        currentEngine: sampleEngine({ model: 'FakeOCR', pipelineVersion: PIPELINE_VERSION }),
        expected: { version: null, label: { engineName: 'FakeOCR', details: ['0'] } },
      },
    ];

    for (const { situation, olderEngine, currentEngine, expected } of rows) {
      describe(situation, () => {
        let mark: StalePageMark | null;
        beforeEach(() => {
          const marks = markStalePages(readingsAgainstCurrent(olderEngine, currentEngine));
          mark = stalePageMarkOf({ readingEngine: olderEngine }, marks);
        });

        it('should show the version alone only beside a current engine of the same family and another version, and the label otherwise', () => {
          assert.deepEqual(mark, expected);
        });
      });
    }

    describe('When the current engine read the page', () => {
      let mark: StalePageMark | null;
      beforeEach(() => {
        const marks = markStalePages(readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE));
        mark = stalePageMarkOf({ readingEngine: CURRENT_ENGINE }, marks);
      });

      it('should give no mark', () => {
        assert.equal(mark, null);
      });
    });

    describe('When the page has no reading', () => {
      let mark: StalePageMark | null;
      beforeEach(() => {
        const marks = markStalePages(readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE));
        mark = stalePageMarkOf({ readingEngine: null }, marks);
      });

      it('should give no mark', () => {
        assert.equal(mark, null);
      });
    });

    describe('When the current engine is unknown', () => {
      let mark: StalePageMark | null;
      beforeEach(() => {
        const marks = markStalePages(readingsWithoutCurrent(OLDER_ENGINE, CURRENT_ENGINE));
        mark = stalePageMarkOf({ readingEngine: OLDER_ENGINE }, marks);
      });

      it('should give no mark, since no page is known to be stale', () => {
        assert.equal(mark, null);
      });
    });
  });

  describe('The canFilterStalePages() function', () => {
    describe('When the document has stale pages', () => {
      let canFilter: boolean;
      beforeEach(() => {
        canFilter = canFilterStalePages(readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE));
      });

      it('should allow the filter', () => {
        assert.equal(canFilter, true);
      });
    });

    describe('When the document has no stale page', () => {
      let canFilter: boolean;
      beforeEach(() => {
        canFilter = canFilterStalePages(sampleDocumentReadings({ stalePageCount: 0 }));
      });

      it('should not allow the filter, which would show an empty grid', () => {
        assert.equal(canFilter, false);
      });
    });

    describe('When the number of stale pages is unknown', () => {
      let canFilter: boolean;
      beforeEach(() => {
        canFilter = canFilterStalePages(readingsWithoutCurrent(OLDER_ENGINE, CURRENT_ENGINE));
      });

      it('should not allow the filter while the engine cannot be reached', () => {
        assert.equal(canFilter, false);
      });
    });
  });

  describe('The pageFilterInEffect() function', () => {
    describe('When the stale pages are chosen and the document has some', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('stale', readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE), NO_KEPT_PAGE);
      });

      it('should show the stale pages', () => {
        assert.equal(filter, 'stale');
      });
    });

    describe('When the stale pages are chosen and a reload left none', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('stale', sampleDocumentReadings({ stalePageCount: 0 }), NO_KEPT_PAGE);
      });

      it('should show all the pages, so that the grid is never left empty', () => {
        assert.equal(filter, 'all');
      });
    });

    describe('When the stale pages are chosen and the engine can no longer be reached', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('stale', readingsWithoutCurrent(OLDER_ENGINE, CURRENT_ENGINE), NO_KEPT_PAGE);
      });

      it('should show all the pages', () => {
        assert.equal(filter, 'all');
      });
    });

    describe('When the kept pages are chosen and the document has some', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('kept', readingsWithoutCurrent(OLDER_ENGINE, CURRENT_ENGINE), KEPT_PAGE_COUNT);
      });

      it('should show the kept pages, whether the engine can be reached or not', () => {
        assert.equal(filter, 'kept');
      });
    });

    describe('When the kept pages are chosen and a reload left none', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('kept', readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE), NO_KEPT_PAGE);
      });

      it('should show all the pages, so that the grid is never left empty', () => {
        assert.equal(filter, 'all');
      });
    });

    describe('When all the pages are chosen', () => {
      let filter: PageFilter;
      beforeEach(() => {
        filter = pageFilterInEffect('all', readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE), KEPT_PAGE_COUNT);
      });

      it('should show all the pages', () => {
        assert.equal(filter, 'all');
      });
    });
  });

  describe('The filterPages() function', () => {
    const pages: SamplePage[] = [
      { id: 'read-by-the-current-engine', readingEngine: CURRENT_ENGINE, isKept: false },
      { id: 'first-read-by-an-older-engine', readingEngine: OLDER_ENGINE, isKept: false },
      { id: 'kept-on-an-older-engine', readingEngine: OLDER_ENGINE, isKept: true },
      { id: 'without-a-reading', readingEngine: null, isKept: false },
      { id: 'kept-on-the-current-engine', readingEngine: CURRENT_ENGINE, isKept: true },
    ];
    const staleMarks = markStalePages(readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE));

    describe('When all the pages are chosen', () => {
      let shownPageIds: string[];
      beforeEach(() => {
        shownPageIds = filterPages(pages, 'all', staleMarks).map(({ id }) => id);
      });

      it('should keep every page in its order', () => {
        assert.deepEqual(shownPageIds, [
          'read-by-the-current-engine',
          'first-read-by-an-older-engine',
          'kept-on-an-older-engine',
          'without-a-reading',
          'kept-on-the-current-engine',
        ]);
      });
    });

    describe('When the stale pages are chosen', () => {
      let shownPageIds: string[];
      beforeEach(() => {
        shownPageIds = filterPages(pages, 'stale', staleMarks).map(({ id }) => id);
      });

      it('should keep only the pages an older engine read, in their order', () => {
        assert.deepEqual(shownPageIds, ['first-read-by-an-older-engine', 'kept-on-an-older-engine']);
      });
    });

    describe('When the kept pages are chosen', () => {
      let shownPageIds: string[];
      beforeEach(() => {
        shownPageIds = filterPages(pages, 'kept', staleMarks).map(({ id }) => id);
      });

      it('should keep only the pages their owner kept, whichever engine read them, in their order', () => {
        assert.deepEqual(shownPageIds, ['kept-on-an-older-engine', 'kept-on-the-current-engine']);
      });
    });
  });

  describe('The countKeptPages() function', () => {
    describe('When some pages of the document are kept', () => {
      let keptPageCount: number;
      beforeEach(() => {
        keptPageCount = countKeptPages([
          { readingEngine: OLDER_ENGINE, isKept: true },
          { readingEngine: CURRENT_ENGINE, isKept: false },
          { readingEngine: CURRENT_ENGINE, isKept: true },
        ]);
      });

      it('should count them', () => {
        assert.equal(keptPageCount, KEPT_PAGE_COUNT);
      });
    });
  });

  describe('The offeredPageFilters() function', () => {
    const rows: {
      situation: string;
      readings: DocumentReadings;
      keptPageCount: number;
      rule: string;
      expected: OfferedPageFilter[];
    }[] = [
      {
        situation: 'When the document has stale pages and none kept',
        readings: readingsAgainstCurrent(OLDER_ENGINE, CURRENT_ENGINE),
        keptPageCount: NO_KEPT_PAGE,
        rule: 'should offer every filter, the kept pages with their count of zero, unavailable rather than an empty grid',
        expected: [
          { filter: 'all', isAvailable: true },
          { filter: 'stale', pageCount: STALE_PAGE_COUNT, isAvailable: true },
          { filter: 'kept', pageCount: NO_KEPT_PAGE, isAvailable: false },
        ],
      },
      {
        situation: 'When the document has kept pages and no stale one',
        readings: sampleDocumentReadings({ stalePageCount: 0 }),
        keptPageCount: KEPT_PAGE_COUNT,
        rule: 'should offer all the pages and the kept ones, with their count',
        expected: [
          { filter: 'all', isAvailable: true },
          { filter: 'kept', pageCount: KEPT_PAGE_COUNT, isAvailable: true },
        ],
      },
      {
        situation: 'When the document has kept pages and the engine cannot be reached',
        readings: readingsWithoutCurrent(OLDER_ENGINE, CURRENT_ENGINE),
        keptPageCount: KEPT_PAGE_COUNT,
        rule: 'should offer the kept pages, which need no engine to be known',
        expected: [
          { filter: 'all', isAvailable: true },
          { filter: 'kept', pageCount: KEPT_PAGE_COUNT, isAvailable: true },
        ],
      },
      {
        situation: 'When the document has neither stale nor kept pages',
        readings: sampleDocumentReadings({ stalePageCount: 0 }),
        keptPageCount: NO_KEPT_PAGE,
        rule: 'should offer no filter, rather than filters of no page',
        expected: [],
      },
    ];

    for (const { situation, readings, keptPageCount, rule, expected } of rows) {
      describe(situation, () => {
        let filters: OfferedPageFilter[];
        beforeEach(() => {
          filters = offeredPageFilters(readings, keptPageCount);
        });

        it(rule, () => {
          assert.deepEqual(filters, expected);
        });
      });
    }
  });

  describe('The labelReread() function', () => {
    const rows: {
      situation: string;
      currentEngine: EngineIdentity | null;
      readingEngine: EngineIdentity | null;
      expected: RereadLabels;
      rule: string;
    }[] = [
      {
        situation: 'When an older version of the current engine’s family read the page',
        currentEngine: CURRENT_ENGINE,
        readingEngine: OLDER_ENGINE,
        expected: { engine: 'PaddleOCR-VL 1.8', reading: '1.6' },
        rule: 'should name the current engine, and the reading by its version alone',
      },
      {
        situation: 'When an engine of another family read the page',
        currentEngine: CURRENT_ENGINE,
        readingEngine: sampleEngine({ model: 'Tesseract-5' }),
        expected: { engine: 'PaddleOCR-VL 1.8', reading: 'Tesseract 5' },
        rule: 'should name the reading in full, since its version alone would not say which engine it is',
      },
      {
        situation: 'When the current engine read the page',
        currentEngine: CURRENT_ENGINE,
        readingEngine: CURRENT_ENGINE,
        expected: { engine: 'PaddleOCR-VL 1.8', reading: 'PaddleOCR-VL 1.8' },
        rule: 'should name the reading in full, as the current engine',
      },
      {
        situation: 'When the current engine is unknown',
        currentEngine: null,
        readingEngine: OLDER_ENGINE,
        expected: { engine: null, reading: 'PaddleOCR-VL 1.6' },
        rule: 'should name no engine, and the reading in full, since no family is known to compare with',
      },
      {
        situation: 'When the current engine names nothing',
        currentEngine: UNKNOWN_ENGINE,
        readingEngine: OLDER_ENGINE,
        expected: { engine: null, reading: 'PaddleOCR-VL 1.6' },
        rule: 'should name no engine, and the reading in full',
      },
      {
        situation: 'When the page has no recorded reading',
        currentEngine: CURRENT_ENGINE,
        readingEngine: null,
        expected: { engine: 'PaddleOCR-VL 1.8', reading: null },
        rule: 'should name no reading',
      },
      {
        situation: 'When the reading names no engine',
        currentEngine: CURRENT_ENGINE,
        readingEngine: UNKNOWN_ENGINE,
        expected: { engine: 'PaddleOCR-VL 1.8', reading: null },
        rule: 'should name no reading',
      },
    ];

    for (const { situation, currentEngine, readingEngine, expected, rule } of rows) {
      describe(situation, () => {
        let labels: RereadLabels;
        beforeEach(() => {
          labels = labelReread(currentEngine, readingEngine);
        });

        it(rule, () => {
          assert.deepEqual(labels, expected);
        });
      });
    }
  });
});
