import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import type { DocumentDetails, DocumentWithPages, PageSummary } from '../../domain/document-details.ts';
import type { DocumentReread } from '../../domain/document-rereads.ts';
import type { DocumentReadings, EngineIdentity } from '../../domain/reading-engines.ts';
import { decodeDocumentDetails, decodeDocumentHtml, decodeDocumentWithPages } from './document-details-decoder.ts';

const PAGE_ID = 'de215798-031a-4b20-a867-49c12e3baabe';

// A document of PATCH /api/documents/{id}, as docs/API.md gives it.
const documentBody = (): Record<string, unknown> => {
  return {
    id: '95bbeb79-4351-432f-a53c-d3658892ff50',
    slug: 'example-book',
    title: 'Example Book',
    author: 'Jane Doe',
    kind: 'book',
    notes: 'Second edition',
    unwarp: true,
    created_at: '2026-11-14T15:30:00+00:00',
    updated_at: '2026-11-14T15:41:03+00:00',
    stats: { pages: 1, done: 1, queued: 0, processing: 0, error: 0, excluded: 0, duplicates: 0 },
    coverage: { ranges: [[11, 11]], label: '11', gaps: [], min: 11, max: 11, unnumbered: 0 },
    cover_thumb_url: `/api/pages/${PAGE_ID}/thumb`,
    folder: '/data/USER/scanmylib/library/example-book',
  };
};

const OLDER_ENGINE_BODY = { name: 'example-engine', model: 'ExampleOCR-1.6', pipeline_version: 'v1.6' };
const CURRENT_ENGINE_BODY = { name: 'example-engine', model: 'ExampleOCR-1.8', pipeline_version: 'v1.8' };
const OLDER_ENGINE: EngineIdentity = { name: 'example-engine', model: 'ExampleOCR-1.6', pipelineVersion: 'v1.6' };
const CURRENT_ENGINE: EngineIdentity = { name: 'example-engine', model: 'ExampleOCR-1.8', pipelineVersion: 'v1.8' };

// The readings of GET /api/documents/{id}, as docs/API.md gives them.
const readingsBody = (): Record<string, unknown> => {
  return {
    current_engine: CURRENT_ENGINE_BODY,
    engines: [
      { engine: OLDER_ENGINE_BODY, pages: 212, current: false },
      { engine: CURRENT_ENGINE_BODY, pages: 30, current: true },
    ],
    stale_pages: 212,
    rereadable_pages: 209,
  };
};

// A page of GET /api/documents/{id}, as docs/API.md gives it.
const pageBody = (): Record<string, unknown> => {
  return {
    id: PAGE_ID,
    document_id: '95bbeb79-4351-432f-a53c-d3658892ff50',
    key: 'p0011',
    session_id: '6b1f0c3e-63c1-4a3f-9d43-0f1b0c9a1b2c',
    seq: 1,
    captured_at: '2026-11-14T15:31:00+00:00',
    uploaded_at: '2026-11-14T15:31:05+00:00',
    status: 'done',
    error: null,
    number: 11,
    number_end: null,
    page_label: '11',
    number_source: 'detected',
    detected_numbers: [11],
    hint_number: null,
    manual_number: null,
    excluded: false,
    duplicate_of: null,
    in_document: true,
    position: 0,
    placement: 'number',
    rotation: 90,
    width: 800,
    height: 1011,
    ocr: null,
    reading_engine: OLDER_ENGINE_BODY,
    reread: null,
    kept: null,
    thumb_url: `/api/pages/${PAGE_ID}/thumb`,
    image_url: `/api/pages/${PAGE_ID}/image`,
  };
};

const documentWithPagesBody = (pages: unknown): Record<string, unknown> => {
  return { ...documentBody(), pages, readings: readingsBody(), reread: null };
};

// The re-read of GET /api/documents/{id}, as docs/API.md gives it.
const rereadBody = (): Record<string, unknown> => {
  return {
    id: 7,
    state: 'running',
    engine: CURRENT_ENGINE_BODY,
    page_count: 212,
    done_count: 87,
    failed_count: 2,
    seconds_left: 300.0,
    started_at: '2026-12-06T14:02:00+00:00',
  };
};

