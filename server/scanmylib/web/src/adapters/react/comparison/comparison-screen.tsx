import { type FC, type ReactNode, useId } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import type { LoadedComparison } from '../../../application/comparison-loader.ts';
import { isNotFound } from '../../../application/document-loader.ts';
import type { DocumentStore } from '../../../application/document-store.ts';
import type { PageReadingsStore } from '../../../application/page-readings-store.ts';
import type { PageStore } from '../../../application/page-store.ts';
import type { DateFormatting, NumberFormatting } from '../../../domain/formatting.ts';
import type { PageDetails } from '../../../domain/page-details.ts';
import { type ComparedSide, findReading, type RecordedReading } from '../../../domain/page-readings.ts';
import { pageTitle } from '../../i18next/page-labels.ts';
import { scanDescription } from '../page/page-text.ts';
import { useScanLayout } from '../page/use-scan-layout.ts';
import type { FormulaTypesetter } from '../sanitized-html/use-sanitized-html.ts';
import { errorMessage } from '../shell/error-message.ts';
import { ErrorState } from '../shell/error-state.tsx';
import { LoadingState } from '../shell/loading-state.tsx';
import { documentPath, PATHS, pagePath } from '../shell/navigation.ts';
import type { Toasts } from '../shell/toasts.ts';
import { useRouteId } from '../shell/use-route-id.ts';
import {
  type ComparisonFormatting,
  choiceRefusalText,
  lengthLine,
  readingNoteText,
  readingTitle,
  settingsText,
} from './comparison-text.ts';
import { useComparedText } from './use-compared-text.ts';
import { useComparisonScreen } from './use-comparison-screen.ts';

export interface ComparisonScreenProps {
  readonly pages: Pick<PageStore, 'readPage'>;
  readonly documents: Pick<DocumentStore, 'readDocument'>;
  readonly readings: PageReadingsStore;
  readonly toasts: Toasts;
  readonly formatting: NumberFormatting;
  readonly dates: DateFormatting;
  readonly typesetFormulas: FormulaTypesetter;
}

export const ComparisonScreen: FC<ComparisonScreenProps> = (props) => {
  const pageId = useRouteId('pageId');
  if (pageId === null) return null;
  return <ComparisonView key={pageId} pageId={pageId} {...props} />;
};

interface ComparisonViewProps extends ComparisonScreenProps {
  readonly pageId: string;
}

const ComparisonView: FC<ComparisonViewProps> = ({
  pageId,
  pages,
  documents,
  readings,
  toasts,
  formatting,
  dates,
  typesetFormulas,
}) => {
  const { t } = useTranslation();
  const { load, now, isBusy, onRetry, onPick, onMakeCurrent } = useComparisonScreen(pageId, {
    pages,
    documents,
    readings,
    toasts,
  });

  if (load.phase === 'loading') {
    return (
      <section className="view comparison-view">
        <LoadingState />
      </section>
    );
  }
  if (load.phase === 'failed') {
    const isMissing = isNotFound(load.failure);
    return (
      <section className="view comparison-view">
        <ErrorState
          title={isMissing ? t('Page not found') : t('Could not load')}
          message={isMissing ? t('This page does not exist or has been deleted.') : errorMessage(t, load.failure)}
          {...(isMissing ? {} : { onRetry })}
          actions={
            <Link className="btn" to={PATHS.home}>
              {t('Back to the library')}
            </Link>
          }
        />
      </section>
    );
  }

  const { page, document: shownDocument } = load;
  return (
    <section className="view comparison-view">
      <nav className="breadcrumb" aria-label={t('Breadcrumb')}>
        <Link to={PATHS.home}>{t('Library')}</Link>
        <span className="breadcrumb-separator" aria-hidden="true">
          ›
        </span>
        <Link to={documentPath(shownDocument.id)}>{shownDocument.title}</Link>
        <span className="breadcrumb-separator" aria-hidden="true">
          ›
        </span>
        <Link to={pagePath(page.id)}>{pageTitle(t, page)}</Link>
      </nav>
      <header className="page-header">
        <div className="page-heading">
          <h1 tabIndex={-1}>{pageTitle(t, page)}</h1>
          {/* biome-ignore lint/a11y/noRedundantRoles: Safari drops the role of a list drawn without its markers. */}
          <ul className="chips" role="list">
            <li className="chip">{t('Compare readings')}</li>
          </ul>
        </div>
      </header>
      <ComparedReadings
        load={load}
        now={now}
        formatting={{ numbers: formatting, dates }}
        typesetFormulas={typesetFormulas}
        isBusy={isBusy}
        onPick={onPick}
        onMakeCurrent={onMakeCurrent}
      />
    </section>
  );
};

