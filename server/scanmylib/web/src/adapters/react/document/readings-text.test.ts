import assert from 'node:assert/strict';
import { before, beforeEach, describe, it } from 'node:test';

import type { TFunction } from 'i18next';
import type { PageMark } from '../../../domain/document-rereads.ts';
import { sampleDocumentReadings, sampleEngine } from '../../../domain/reading-engines.test-support.ts';
import type { DocumentReadings, StalePageMark } from '../../../domain/reading-engines.ts';
import { CATALOGS } from '../../i18next/catalogs.ts';
import { createLocalizationFor } from '../../i18next/localization.test-support.ts';
import {
  engineLabelText,
  type PageFilterButton,
  type PageMarkText,
  pageFilterButtons,
  pageMarkText,
  type ReadingLine,
  readingLines,
  readingsNotice,
  type StalePageMarkText,
  stalePageMarkText,
} from './readings-text.ts';

const OLDER_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const UNKNOWN_ENGINE = sampleEngine({ name: null, model: null, pipelineVersion: null });
const ENGINE_WITHOUT_MODEL = sampleEngine({ name: 'Foo', model: null, pipelineVersion: '1' });
const ENGINE_WHOSE_MODEL_IS_ITS_NAME = sampleEngine({ name: 'Foo', model: 'Foo', pipelineVersion: '1' });

const readingsWithCurrent = (): DocumentReadings => {
  return sampleDocumentReadings({
    currentEngine: CURRENT_ENGINE,
    engines: [
      { engine: OLDER_ENGINE, pageCount: 212, isCurrent: false },
      { engine: CURRENT_ENGINE, pageCount: 30, isCurrent: true },
    ],
    stalePageCount: 212,
  });
};

const readingsWithoutCurrent = (): DocumentReadings => {
  return sampleDocumentReadings({
    currentEngine: null,
    engines: [
      { engine: OLDER_ENGINE, pageCount: 212, isCurrent: null },
      { engine: CURRENT_ENGINE, pageCount: 30, isCurrent: null },
    ],
    stalePageCount: null,
  });
};

const shownLine = ({ label, tag, pageCountText }: ReadingLine): string => {
  return [label, tag?.tone ?? '', tag?.text ?? '', pageCountText].join(' | ');
};

