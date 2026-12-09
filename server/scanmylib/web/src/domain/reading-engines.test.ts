import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { sampleDocumentReadings, sampleEngine } from './reading-engines.test-support.ts';
import {
  type EngineIdentity,
  type EngineLabel,
  type EngineName,
  engineIdentityKey,
  engineNameOf,
  hasReadings,
  labelEngineReadings,
} from './reading-engines.ts';

const ENGINE_NAME = 'example-engine';
const PIPELINE_VERSION = '1';
const PAGE_COUNT = 3;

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
});
