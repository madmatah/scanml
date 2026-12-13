import type { RereadGroup, RereadPreview, RereadSource } from '../../domain/document-rereads.ts';
import { readEngineIdentity } from './engine-identity-decoder.ts';
import { type ResponseFields, readResponseFields } from './response-fields.ts';

const readRereadSource = (source: ResponseFields): RereadSource => {
  return { engine: readEngineIdentity(source.object('engine')), pageCount: source.number('pages') };
};

const readRereadGroup = (group: ResponseFields): RereadGroup => {
  return {
    sources: group.objectList('engines').map(readRereadSource),
    pageCount: group.number('page_count'),
    addedBytes: group.number('added_bytes'),
    estimatedSeconds: group.nullableNumber('estimated_seconds'),
  };
};

export const decodeRereadPreview = (body: unknown): RereadPreview => {
  const preview = readResponseFields(body);
  return {
    engine: readEngineIdentity(preview.object('engine')),
    secondsPerPage: preview.nullableNumber('seconds_per_page'),
    pages: readRereadGroup(preview.object('pages')),
    keptPages: readRereadGroup(preview.object('kept_pages')),
  };
};