interface ComparedReadingsProps {
  readonly load: LoadedComparison;
  readonly now: Date;
  readonly formatting: ComparisonFormatting;
  readonly typesetFormulas: FormulaTypesetter;
  readonly isBusy: boolean;
  readonly onPick: (readingId: string) => void;
  readonly onMakeCurrent: (readingId: string) => void;
}

const ComparedReadings: FC<ComparedReadingsProps> = ({
  load,
  now,
  formatting,
  typesetFormulas,
  isBusy,
  onPick,
  onMakeCurrent,
}) => {
  const { t } = useTranslation();
  const { page, document: shownDocument, readings, pickedId, comparison, isComparing } = load;
  if (comparison === null) {
    return (
      <div className="compare">
        <ComparedScan page={page} />
        <div className="pane compare-pane">
          <p className="state">{t('No reading of this page is recorded yet.')}</p>
        </div>
      </div>
    );
  }
  const current = findReading(readings, comparison.current.readingId);
  const picked = comparison.picked.readingId === comparison.current.readingId ? null : comparison.picked;
  const pickedReading = picked === null ? null : findReading(readings, picked.readingId);
  const length = lengthLine(t, formatting, readings, comparison, shownDocument.readings.currentEngine, now);
  return (
    <>
      <Timeline readings={readings} pickedId={pickedId} now={now} dates={formatting.dates} onPick={onPick} />
      <div className="compare" aria-busy={isComparing}>
        <ComparedScan page={page} />
        {current !== null && (
          <ReadingPane
            reading={current}
            side={comparison.current}
            now={now}
            dates={formatting.dates}
            typesetFormulas={typesetFormulas}
            choice={null}
          />
        )}
        {picked !== null && pickedReading !== null ? (
          <ReadingPane
            reading={pickedReading}
            side={picked}
            now={now}
            dates={formatting.dates}
            typesetFormulas={typesetFormulas}
            choice={
              <ReadingChoice reading={pickedReading} isBusy={isBusy || isComparing} onMakeCurrent={onMakeCurrent} />
            }
          />
        ) : (
          <div className="pane compare-pane">
            <p className="state">{t('This page has a single reading.')}</p>
          </div>
        )}
      </div>
      {!comparison.isMarked && (
        <p className="hint compare-hint">{t('These readings are too long to mark what changed between them.')}</p>
      )}
      {length !== null && <p className="hint compare-hint">{length}</p>}
    </>
  );
};

interface TimelineProps {
  readonly readings: readonly RecordedReading[];
  readonly pickedId: string | null;
  readonly now: Date;
  readonly dates: DateFormatting;
  readonly onPick: (readingId: string) => void;
}

const timelineEntryClass = (reading: RecordedReading, isPicked: boolean): string => {
  return [
    'timeline-entry',
    reading.isCurrent ? 'is-current' : '',
    isPicked ? 'is-selected' : '',
    reading.matchesPageRotation ? '' : 'is-off',
  ]
    .filter((name) => name !== '')
    .join(' ');
};

