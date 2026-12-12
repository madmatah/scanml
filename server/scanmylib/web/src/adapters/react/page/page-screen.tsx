import { type FC, type ReactNode, useId } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import type { Clipboard } from '../../../application/clipboard.ts';
import { isNotFound } from '../../../application/document-loader.ts';
import type { DocumentStore } from '../../../application/document-store.ts';
import type { PageStore } from '../../../application/page-store.ts';
import type { Scheduler } from '../../../application/scheduler.ts';
import { groupPages, hasPlacedPages, type PageSummary } from '../../../domain/document-details.ts';
import type { DateFormatting, NumberFormatting } from '../../../domain/formatting.ts';
import {
  hasPendingReading,
  type PageDetails,
  type PageNeighbors,
  turnedLeft,
  turnedRight,
} from '../../../domain/page-details.ts';
import type { EngineIdentity } from '../../../domain/reading-engines.ts';
import { numberSourceLabel, pageShortLabel, pageStatusLabel, pageTitle } from '../../i18next/page-labels.ts';
import { ConfirmDialog } from '../dialogs/confirm-dialog.tsx';
import { PlacementChip, shownPlacement } from '../document/placement-chip.tsx';
import type { FormulaTypesetter } from '../sanitized-html/use-sanitized-html.ts';
import { errorMessage } from '../shell/error-message.ts';
import { ErrorState } from '../shell/error-state.tsx';
import { Icon, type IconName } from '../shell/icon.tsx';
import { LoadingState } from '../shell/loading-state.tsx';
import { comparisonPath, documentPath, PATHS, pagePath } from '../shell/navigation.ts';
import type { Toasts } from '../shell/toasts.ts';
import { useRouteId } from '../shell/use-route-id.ts';
import { buildKeptNotice, buildRereadNotice, detailRows, numberHelp } from './page-text.ts';
import { ScanPane } from './scan-pane.tsx';
import { TextPane } from './text-pane.tsx';
import { usePageNumberField } from './use-page-number-field.ts';
import { usePageScreen } from './use-page-screen.ts';

export interface PageScreenProps {
  readonly pages: PageStore;
  readonly documents: Pick<DocumentStore, 'readDocument'>;
  readonly scheduler: Scheduler;
  readonly toasts: Toasts;
  readonly clipboard: Clipboard;
  readonly formatting: NumberFormatting;
  readonly dates: DateFormatting;
  readonly typesetFormulas: FormulaTypesetter;
}

// Each page has a screen of its own, so that going to the previous or the next page starts the next one afresh.
export const PageScreen: FC<PageScreenProps> = (props) => {
  const pageId = useRouteId('pageId');
  if (pageId === null) return null;
  return <PageView key={pageId} pageId={pageId} {...props} />;
};

interface PageViewProps extends PageScreenProps {
  readonly pageId: string;
}

