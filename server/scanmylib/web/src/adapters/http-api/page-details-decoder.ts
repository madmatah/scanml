import { type PageReread, REREAD_STATES } from '../../domain/document-rereads.ts';
import type { PageDetails, PageKept, PageReading } from '../../domain/page-details.ts';
import { readEngineIdentity, readNullableEngineIdentity } from './engine-identity-decoder.ts';
import { type ResponseFields, readResponseFields } from './response-fields.ts';

const readPageReading = (reading: ResponseFields): PageReading => {
  return {
    engine: reading.nullableString('engine'),
    durationSeconds: reading.nullableNumber('duration_s'),
    readAt: reading.nullableString('at'),
    illustrationCount: reading.nullableNumber('images'),
    characterCount: reading.nullableNumber('chars'),
  };
};

export const readPageReread = (reread: ResponseFields): PageReread => {
  return {
    state: reread.oneOf('state', REREAD_STATES),
    error: reread.nullableString('error'),
    documentRereadId: reread.nullableNumber('document_reread_id'),
  };
};

const readPageKept = (kept: ResponseFields): PageKept => {
  return {
    at: kept.string('at'),
    readingId: kept.string('reading_id'),
    engine: readEngineIdentity(kept.object('engine')),
  };
};

export const decodePageDetails = (body: unknown): PageDetails => {
  const page = readResponseFields(body);
  const reading = page.nullableObject('ocr');
  const reread = page.nullableObject('reread');
  const kept = page.nullableObject('kept');
  return {
    id: page.string('id'),
    documentId: page.string('document_id'),
    key: page.string('key'),
    sessionId: page.nullableString('session_id'),
    sequence: page.nullableNumber('seq'),
    capturedAt: page.string('captured_at'),
    uploadedAt: page.string('uploaded_at'),
    status: page.string('status'),
    error: page.nullableString('error'),
    number: page.nullableNumber('number'),
    numberEnd: page.nullableNumber('number_end'),
    pageLabel: page.nullableString('page_label'),
    numberSource: page.nullableString('number_source'),
    detectedNumbers: page.stringList('detected_numbers'),
    hintNumber: page.nullableNumber('hint_number'),
    manualNumber: page.nullableNumber('manual_number'),
    isExcluded: page.boolean('excluded'),
    duplicateOf: page.nullableString('duplicate_of'),
    placement: page.nullableString('placement'),
    rotation: page.number('rotation'),
    width: page.number('width'),
    height: page.number('height'),
    reading: reading === null ? null : readPageReading(reading),
    readingEngine: readNullableEngineIdentity(page, 'reading_engine'),
    reread: reread === null ? null : readPageReread(reread),
    kept: kept === null ? null : readPageKept(kept),
    imageUrl: page.apiPath('image_url'),
    markdown: page.string('markdown'),
  };
};

export const decodePageHtml = (body: unknown): string => {
  return readResponseFields(body).string('html');
};