const Timeline: FC<TimelineProps> = ({ readings, pickedId, now, dates, onPick }) => {
  const { t } = useTranslation();
  return (
    <ul className="timeline" aria-label={t('Readings of this page')}>
      {readings.map((reading) => {
        const note = readingNoteText(t, reading);
        const isPicked = reading.id === pickedId;
        const content = (
          <>
            <b>{readingTitle(t, dates, reading, now)}</b>
            {note !== null && <span className="hint">{note}</span>}
          </>
        );
        return (
          <li key={reading.id}>
            {reading.isCurrent ? (
              <div className={timelineEntryClass(reading, isPicked)}>{content}</div>
            ) : (
              <button
                type="button"
                className={timelineEntryClass(reading, isPicked)}
                aria-pressed={isPicked}
                onClick={() => onPick(reading.id)}
              >
                {content}
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
};

const ComparedScan: FC<{ readonly page: PageDetails }> = ({ page }) => {
  const { t } = useTranslation();
  const titleId = useId();
  const { viewport, frame, image } = useScanLayout(page.rotation, false);
  return (
    <section className="pane compare-pane" aria-labelledby={titleId}>
      <div className="compare-pane-title">
        <h2 id={titleId} className="pane-title">
          {t('Scan')}
        </h2>
      </div>
      <div ref={viewport} className="scan-viewport">
        <div ref={frame} className="scan-frame">
          <img ref={image} src={page.imageUrl} alt={scanDescription(t, page)} decoding="async" />
        </div>
      </div>
    </section>
  );
};

interface ReadingPaneProps {
  readonly reading: RecordedReading;
  readonly side: ComparedSide;
  readonly now: Date;
  readonly dates: DateFormatting;
  readonly typesetFormulas: FormulaTypesetter;
  readonly choice: ReactNode;
}

const ReadingPane: FC<ReadingPaneProps> = ({ reading, side, now, dates, typesetFormulas, choice }) => {
  const { t } = useTranslation();
  const titleId = useId();
  return (
    <section className="pane compare-pane" aria-labelledby={titleId}>
      <div className="compare-pane-title">
        <h2 id={titleId} className="pane-title">
          {readingTitle(t, dates, reading, now)}
        </h2>
        {reading.isCurrent && <span className="chip chip-accent">{t('current', { context: 'reading' })}</span>}
      </div>
      <p className="reading-settings">{settingsText(t, reading.settings, reading.rotation)}</p>
      {side.sanitizedHtml.trim() === '' ? (
        <p className="state">{t('No text recognized on this page.')}</p>
      ) : (
        <ComparedText sanitizedHtml={side.sanitizedHtml} typesetFormulas={typesetFormulas} />
      )}
      {choice}
    </section>
  );
};

interface ReadingChoiceProps {
  readonly reading: RecordedReading;
  // Marked aria-disabled rather than disabled: a disabled button loses the focus, which would leave the button just
  // used.
  readonly isBusy: boolean;
  readonly onMakeCurrent: (readingId: string) => void;
}

const ReadingChoice: FC<ReadingChoiceProps> = ({ reading, isBusy, onMakeCurrent }) => {
  const { t } = useTranslation();
  const refusal = choiceRefusalText(t, reading);
  if (refusal !== null) return <p className="hint reading-choice">{refusal}</p>;
  return (
    <div className="reading-choice">
      <button
        type="button"
        className="btn"
        aria-disabled={isBusy ? 'true' : undefined}
        onClick={() => {
          if (!isBusy) onMakeCurrent(reading.id);
        }}
      >
        {t('Make this reading current')}
      </button>
    </div>
  );
};

interface ComparedTextProps {
  readonly sanitizedHtml: string;
  readonly typesetFormulas: FormulaTypesetter;
}

const ComparedText: FC<ComparedTextProps> = ({ sanitizedHtml, typesetFormulas }) => {
  const container = useComparedText(sanitizedHtml, typesetFormulas);
  return <div ref={container} className="ocr-render compared-text" />;
};