const DECODED_PAGE: PageSummary = {
  id: PAGE_ID,
  key: 'p0011',
  status: 'done',
  pageLabel: '11',
  numberEnd: null,
  numberSource: 'detected',
  isExcluded: false,
  duplicateOf: null,
  isInDocument: true,
  placement: 'number',
  position: 0,
  rotation: 90,
  thumbnailUrl: `/api/pages/${PAGE_ID}/thumb`,
  readAt: null,
  readingEngine: OLDER_ENGINE,
  isKept: false,
  reread: null,
};

describe('The document details decoder', () => {
  describe('The decodeDocumentDetails() function', () => {
    describe('When the answer has the documented shape', () => {
      let document: DocumentDetails;
      beforeEach(() => {
        document = decodeDocumentDetails(documentBody());
      });

      it('should add what the document screen shows to the summary', () => {
        assert.deepEqual(
          { slug: document.slug, notes: document.notes, unwarp: document.unwarp, folder: document.folder },
          {
            slug: 'example-book',
            notes: 'Second edition',
            unwarp: true,
            folder: '/data/USER/scanmylib/library/example-book',
          },
        );
      });

      it('should keep the summary of the document', () => {
        assert.deepEqual(
          { title: document.title, highestNumber: document.coverage.highestNumber },
          { title: 'Example Book', highestNumber: 11 },
        );
      });
    });

    describe('When the answer lacks a field', () => {
      let act: () => DocumentDetails;
      beforeEach(() => {
        const { folder: _folder, ...body } = documentBody();
        act = () => decodeDocumentDetails(body);
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid folder" });
      });
    });

    describe('When the choice to flatten the pages has the wrong type', () => {
      let act: () => DocumentDetails;
      beforeEach(() => {
        act = () => decodeDocumentDetails({ ...documentBody(), unwarp: 'yes' });
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid unwarp" });
      });
    });
  });

  describe('The decodeDocumentWithPages() function', () => {
    describe('When the answer has the documented shape', () => {
      let document: DocumentWithPages;
      beforeEach(() => {
        document = decodeDocumentWithPages(documentWithPagesBody([pageBody()]));
      });

      it('should give each field of a page that the document screen shows its value, and leave out the others', () => {
        assert.deepEqual(document.pages, [DECODED_PAGE]);
      });

      it('should count the pages of each engine, say which one is the current engine, and count what a re-read takes', () => {
        assert.deepEqual(document.readings, {
          currentEngine: CURRENT_ENGINE,
          engines: [
            { engine: OLDER_ENGINE, pageCount: 212, isCurrent: false },
            { engine: CURRENT_ENGINE, pageCount: 30, isCurrent: true },
          ],
          stalePageCount: 212,
          rereadablePageCount: 209,
        });
      });
    });

    describe('When the book is being re-read', () => {
      let reread: DocumentReread | null;
      beforeEach(() => {
        reread = decodeDocumentWithPages({ ...documentWithPagesBody([]), reread: rereadBody() }).reread;
      });

      it('should give its id, its state, its engine and its progress', () => {
        assert.deepEqual(reread, {
          id: 7,
          state: 'running',
          engine: CURRENT_ENGINE,
          pageCount: 212,
          doneCount: 87,
          failedCount: 2,
          secondsLeft: 300,
          startedAt: '2026-12-06T14:02:00+00:00',
        });
      });
    });

    describe('When the book is not being re-read', () => {
      let reread: DocumentReread | null;
      beforeEach(() => {
        reread = decodeDocumentWithPages(documentWithPagesBody([])).reread;
      });

      it('should give no re-read', () => {
        assert.equal(reread, null);
      });
    });

    describe('When the re-read of the book is in a state the screen does not know', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () =>
          decodeDocumentWithPages({ ...documentWithPagesBody([]), reread: { ...rereadBody(), state: 'over' } });
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid reread.state" });
      });
    });

    describe('When the re-read of the book has no id, which its changes name', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () => decodeDocumentWithPages({ ...documentWithPagesBody([]), reread: { ...rereadBody(), id: null } });
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid reread.id" });
      });
    });

    describe('When the current engine is unknown', () => {
      let readings: DocumentReadings;
      beforeEach(() => {
        const unknown = {
          current_engine: null,
          engines: [{ engine: OLDER_ENGINE_BODY, pages: 212, current: null }],
          stale_pages: null,
          rereadable_pages: null,
        };
        readings = decodeDocumentWithPages({ ...documentWithPagesBody([]), readings: unknown }).readings;
      });

      it('should keep the counts, and leave the stale pages and those a re-read takes unknown rather than none', () => {
        assert.deepEqual(readings, {
          currentEngine: null,
          engines: [{ engine: OLDER_ENGINE, pageCount: 212, isCurrent: null }],
          stalePageCount: null,
          rereadablePageCount: null,
        });
      });
    });

    describe('When a page has no reading yet', () => {
      let page: PageSummary | undefined;
      beforeEach(() => {
        page = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), reading_engine: null }])).pages[0];
      });

      it('should give it no engine', () => {
        assert.equal(page?.readingEngine, null);
      });
    });

    describe('When a page waits for its re-read', () => {
      let page: PageSummary | undefined;
      beforeEach(() => {
        const reread = { state: 'waiting', error: null, document_reread_id: 7 };
        page = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), reread }])).pages[0];
      });

      it('should give its request and the book re-read it is one page of, so that the grid can mark it', () => {
        assert.deepEqual(page?.reread, { state: 'waiting', error: null, documentRereadId: 7 });
      });
    });

    describe('When a page is kept by its owner', () => {
      const kept = {
        at: '2026-12-06T10:00:00+00:00',
        reading_id: '8b2c4d6e-1f3a-4c5b-8d7e-9f0a1b2c3d4e',
        engine: OLDER_ENGINE_BODY,
      };
      let page: PageSummary | undefined;
      beforeEach(() => {
        page = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), kept }])).pages[0];
      });

      it('should give it as kept, so that the grid can show the kept pages alone', () => {
        assert.equal(page?.isKept, true);
      });
    });

    describe('When the engine of a page names none of its parts', () => {
      const unknownEngine = { name: null, model: null, pipeline_version: null };
      let page: PageSummary | undefined;
      beforeEach(() => {
        page = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), reading_engine: unknownEngine }]))
          .pages[0];
      });

      it('should keep an engine whose parts are all missing, apart from a page that has no reading', () => {
        assert.deepEqual(page?.readingEngine, { name: null, model: null, pipelineVersion: null });
      });
    });

    describe('When the answer lacks the readings', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        const { readings: _readings, ...body } = documentWithPagesBody([pageBody()]);
        act = () => decodeDocumentWithPages(body);
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid readings" });
      });
    });

    describe('When whether an engine is the current one has the wrong type', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        const readings = { ...readingsBody(), engines: [{ engine: OLDER_ENGINE_BODY, pages: 212, current: 'no' }] };
        act = () => decodeDocumentWithPages({ ...documentWithPagesBody([]), readings });
      });

      it('should refuse it, naming the field with its path', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid readings.engines[0].current",
        });
      });
    });

    describe('When the engine of a page is not an object', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () => decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), reading_engine: 'ExampleOCR' }]));
      });

      it('should refuse it, naming the field with its path', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid pages[0].reading_engine",
        });
      });
    });

    describe('When a page has no number', () => {
      let page: PageSummary | undefined;
      beforeEach(() => {
        const body = { ...pageBody(), page_label: null, number_source: null, placement: null, in_document: false };
        page = decodeDocumentWithPages(documentWithPagesBody([body])).pages[0];
      });

      it('should keep the absence of its label, of its source and of its place', () => {
        assert.deepEqual(
          { pageLabel: page?.pageLabel, numberSource: page?.numberSource, placement: page?.placement },
          { pageLabel: null, numberSource: null, placement: null },
        );
      });
    });

    describe('When a page keeps its automatic place and holds two numbers', () => {
      let page: PageSummary | undefined;
      beforeEach(() => {
        const body = { ...pageBody(), number: 11, number_end: 12, page_label: '11-12', position: null };
        page = decodeDocumentWithPages(documentWithPagesBody([body])).pages[0];
      });

      it('should keep its last number and the absence of a place chosen by hand', () => {
        assert.deepEqual({ numberEnd: page?.numberEnd, position: page?.position }, { numberEnd: 12, position: null });
      });
    });

    describe('When the text of a page is read', () => {
      const readAt = '2026-11-14T15:32:00+00:00';
      let page: PageSummary | undefined;
      beforeEach(() => {
        const reading = { engine: 'example-engine', duration_s: 2.3, at: readAt, images: 1, chars: 1234 };
        page = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), ocr: reading }])).pages[0];
      });

      it('should keep when it was read, which versions its illustrations', () => {
        assert.equal(page?.readAt, readAt);
      });
    });

    describe('When a page lacks its reading', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        const { ocr: _ocr, ...body } = pageBody();
        act = () => decodeDocumentWithPages(documentWithPagesBody([body]));
      });

      it('should refuse it, naming the field with its path', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid pages[0].ocr" });
      });
    });

    describe('When the place of a page has the wrong type', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () => decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), position: '0' }]));
      });

      it('should refuse it, naming the field with its path', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid pages[0].position",
        });
      });
    });

    describe('When a page holds a field the client does not know', () => {
      let document: DocumentWithPages;
      beforeEach(() => {
        document = decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), language: 'en' }]));
      });

      it('should ignore it, so that the api can grow without breaking the UI', () => {
        assert.deepEqual(document.pages, [DECODED_PAGE]);
      });
    });

    describe('When a page lacks a field', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        const { in_document: _inDocument, ...page } = pageBody();
        act = () => decodeDocumentWithPages(documentWithPagesBody([pageBody(), page]));
      });

      it('should refuse the document, naming the page by its place', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid pages[1].in_document",
        });
      });
    });

    describe('When the rotation of a page has the wrong type', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () => decodeDocumentWithPages(documentWithPagesBody([{ ...pageBody(), rotation: '90' }]));
      });

      it('should refuse it, naming the field with its path', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid pages[0].rotation",
        });
      });
    });

    describe('When the thumbnail of a page is an address outside the api', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        const page = { ...pageBody(), thumb_url: 'https://example.invalid/thumb.png' };
        act = () => decodeDocumentWithPages(documentWithPagesBody([page]));
      });

      it('should refuse it, so that no image of the document loads from elsewhere', () => {
        assert.throws(act, {
          name: 'ResponseShapeError',
          message: "The api's answer holds no valid pages[0].thumb_url",
        });
      });
    });

    describe('When the pages are not a list', () => {
      let act: () => DocumentWithPages;
      beforeEach(() => {
        act = () => decodeDocumentWithPages(documentWithPagesBody(pageBody()));
      });

      it('should refuse it', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid pages" });
      });
    });
  });

  describe('The decodeDocumentHtml() function', () => {
    describe('When the answer holds the HTML', () => {
      let sanitizedHtml: string;
      beforeEach(() => {
        sanitizedHtml = decodeDocumentHtml({ html: '<h1>Example Book</h1>' });
      });

      it('should give it as it is', () => {
        assert.equal(sanitizedHtml, '<h1>Example Book</h1>');
      });
    });

    describe('When the answer holds no HTML', () => {
      let act: () => string;
      beforeEach(() => {
        act = () => decodeDocumentHtml({ markdown: '# Example Book' });
      });

      it('should refuse it, naming the field', () => {
        assert.throws(act, { name: 'ResponseShapeError', message: "The api's answer holds no valid html" });
      });
    });
  });
});
