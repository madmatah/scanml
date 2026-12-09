export interface EngineIdentity {
  readonly name: string | null;
  readonly model: string | null;
  readonly pipelineVersion: string | null;
}

export interface EngineReadings {
  readonly engine: EngineIdentity;
  readonly pageCount: number;
  readonly isCurrent: boolean | null;
}

// The api gives the current engine, whether each identity is it, and the stale pages as null while the current engine
// is unknown, rather than as no page: the sandbox does not answer, or names no engine.
export interface DocumentReadings {
  readonly currentEngine: EngineIdentity | null;
  readonly engines: readonly EngineReadings[];
  readonly stalePageCount: number | null;
}

export interface EngineName {
  readonly family: string;
  readonly version: string | null;
}

export interface ShownEngineLabel {
  readonly engineName: string | null;
  readonly details: readonly string[];
}

export interface DeclaredEngineLabel {
  readonly declared: EngineIdentity;
}

export type EngineLabel = ShownEngineLabel | DeclaredEngineLabel;

export interface LabeledEngineReadings extends EngineReadings {
  readonly label: EngineLabel;
}

type LabelStep = (engine: EngineIdentity) => EngineLabel;

const NAME_WITH_VERSION = /^(?<family>.+)[-_ ](?<version>[vV]?\d+(?:\.\d+)*)$/;

const declaredNameOf = (engine: EngineIdentity): string | null => {
  return engine.model ?? engine.name;
};

export const engineNameOf = (engine: EngineIdentity): EngineName | null => {
  const declared = declaredNameOf(engine);
  if (declared === null) return null;
  const parts = NAME_WITH_VERSION.exec(declared)?.groups;
  const family = parts?.family;
  const version = parts?.version;
  if (family === undefined || version === undefined) return { family: declared, version: null };
  return { family, version };
};

const shownNameOf = (engine: EngineIdentity): string | null => {
  const name = engineNameOf(engine);
  if (name === null) return null;
  return name.version === null ? name.family : `${name.family} ${name.version}`;
};

const declaredParts = (parts: readonly (string | null)[]): string[] => {
  return parts.filter((part) => part !== null);
};

const labelByShownName: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: [] };
};

const labelWithPipelineVersion: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: declaredParts([engine.pipelineVersion]) };
};

const labelWithNameAndPipelineVersion: LabelStep = (engine) => {
  return { engineName: shownNameOf(engine), details: declaredParts([engine.name, engine.pipelineVersion]) };
};

// Models that differ only in their separator, such as "Foo-1.8" and "Foo_1.8", show the same name once split, and a
// model left out shows the name in its place: only every part in its own place, a missing one included, tells them all
// apart.
const labelAsDeclared: LabelStep = (engine) => {
  return { declared: engine };
};

const STEPS_APART = [labelWithPipelineVersion, labelWithNameAndPipelineVersion, labelAsDeclared];

const labelKeyOf = (label: EngineLabel): string => {
  if ('declared' in label) {
    const { name, model, pipelineVersion } = label.declared;
    return JSON.stringify({ declared: [name, model, pipelineVersion] });
  }
  return JSON.stringify([label.engineName, label.details]);
};

const setApartSharedLabels = (labeled: readonly LabeledEngineReadings[], step: LabelStep): LabeledEngineReadings[] => {
  const labelCounts = new Map<string, number>();
  for (const { label } of labeled) {
    const key = labelKeyOf(label);
    labelCounts.set(key, (labelCounts.get(key) ?? 0) + 1);
  }
  return labeled.map((entry) => {
    const isShared = (labelCounts.get(labelKeyOf(entry.label)) ?? 0) > 1;
    return isShared ? { ...entry, label: step(entry.engine) } : entry;
  });
};

export const labelEngineReadings = (engines: readonly EngineReadings[]): LabeledEngineReadings[] => {
  let labeled = engines.map((entry) => ({ ...entry, label: labelByShownName(entry.engine) }));
  for (const step of STEPS_APART) labeled = setApartSharedLabels(labeled, step);
  return labeled;
};

export const engineIdentityKey = (engine: EngineIdentity): string => {
  return JSON.stringify([engine.name, engine.model, engine.pipelineVersion]);
};

export const hasReadings = (readings: DocumentReadings): boolean => {
  return readings.engines.length > 0;
};