describe('The readings text', () => {
  let englishT: TFunction;
  before(async () => {
    englishT = (await createLocalizationFor(['en-US'], CATALOGS)).i18next.t;
  });

  describe('The readingLines() function', () => {
    describe('When pages were read by an older engine and by the current one', () => {
      let lines: ReadingLine[];
      beforeEach(() => {
        lines = readingLines(englishT, readingsWithCurrent());
      });

      it('should name each engine, tag it older or current, and count its pages', () => {
        assert.deepEqual(lines.map(shownLine), [
          'PaddleOCR-VL 1.6 | older | older engine | 212 pages',
          'PaddleOCR-VL 1.8 | current | current engine | 30 pages',
        ]);
      });

      it('should key each line by its engine, so that two engines never share a key', () => {
        assert.equal(new Set(lines.map(({ key }) => key)).size, 2);
      });
    });

    describe('When the current engine is unknown', () => {
      let lines: ReadingLine[];
      beforeEach(() => {
        lines = readingLines(englishT, readingsWithoutCurrent());
      });

      it('should still count the pages of each engine, and tag none', () => {
        assert.deepEqual(lines.map(shownLine), [
          'PaddleOCR-VL 1.6 |  |  | 212 pages',
          'PaddleOCR-VL 1.8 |  |  | 30 pages',
        ]);
      });
    });

    describe('When one engine read a single page, and another declares neither its model nor its name', () => {
      let lines: ReadingLine[];
      beforeEach(() => {
        lines = readingLines(
          englishT,
          sampleDocumentReadings({
            currentEngine: CURRENT_ENGINE,
            engines: [
              { engine: UNKNOWN_ENGINE, pageCount: 4, isCurrent: false },
              { engine: CURRENT_ENGINE, pageCount: 1, isCurrent: true },
            ],
            stalePageCount: 4,
          }),
        );
      });

      it('should call it an unknown engine, an older one, and count a single page in the singular', () => {
        assert.deepEqual(lines.map(shownLine), [
          '[unknown engine] | older | older engine | 4 pages',
          'PaddleOCR-VL 1.8 | current | current engine | 1 page',
        ]);
      });
    });

    describe('When an engine declares no model and another declares its name as theirs, with the same pipeline version', () => {
      let labels: string[];
      beforeEach(() => {
        labels = readingLines(
          englishT,
          sampleDocumentReadings({
            engines: [
              { engine: ENGINE_WITHOUT_MODEL, pageCount: 4, isCurrent: null },
              { engine: ENGINE_WHOSE_MODEL_IS_ITS_NAME, pageCount: 2, isCurrent: null },
            ],
          }),
        ).map(({ label }) => label);
      });

      it('should show labels that differ, so that a reader tells the two engines apart', () => {
        assert.deepEqual(labels, ['[unknown model] (Foo, 1)', 'Foo (Foo, 1)']);
      });
    });

    describe('When an engine declares no model and another declares the text of a missing model as theirs', () => {
      const engineWithoutModel = sampleEngine({ name: 'Unknown model', model: null, pipelineVersion: '1' });
      const engineWhoseModelReadsMissing = sampleEngine({
        name: 'Unknown model',
        model: 'Unknown model',
        pipelineVersion: '1',
      });
      let labels: string[];
      beforeEach(() => {
        labels = readingLines(
          englishT,
          sampleDocumentReadings({
            engines: [
              { engine: engineWithoutModel, pageCount: 4, isCurrent: null },
              { engine: engineWhoseModelReadsMissing, pageCount: 2, isCurrent: null },
            ],
          }),
        ).map(({ label }) => label);
      });

      it('should show labels that differ, since no declared model reads as a missing one', () => {
        assert.equal(new Set(labels).size, 2);
      });
    });

    describe('When an engine declares neither its model nor its name and another declares the text of a missing engine as its model', () => {
      const engineWhoseModelReadsMissing = sampleEngine({ name: null, model: 'Unknown engine', pipelineVersion: null });
      let labels: string[];
      beforeEach(() => {
        labels = readingLines(
          englishT,
          sampleDocumentReadings({
            engines: [
              { engine: UNKNOWN_ENGINE, pageCount: 4, isCurrent: null },
              { engine: engineWhoseModelReadsMissing, pageCount: 2, isCurrent: null },
            ],
          }),
        ).map(({ label }) => label);
      });

      it('should show labels that differ, since no declared model reads as a missing engine', () => {
        assert.equal(new Set(labels).size, 2);
      });
    });

    describe('When engines declare no name and others declare the text of a missing name as theirs', () => {
      const engines = [null, 'unknown name'].flatMap((name) =>
        ['Foo-1.8', 'Foo_1.8'].map((model) => sampleEngine({ name, model, pipelineVersion: '1' })),
      );
      let labels: string[];
      beforeEach(() => {
        labels = readingLines(
          englishT,
          sampleDocumentReadings({ engines: engines.map((engine) => ({ engine, pageCount: 1, isCurrent: null })) }),
        ).map(({ label }) => label);
      });

      it('should show labels that differ, since no declared name reads as a missing one', () => {
        assert.equal(new Set(labels).size, engines.length);
      });
    });

    describe('When engines declare no pipeline version and others declare the text of a missing one as theirs', () => {
      const engines = [null, 'unknown pipeline version'].flatMap((pipelineVersion) =>
        ['Foo-1.8', 'Foo_1.8'].map((model) => sampleEngine({ name: 'Foo', model, pipelineVersion })),
      );
      let labels: string[];
      beforeEach(() => {
        labels = readingLines(
          englishT,
          sampleDocumentReadings({ engines: engines.map((engine) => ({ engine, pageCount: 1, isCurrent: null })) }),
        ).map(({ label }) => label);
      });

      it('should show labels that differ, since no declared pipeline version reads as a missing one', () => {
        assert.equal(new Set(labels).size, engines.length);
      });
    });
  });

  describe('The engineLabelText() function', () => {
    describe('When the label is an identity as declared, whose model is missing', () => {
      let text: string;
      beforeEach(() => {
        text = engineLabelText(englishT, { declared: { name: 'Foo', model: null, pipelineVersion: '1' } });
      });

      it('should say that the model is unknown, then give the name and the pipeline version', () => {
        assert.equal(text, '[unknown model] (Foo, 1)');
      });
    });

    describe('When the label is an identity as declared, whose name and pipeline version are missing', () => {
      let text: string;
      beforeEach(() => {
        text = engineLabelText(englishT, { declared: { name: null, model: 'Foo', pipelineVersion: null } });
      });

      it('should say which parts are unknown, each in its place', () => {
        assert.equal(text, 'Foo ([unknown name], [unknown pipeline version])');
      });
    });

    describe('When the label holds what tells it apart', () => {
      let text: string;
      beforeEach(() => {
        text = engineLabelText(englishT, { engineName: 'FakeOCR', details: ['fake-ocr', '1'] });
      });

      it('should add it in parentheses', () => {
        assert.equal(text, 'FakeOCR (fake-ocr, 1)');
      });
    });

    describe('When an unknown engine is told apart by its pipeline version', () => {
      let text: string;
      beforeEach(() => {
        text = engineLabelText(englishT, { engineName: null, details: ['1'] });
      });

      it('should add it to the unknown engine', () => {
        assert.equal(text, '[unknown engine] (1)');
      });
    });
  });

  describe('The readingsNotice() function', () => {
    describe('When the current engine is unknown', () => {
      let notice: string | null;
      beforeEach(() => {
        notice = readingsNotice(englishT, readingsWithoutCurrent());
      });

      it('should say that which pages an older engine read is unknown, rather than none', () => {
        assert.equal(
          notice,
          'The OCR engine cannot be reached, so which pages an older engine read is unknown for now.',
        );
      });
    });

    describe('When the current engine is known', () => {
      let notice: string | null;
      beforeEach(() => {
        notice = readingsNotice(englishT, readingsWithCurrent());
      });

      it('should say nothing', () => {
        assert.equal(notice, null);
      });
    });
  });

  describe('The stalePageMarkText() function', () => {
    describe('When the mark shows the version of the older engine', () => {
      let markText: StalePageMarkText;
      beforeEach(() => {
        markText = stalePageMarkText(englishT, {
          version: '1.6',
          label: { engineName: 'PaddleOCR-VL 1.6', details: [] },
        });
      });

      it('should show the version, and name the whole engine in its title', () => {
        assert.deepEqual(markText, { text: '1.6', title: 'Read by PaddleOCR-VL 1.6, an older engine' });
      });
    });

    describe('When the mark shows the whole label of the older engine', () => {
      let markText: StalePageMarkText;
      beforeEach(() => {
        markText = stalePageMarkText(englishT, { version: null, label: { engineName: 'FakeOCR', details: ['0'] } });
      });

      it('should show the label as the card names it', () => {
        assert.deepEqual(markText, { text: 'FakeOCR (0)', title: 'Read by FakeOCR (0), an older engine' });
      });
    });

    describe('When the older engine declared nothing', () => {
      let markText: StalePageMarkText;
      beforeEach(() => {
        markText = stalePageMarkText(englishT, { version: null, label: { engineName: null, details: [] } });
      });

      it('should call it an unknown engine', () => {
        assert.deepEqual(markText, { text: '[unknown engine]', title: 'Read by [unknown engine], an older engine' });
      });
    });
  });

  describe('The pageMarkText() function', () => {
    const olderMark: StalePageMark = { version: '1.6', label: { engineName: 'PaddleOCR-VL 1.6', details: [] } };
    const situations: { situation: string; mark: PageMark; rule: string; expected: PageMarkText }[] = [
      {
        situation: 'When the page is being re-read',
        mark: { kind: 'rereading' },
        rule: 'should say so, as a pending mark',
        expected: { text: 're-reading', title: 'Being re-read', tone: 'pending' },
      },
      {
        situation: 'When the page waits for its re-read, with the text of an older engine',
        mark: { kind: 'waiting', reading: olderMark },
        rule: 'should say that it waits, with the version of the older engine, and name it in full in its title',
        expected: {
          text: 'waiting · 1.6',
          title: 'Waiting for its re-read, with the text of PaddleOCR-VL 1.6 meanwhile',
          tone: 'pending',
        },
      },
      {
        situation: 'When the page waits for its re-read, with the text of the current engine',
        mark: { kind: 'waiting', reading: null },
        rule: 'should say that it waits, without an engine',
        expected: { text: 'waiting', title: 'Waiting for its re-read', tone: 'pending' },
      },
      {
        situation: 'When the re-read of the page failed',
        mark: { kind: 'failed', reading: olderMark },
        rule: 'should say that it failed, with the older engine whose text the page keeps',
        expected: {
          text: 're-read failed · 1.6',
          title: 'Its re-read failed: it keeps the text of PaddleOCR-VL 1.6',
          tone: 'failed',
        },
      },
      {
        situation: 'When the re-read of a page read by the current engine failed',
        mark: { kind: 'failed', reading: null },
        rule: 'should say that it failed, without an engine',
        expected: { text: 're-read failed', title: 'Its re-read failed: it keeps its text', tone: 'failed' },
      },
      {
        situation: 'When the engine of the book’s re-read read the page',
        mark: { kind: 'reread', engineName: '1.8', label: { engineName: 'PaddleOCR-VL 1.8', details: [] } },
        rule: 'should show the engine by its short name, and name it in full in its title',
        expected: { text: '1.8', title: 'Read by PaddleOCR-VL 1.8, which re-reads the book', tone: 'reread' },
      },
      {
        situation: 'When an older engine read the page',
        mark: { kind: 'stale', reading: olderMark },
        rule: 'should show the older engine as a stale mark',
        expected: { text: '1.6', title: 'Read by PaddleOCR-VL 1.6, an older engine', tone: 'stale' },
      },
    ];

    for (const { situation, mark, rule, expected } of situations) {
      describe(situation, () => {
        let markText: PageMarkText;
        beforeEach(() => {
          markText = pageMarkText(englishT, mark);
        });

        it(rule, () => {
          assert.deepEqual(markText, expected);
        });
      });
    }
  });

  describe('The pageFilterButtons() function', () => {
    describe('When the document has stale pages', () => {
      let buttons: PageFilterButton[];
      beforeEach(() => {
        buttons = pageFilterButtons(englishT, readingsWithCurrent(), 0);
      });

      it('should offer all the pages, those an older engine read and those kept, with their counts', () => {
        assert.deepEqual(buttons, [
          { filter: 'all', label: 'All', isAvailable: true },
          { filter: 'stale', label: 'Read by an older engine · 212', isAvailable: true },
          { filter: 'kept', label: 'Kept by you · 0', isAvailable: false },
        ]);
      });
    });

    describe('When the document has kept pages and no stale one', () => {
      let buttons: PageFilterButton[];
      beforeEach(() => {
        buttons = pageFilterButtons(englishT, sampleDocumentReadings({ stalePageCount: 0 }), 1_240);
      });

      it('should offer all the pages and those kept, with their count', () => {
        assert.deepEqual(buttons, [
          { filter: 'all', label: 'All', isAvailable: true },
          { filter: 'kept', label: 'Kept by you · 1,240', isAvailable: true },
        ]);
      });
    });

    describe('When the document has neither stale nor kept pages', () => {
      let buttons: PageFilterButton[];
      beforeEach(() => {
        buttons = pageFilterButtons(englishT, sampleDocumentReadings({ stalePageCount: 0 }), 0);
      });

      it('should offer no filter, rather than one of no page', () => {
        assert.deepEqual(buttons, []);
      });
    });

    describe('When the current engine is unknown and no page is kept', () => {
      let buttons: PageFilterButton[];
      beforeEach(() => {
        buttons = pageFilterButtons(englishT, readingsWithoutCurrent(), 0);
      });

      it('should offer no filter, since which pages are stale is unknown', () => {
        assert.deepEqual(buttons, []);
      });
    });
  });
});
