import type { DocumentDetails, DocumentWithPages, PageSummary } from '../../domain/document-details.ts';
import type { DocumentReadings, EngineIdentity, EngineReadings } from '../../domain/reading-engines.ts';
import { readDocumentSummary } from './document-summary-decoder.ts';
import { type ResponseFields, readResponseFields } from './response-fields.ts';

const readDocumentDetails = (document: ResponseFields): DocumentDetails => {
  return {
    ...readDocumentSummary(document),
    slug: document.string('slug'),
    notes: document.string('notes'),
    unwarp: document.boolean('unwarp'),
    folder: document.string('folder'),
  };
};

const readEngineIdentity = (engine: ResponseFields): EngineIdentity => {
  return {
    name: engine.nullableString('name'),
    model: engine.nullableString('model'),
    pipelineVersion: engine.nullableString('pipeline_version'),
  };
};

const readNullableEngineIdentity = (holder: ResponseFields, name: string): EngineIdentity | null => {
  const engine = holder.nullableObject(name);
  return engine === null ? null : readEngineIdentity(engine);
};

const readEngineReadings = (entry: ResponseFields): EngineReadings => {
  return {
    engine: readEngineIdentity(entry.object('engine')),
    pageCount: entry.number('pages'),
    isCurrent: entry.nullableBoolean('current'),
  };
};

const readDocumentReadings = (readings: ResponseFields): DocumentReadings => {
  return {
    currentEngine: readNullableEngineIdentity(readings, 'current_engine'),
    engines: readings.objectList('engines').map(readEngineReadings),
    stalePageCount: readings.nullableNumber('stale_pages'),
  };
};

const readPageSummary = (page: ResponseFields): PageSummary => {
  return {
    id: page.string('id'),
    key: page.string('key'),
    status: page.string('status'),
    pageLabel: page.nullableString('page_label'),
    numberEnd: page.nullableNumber('number_end'),
    numberSource: page.nullableString('number_source'),
    isExcluded: page.boolean('excluded'),
    duplicateOf: page.nullableString('duplicate_of'),
    isInDocument: page.boolean('in_document'),
    placement: page.nullableString('placement'),
    position: page.nullableNumber('position'),
    rotation: page.number('rotation'),
    thumbnailUrl: page.apiPath('thumb_url'),
    readAt: page.nullableObject('ocr')?.nullableString('at') ?? null,
    readingEngine: readNullableEngineIdentity(page, 'reading_engine'),
  };
};

export const decodeDocumentDetails = (body: unknown): DocumentDetails => {
  return readDocumentDetails(readResponseFields(body));
};

export const decodeDocumentWithPages = (body: unknown): DocumentWithPages => {
  const document = readResponseFields(body);
  return {
    ...readDocumentDetails(document),
    pages: document.objectList('pages').map(readPageSummary),
    readings: readDocumentReadings(document.object('readings')),
  };
};

export const decodeDocumentHtml = (body: unknown): string => {
  return readResponseFields(body).string('html');
};
