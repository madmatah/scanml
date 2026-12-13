import type { TFunction } from 'i18next';

import {
  canLaunchReread,
  type DocumentReread,
  labelRereadEngines,
  type RereadOffer,
  type RereadPreview,
  rereadSourcesOf,
  selectRereadPages,
  shortEngineName,
  shownRereadSources,
} from '../../../domain/document-rereads.ts';
import { type NumberFormatting, roundedDuration } from '../../../domain/formatting.ts';
import type { DocumentReadings } from '../../../domain/reading-engines.ts';
import { formatBytes, quoted } from '../../i18next/formatted-text.ts';
import { engineLabelText } from './readings-text.ts';

export interface RereadButton {
  readonly label: string;
  readonly isAvailable: boolean;
}

export type RereadRowName = 'pages' | 'time' | 'disk-space';

export interface RereadRow {
  readonly name: RereadRowName;
  readonly label: string;
  readonly text: string;
}

export interface RereadDialogText {
  readonly sources: string;
  readonly engine: string;
  readonly rows: readonly RereadRow[];
  readonly keptNotice: string | null;
  readonly keptChoice: string;
  readonly explanation: string;
  readonly launchLabel: string;
}

export interface RereadProgressText {
  readonly heading: string;
  readonly details: string;
  readonly failedNotice: string | null;
  readonly pausedNotice: string | null;
}

const SOURCE_SEPARATOR = ', ';
const DETAIL_SEPARATOR = ' · ';

export const rereadButton = (t: TFunction, offer: RereadOffer): RereadButton | null => {
  switch (offer.kind) {
    case 'none':
      return null;
    case 'unavailable':
      return { label: t('Re-read…'), isAvailable: false };
    case 'uncounted':
      return { label: t('Re-read…'), isAvailable: true };
    case 'counted':
      return {
        label: t('Re-read {{count, number}} page with {{engine}}', {
          count: offer.pageCount,
          engine: offer.engineName ?? t('[unknown engine]'),
          defaultValue_one: 'Re-read {{count, number}} page with {{engine}}',
          defaultValue_other: 'Re-read {{count, number}} pages with {{engine}}',
        }),
        isAvailable: true,
      };
  }
};

export const durationText = (t: TFunction, seconds: number): string => {
  const duration = roundedDuration(seconds);
  switch (duration.unit) {
    case 'under-a-minute':
      return t('under a minute');
    case 'minute':
      return t('about {{count, number}} minute', {
        count: duration.amount,
        defaultValue_one: 'about {{count, number}} minute',
        defaultValue_other: 'about {{count, number}} minutes',
      });
    case 'hour':
      return t('about {{count, number}} hour', {
        count: duration.amount,
        defaultValue_one: 'about {{count, number}} hour',
        defaultValue_other: 'about {{count, number}} hours',
      });
  }
};

export const rereadDialogTitle = (t: TFunction, documentTitle: string): string => {
  return t('Re-read {{title}}?', { title: quoted(t, documentTitle) });
};

