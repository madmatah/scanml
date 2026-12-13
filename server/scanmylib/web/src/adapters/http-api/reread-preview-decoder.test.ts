import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import type { RereadPreview } from '../../domain/document-rereads.ts';
import type { EngineIdentity } from '../../domain/reading-engines.ts';
import { decodeRereadPreview } from './reread-preview-decoder.ts';

const OLDER_ENGINE_BODY = { name: 'example-engine', model: 'ExampleOCR-1.6', pipeline_version: 'v1.6' };
const CURRENT_ENGINE_BODY = { name: 'example-engine', model: 'ExampleOCR-1.8', pipeline_version: 'v1.8' };
const OLDER_ENGINE: EngineIdentity = { name: 'example-engine', model: 'ExampleOCR-1.6', pipelineVersion: 'v1.6' };
const CURRENT_ENGINE: EngineIdentity = { name: 'example-engine', model: 'ExampleOCR-1.8', pipelineVersion: 'v1.8' };

const pagesBody = (): Record<string, unknown> => {
  return {
    engines: [{ engine: OLDER_ENGINE_BODY, pages: 212 }],
    page_count: 212,
    added_bytes: 31000000,
    estimated_seconds: 508.8,
  };
};

const keptPagesBody = (): Record<string, unknown> => {
  return {
    engines: [{ engine: OLDER_ENGINE_BODY, pages: 3 }],
    page_count: 3,
    added_bytes: 438679,
    estimated_seconds: 7.2,
  };
};

// GET /api/documents/{id}/reread-preview, as docs/API.md gives it.
const previewBody = (): Record<string, unknown> => {
  return { engine: CURRENT_ENGINE_BODY, seconds_per_page: 2.4, pages: pagesBody(), kept_pages: keptPagesBody() };
};

describe('The re-read preview decoder', () => {
  describe('When the answer has the documented shape', () => {
    let preview: RereadPreview;
    beforeEach(() => {
      preview = decodeRereadPreview(previewBody());
    });

    it('should give the engine that re-reads, its time a page, and each group with its identities and costs', () => {
      assert.deepEqual(preview, {
        engine: CURRENT_ENGINE,
        secondsPerPage: 2.4,
        pages: {
          sources: [{ engine: OLDER_ENGINE, pageCount: 212 }],
          pageCount: 212,
          addedBytes: 31000000,
          estimatedSeconds: 508.8,
        },
        keptPages: {
          sources: [{ engine: OLDER_ENGINE, pageCount: 3 }],
          pageCount: 3,
          addedBytes: 438679,
          estimatedSeconds: 7.2,
        },
      });
    });
  });

  describe('When the current engine has read too few pages to tell its time', () => {
    let preview: RereadPreview;
    beforeEach(() => {
      preview = decodeRereadPreview({
        ...previewBody(),
        seconds_per_page: null,
        pages: { ...pagesBody(), estimated_seconds: null },
      });
    });

    it('should leave the time unknown rather than none', () => {
      assert.deepEqual(
        { secondsPerPage: preview.secondsPerPage, estimatedSeconds: preview.pages.estimatedSeconds },
        { secondsPerPage: null, estimatedSeconds: null },
      );
    });
  });

  describe('When a group lacks the disk space it adds', () => {
    let act: () => RereadPreview;
    beforeEach(() => {
      const { added_bytes: _addedBytes, ...keptPages } = keptPagesBody();
      act = () => decodeRereadPreview({ ...previewBody(), kept_pages: keptPages });
    });

    it('should refuse it, naming the field', () => {
      assert.throws(act, {
        name: 'ResponseShapeError',
        message: "The api's answer holds no valid kept_pages.added_bytes",
      });
    });
  });
});