const PageView: FC<PageViewProps> = ({
  pageId,
  pages,
  documents,
  scheduler,
  toasts,
  clipboard,
  formatting,
  dates,
  typesetFormulas,
}) => {
  const { t } = useTranslation();
  const {
    load,
    now,
    neighbors,
    isBusy,
    isConfirmingDelete,
    isScanFullWidth,
    showsMarkdown,
    onRetry,
    onSaveNumber,
    onInvalidNumber,
    onClearNumber,
    onRotate,
    onExclude,
    onReadAgain,
    onEndKeptState,
    onDelete,
    onDeleteClosed,
    onToggleFullWidth,
    onToggleMarkdown,
    onCopyMarkdown,
  } = usePageScreen(pageId, { pages, documents, scheduler, toasts, clipboard });

  if (load.phase === 'loading') {
    return (
      <section className="view page-view">
        <LoadingState />
      </section>
    );
  }
  if (load.phase === 'failed') {
    const isMissing = isNotFound(load.failure);
    return (
      <section className="view page-view">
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

  const { page, document: shownDocument, sanitizedHtml } = load;
  const shownNeighbors = neighbors ?? { previous: null, next: null, position: null };
  return (
    <section className="view page-view">
      <nav className="breadcrumb" aria-label={t('Breadcrumb')}>
        <Link to={PATHS.home}>{t('Library')}</Link>
        <span className="breadcrumb-separator" aria-hidden="true">
          ›
        </span>
        <Link to={documentPath(shownDocument.id)}>{shownDocument.title}</Link>
        <span className="breadcrumb-separator" aria-hidden="true">
          ›
        </span>
        <span aria-current="page">{pageTitle(t, page)}</span>
      </nav>
      <PageHeader page={page} documentPages={shownDocument.pages} neighbors={shownNeighbors} />
      <PageNotices
        page={page}
        currentEngine={shownDocument.readings.currentEngine}
        dates={dates}
        now={now}
        isBusy={isBusy}
        onTryAgain={onReadAgain}
        onEndKeptState={onEndKeptState}
      />
      <PageToolbar
        page={page}
        isBusy={isBusy}
        onSaveNumber={onSaveNumber}
        onInvalidNumber={onInvalidNumber}
        onClearNumber={onClearNumber}
        onRotate={onRotate}
        onExclude={onExclude}
        onReadAgain={onReadAgain}
        onDelete={onDelete}
      />
      <div className="page-split">
        <ScanPane page={page} isFullWidth={isScanFullWidth} onToggleFullWidth={onToggleFullWidth} />
        <TextPane
          page={page}
          sanitizedHtml={sanitizedHtml}
          typesetFormulas={typesetFormulas}
          showsMarkdown={showsMarkdown}
          onToggleMarkdown={onToggleMarkdown}
          onCopyMarkdown={onCopyMarkdown}
        />
      </div>
      <details className="card page-details">
        <summary>{t('Technical details')}</summary>
        <dl className="details-list">
          {detailRows(t, page, { numbers: formatting, dates }).map(({ term, description, isCode }) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>{isCode ? <code>{description}</code> : description}</dd>
            </div>
          ))}
        </dl>
      </details>
      {isConfirmingDelete && (
        <ConfirmDialog
          title={t('Delete this page?')}
          message={t(
            'The scan, its text and its illustrations will be moved to the library’s trash (.trash), then the document will be reassembled.',
          )}
          confirmLabel={t('Delete page')}
          isDanger
          onClosed={onDeleteClosed}
        />
      )}
    </section>
  );
};

interface PageHeaderProps {
  readonly page: PageDetails;
  readonly documentPages: readonly PageSummary[];
  readonly neighbors: PageNeighbors;
}

const PageHeader: FC<PageHeaderProps> = ({ page, documentPages, neighbors }) => {
  const { t } = useTranslation();
  const source = numberSourceLabel(t, page.numberSource);
  const status = pageStatusLabel(t, page.status);
  const showsUnplaced = hasPlacedPages(groupPages(documentPages));
  const { position } = neighbors;
  return (
    <header className="page-header">
      <div className="page-heading">
        <h1 tabIndex={-1}>{pageTitle(t, page)}</h1>
        {/* biome-ignore lint/a11y/noRedundantRoles: Safari drops the role of a list drawn without its markers. */}
        <ul className="chips" role="list">
          {source !== null && (
            <li className={`chip chip-source source-${page.numberSource}`} title={source.description}>
              {source.label}
            </li>
          )}
          <li className={`chip chip-${status.tone}`}>{status.label}</li>
          {page.isExcluded && <li className="chip chip-outline">{t('Excluded', { context: 'one page' })}</li>}
          {page.duplicateOf !== null && page.duplicateOf !== '' && <li className="chip chip-warn">{t('Duplicate')}</li>}
          {shownPlacement(t, page, showsUnplaced) !== null && (
            <li>
              <PlacementChip page={page} showsUnplaced={showsUnplaced} />
            </li>
          )}
        </ul>
      </div>
      <nav className="pager" aria-label={t('Document pages')}>
        <NeighborLink neighbor={neighbors.previous} rel="prev">
          <Icon name="chevron-left" />
          <span className="btn-label">{t('Previous')}</span>
        </NeighborLink>
        <span className="pager-position">{position === null ? '' : `${position.index + 1} / ${position.count}`}</span>
        <NeighborLink neighbor={neighbors.next} rel="next">
          <span className="btn-label">{t('Next')}</span>
          <Icon name="chevron-right" />
        </NeighborLink>
      </nav>
    </header>
  );
};

interface NeighborLinkProps {
  readonly neighbor: PageSummary | null;
  readonly rel: 'prev' | 'next';
  readonly children: ReactNode;
}

const NeighborLink: FC<NeighborLinkProps> = ({ neighbor, rel, children }) => {
  const { t } = useTranslation();
  if (neighbor === null) {
    return (
      // biome-ignore lint/a11y/useValidAnchor: a link with nowhere to go, marked as such, keeps its place in the pager.
      <a className="btn" rel={rel} aria-disabled="true">
        {children}
      </a>
    );
  }
  return (
    <Link
      className="btn"
      rel={rel}
      to={pagePath(neighbor.id)}
      title={pageShortLabel(t, { page_label: neighbor.pageLabel })}
    >
      {children}
    </Link>
  );
};

interface PageNoticesProps {
  readonly page: PageDetails;
  readonly currentEngine: EngineIdentity | null;
  readonly dates: DateFormatting;
  readonly now: Date;
  readonly isBusy: boolean;
  readonly onTryAgain: () => void;
  readonly onEndKeptState: () => void;
}

const PageNotices: FC<PageNoticesProps> = ({ page, currentEngine, dates, now, isBusy, onTryAgain, onEndKeptState }) => {
  const { t } = useTranslation();
  const kept = buildKeptNotice(t, dates, page, now);
  const reread = buildRereadNotice(t, page, currentEngine);
  const hasError = page.status === 'error';
  const isDuplicate = page.duplicateOf !== null && page.duplicateOf !== '';
  return (
    <div
      className="page-notices"
      hidden={kept === null && reread === null && !hasError && !isDuplicate && !page.isExcluded}
    >
      {kept !== null && (
        <div className="notice notice-kept">
          <Icon name="pin" />
          <p>
            <strong>{kept.title}</strong> {kept.body}{' '}
            <ActionButton className="link-button" isUnavailable={isBusy} onActivate={onEndKeptState}>
              {kept.endLabel}
            </ActionButton>
          </p>
        </div>
      )}
      {reread?.kind === 'waiting' && (
        <div className="notice notice-waiting">
          <Icon name="refresh" />
          <p>
            <strong>{reread.title}</strong> {reread.body}
          </p>
        </div>
      )}
      {reread?.kind === 'failed' && (
        <div className="notice notice-danger">
          <Icon name="alert" />
          <p>
            <strong>{reread.title}</strong> {reread.body}{' '}
            <ActionButton className="link-button" isUnavailable={isBusy} onActivate={onTryAgain}>
              {reread.tryAgainLabel}
            </ActionButton>
            {reread.detail !== null && <span className="notice-detail">{reread.detail}</span>}
          </p>
        </div>
      )}
      {hasError && (
        <div className="notice notice-danger">
          <Icon name="alert" />
          <p>
            <strong>{t('Couldn’t read the text.')}</strong> {t('You can read the text again or rotate the page.')}
            {page.error !== null && page.error !== '' && (
              <span className="notice-detail">{t('Details: {{error}}', { error: page.error })}</span>
            )}
          </p>
        </div>
      )}
      {isDuplicate && page.duplicateOf !== null && (
        <div className="notice notice-warn">
          <Icon name="copy" />
          <p>
            <strong>{t('Duplicate.')}</strong> {t('A newer scan has the same number and replaces it in the document.')}{' '}
            <Link to={pagePath(page.duplicateOf)}>{t('See the page kept')}</Link>
          </p>
        </div>
      )}
      {page.isExcluded && (
        <div className="notice">
          <Icon name="eye-off" />
          <p>
            <strong>{t('Page excluded.')}</strong> {t('It does not appear in document.md.')}
          </p>
        </div>
      )}
    </div>
  );
};

interface PageToolbarProps {
  readonly page: PageDetails;
  readonly isBusy: boolean;
  readonly onSaveNumber: (number: number) => void;
  readonly onInvalidNumber: () => void;
  readonly onClearNumber: () => void;
  readonly onRotate: (rotation: number) => void;
  readonly onExclude: (isExcluded: boolean) => void;
  readonly onReadAgain: () => void;
  readonly onDelete: () => void;
}

const PageToolbar: FC<PageToolbarProps> = ({
  page,
  isBusy,
  onSaveNumber,
  onInvalidNumber,
  onClearNumber,
  onRotate,
  onExclude,
  onReadAgain,
  onDelete,
}) => {
  const { t } = useTranslation();
  const numberId = useId();
  const numberHelpId = useId();
  const rotateLabelId = useId();
  const numberField = usePageNumberField(page, { isBusy, onSaveNumber, onInvalidNumber });

  return (
    <section className="card page-toolbar" aria-label={t('Page actions')}>
      <form className="number-form" noValidate onSubmit={numberField.onSubmit}>
        <label htmlFor={numberId} className="field-label">
          {t('Page number')}
        </label>
        <div className="number-controls">
          <input
            ref={numberField.input}
            id={numberId}
            type="number"
            inputMode="numeric"
            min={1}
            max={9999}
            step={1}
            className="input input-number"
            aria-describedby={numberHelpId}
          />
          <button type="submit" className="btn" aria-disabled={isBusy ? 'true' : undefined}>
            <Icon name="check" />
            {t('Save')}
          </button>
          <ActionButton
            className="btn btn-ghost"
            isUnavailable={isBusy || page.manualNumber === null}
            onActivate={onClearNumber}
          >
            {t('Clear')}
          </ActionButton>
        </div>
        <p id={numberHelpId} className="hint">
          {numberHelp(t, page)}
        </p>
      </form>
      <div className="button-row page-actions">
        {/* biome-ignore lint/a11y/useSemanticElements: a fieldset would draw its own border and margins in the row. */}
        <div className="rotate-group" role="group" aria-labelledby={rotateLabelId}>
          <span id={rotateLabelId} className="rotate-group-label">
            {t('Rotate')}
          </span>
          <IconButton
            iconName="rotate-left"
            label={t('Rotate 90° to the left')}
            isUnavailable={isBusy}
            onActivate={() => onRotate(turnedLeft(page.rotation))}
          />
          <IconButton
            iconName="rotate-right"
            label={t('Rotate 90° to the right')}
            isUnavailable={isBusy}
            onActivate={() => onRotate(turnedRight(page.rotation))}
          />
        </div>
        <ActionButton className="btn" isUnavailable={isBusy} onActivate={() => onExclude(!page.isExcluded)}>
          <Icon name={page.isExcluded ? 'eye' : 'eye-off'} />
          <span className="label-long">
            {page.isExcluded ? t('Put back in the document') : t('Exclude from the document')}
          </span>
          <span className="label-short">{page.isExcluded ? t('Put back') : t('Exclude')}</span>
        </ActionButton>
        {page.readingEngine !== null && (
          <Link className="btn" to={comparisonPath(page.id)}>
            <Icon name="columns" />
            {t('Compare readings')}
          </Link>
        )}
        <ActionButton className="btn" isUnavailable={isBusy || hasPendingReading(page)} onActivate={onReadAgain}>
          <Icon name="refresh" />
          {t('Read the text again')}
        </ActionButton>
        <ActionButton className="btn btn-danger" isUnavailable={isBusy} onActivate={onDelete}>
          <Icon name="trash" />
          {t('Delete')}
        </ActionButton>
      </div>
    </section>
  );
};

interface ActionButtonProps {
  readonly className: string;
  // Marked aria-disabled rather than disabled: a disabled button loses the focus, which would leave the button just
  // used.
  readonly isUnavailable: boolean;
  readonly onActivate: () => void;
  readonly children: ReactNode;
}

const ActionButton: FC<ActionButtonProps> = ({ className, isUnavailable, onActivate, children }) => {
  return (
    <button
      type="button"
      className={className}
      aria-disabled={isUnavailable ? 'true' : undefined}
      onClick={() => {
        if (!isUnavailable) onActivate();
      }}
    >
      {children}
    </button>
  );
};

interface IconButtonProps {
  readonly iconName: IconName;
  readonly label: string;
  readonly isUnavailable: boolean;
  readonly onActivate: () => void;
}

const IconButton: FC<IconButtonProps> = ({ iconName, label, isUnavailable, onActivate }) => {
  return (
    <button
      type="button"
      className="btn btn-icon"
      aria-label={label}
      title={label}
      aria-disabled={isUnavailable ? 'true' : undefined}
      onClick={() => {
        if (!isUnavailable) onActivate();
      }}
    >
      <Icon name={iconName} />
    </button>
  );
};
