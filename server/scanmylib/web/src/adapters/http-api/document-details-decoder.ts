import type { DocumentDetails, DocumentWithPages, PageSummary } from '../../domain/document-details.ts';
import { DOCUMENT_REREAD_STATES, type DocumentReread, type PageReread } from '../../domain/document-rereads.ts';
import type { DocumentReadings, EngineReadings } from '../../domain/reading-engines.ts';
import { readDocumentSummary } from './document-summary-decoder.ts';
import { readEngineIdentity, readNullableEngineIdentity } from './engine-identity-decoder.ts';
import { readPageReread } from './page-details-decoder.ts';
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
    rereadablePageCount: readings.nullableNumber('rereadable_pages'),
  };
};

const readDocumentReread = (reread: ResponseFields): DocumentReread => {
  return {
    id: reread.number('id'),
    state: reread.oneOf('state', DOCUMENT_REREAD_STATES),
    engine: readEngineIdentity(reread.object('engine')),
    pageCount: reread.number('page_count'),
    doneCount: reread.number('done_count'),
    failedCount: reread.number('failed_count'),
    secondsLeft: reread.nullableNumber('seconds_left'),
    startedAt: reread.string('started_at'),
  };
};

const readNullableDocumentReread = (document: ResponseFields): DocumentReread | null => {
  const reread = document.nullableObject('reread');
  return reread === null ? null : readDocumentReread(reread);
};

const readNullablePageReread = (page: ResponseFields): PageReread | null => {
  const reread = page.nullableObject('reread');
  return reread === null ? null : readPageReread(reread);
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
    isKept: page.nullableObject('kept') !== null,
    reread: readNullablePageReread(page),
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
    reread: readNullableDocumentReread(document),
  };
};

export const decodeDocumentHtml = (body: unknown): string => {
  return readResponseFields(body).string('html');
};
