import type { EngineIdentity } from '../../domain/reading-engines.ts';
import type { ResponseFields } from './response-fields.ts';

export const readEngineIdentity = (engine: ResponseFields): EngineIdentity => {
  return {
    name: engine.nullableString('name'),
    model: engine.nullableString('model'),
    pipelineVersion: engine.nullableString('pipeline_version'),
  };
};

export const readNullableEngineIdentity = (holder: ResponseFields, name: string): EngineIdentity | null => {
  const engine = holder.nullableObject(name);
  return engine === null ? null : readEngineIdentity(engine);
};