export const rereadDialogText = (
  t: TFunction,
  formatting: NumberFormatting,
  preview: RereadPreview,
  includesKept: boolean,
): RereadDialogText => {
  const selection = selectRereadPages(preview, includesKept);
  const labels = labelRereadEngines(preview.engine, shownRereadSources(preview, selection));
  const engine = engineLabelText(t, labels.engine);
  const shortName =
    shortEngineName(
      preview.engine,
      selection.sources.map((source) => source.engine),
    ) ?? engine;
  const pages = labels.sources
    .map(({ pageCount, version, label }) =>
      t('{{count, number}} read by {{engine}}', {
        count: pageCount,
        engine: version ?? engineLabelText(t, label),
        defaultValue_one: '{{count, number}} read by {{engine}}',
        defaultValue_other: '{{count, number}} read by {{engine}}',
      }),
    )
    .join(SOURCE_SEPARATOR);
  const time =
    selection.estimatedSeconds === null || preview.secondsPerPage === null
      ? t('unknown until {{engine}} has read a few pages', { engine })
      : t('{{duration}} ({{seconds}} s a page with {{engine}})', {
          duration: durationText(t, selection.estimatedSeconds),
          seconds: formatting.formatDecimal(preview.secondsPerPage),
          engine: shortName,
        });
  const keptPageCount = preview.keptPages.pageCount;
  const canLaunch = canLaunchReread(selection);
  return {
    sources: labels.sources.map(({ label }) => engineLabelText(t, label)).join(SOURCE_SEPARATOR),
    engine,
    rows: canLaunch
      ? [
          { name: 'pages', label: t('Pages'), text: pages },
          { name: 'time', label: t('Time'), text: time },
          {
            name: 'disk-space',
            label: t('Disk space'),
            text: t('about {{size}} more', { size: formatBytes(t, formatting, selection.addedBytes) }),
          },
        ]
      : [],
    keptNotice:
      keptPageCount === 0
        ? null
        : t('{{count, number}} page kept by you is left out.', {
            count: keptPageCount,
            defaultValue_one: '{{count, number}} page kept by you is left out.',
            defaultValue_other: '{{count, number}} pages kept by you are left out.',
          }),
    keptChoice: t('Re-read it too', {
      count: keptPageCount,
      defaultValue_one: 'Re-read it too',
      defaultValue_other: 'Re-read them too',
    }),
    explanation: t(
      'The book keeps its current text until each page is re-read. Pages you scan meanwhile are read first. A restore point is saved before it starts.',
    ),
    launchLabel: canLaunch
      ? t('Re-read {{count, number}} page', {
          count: selection.pageCount,
          defaultValue_one: 'Re-read {{count, number}} page',
          defaultValue_other: 'Re-read {{count, number}} pages',
        })
      : t('Re-read…'),
  };
};

const failedRereadsNotice = (t: TFunction, failedCount: number, sourceName: string | null): string | null => {
  if (failedCount === 0) return null;
  if (sourceName === null) {
    return t('{{count, number}} re-read failed: that page keeps its text.', {
      count: failedCount,
      defaultValue_one: '{{count, number}} re-read failed: that page keeps its text.',
      defaultValue_other: '{{count, number}} re-reads failed: those pages keep their text.',
    });
  }
  return t('{{count, number}} re-read failed: that page keeps its {{engine}} text.', {
    count: failedCount,
    engine: sourceName,
    defaultValue_one: '{{count, number}} re-read failed: that page keeps its {{engine}} text.',
    defaultValue_other: '{{count, number}} re-reads failed: those pages keep their {{engine}} text.',
  });
};

export const rereadProgressText = (
  t: TFunction,
  reread: DocumentReread,
  readings: DocumentReadings,
): RereadProgressText => {
  const labels = labelRereadEngines(reread.engine, rereadSourcesOf(reread, readings));
  const [onlySource, ...otherSources] = labels.sources;
  const sourceName =
    onlySource === undefined || otherSources.length > 0
      ? null
      : (onlySource.version ?? engineLabelText(t, onlySource.label));
  const isRunning = reread.state === 'running';
  const pages = t('{{done, number}} of {{total, number}}', { done: reread.doneCount, total: reread.pageCount });
  const timeLeft =
    isRunning && reread.secondsLeft !== null
      ? t('{{duration}} left', { duration: durationText(t, reread.secondsLeft) })
      : null;
  return {
    heading: isRunning
      ? t('Re-reading with {{engine}}', { engine: engineLabelText(t, labels.engine) })
      : t('Re-read paused'),
    details: [pages, timeLeft].filter((detail) => detail !== null).join(DETAIL_SEPARATOR),
    failedNotice: failedRereadsNotice(t, reread.failedCount, sourceName),
    pausedNotice: isRunning ? null : t('It stays paused, even after a restart, until you resume it.'),
  };
};
