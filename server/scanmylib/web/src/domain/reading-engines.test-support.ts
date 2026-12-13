import type { DocumentReadings, EngineIdentity } from './reading-engines.ts';

export const sampleEngine = (changes: Partial<EngineIdentity> = {}): EngineIdentity => {
  return { name: 'example-engine', model: 'ExampleOCR-1.8', pipelineVersion: 'v1.8', ...changes };
};

export const sampleDocumentReadings = (changes: Partial<DocumentReadings> = {}): DocumentReadings => {
  return { currentEngine: sampleEngine(), engines: [], stalePageCount: 0, rereadablePageCount: 0, ...changes };
};
