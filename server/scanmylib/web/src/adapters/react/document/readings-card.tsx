import type { FC } from 'react';
import { useTranslation } from 'react-i18next';

import {
  type DocumentReread,
  type RereadChange,
  rereadOffer,
  rereadProgressRatio,
} from '../../../domain/document-rereads.ts';
import type { DocumentReadings } from '../../../domain/reading-engines.ts';
import { Icon } from '../shell/icon.tsx';
import { readingLines, readingsNotice } from './readings-text.ts';
import { rereadButton, rereadProgressText } from './reread-text.ts';

export interface ReadingsCardProps {
  readonly readings: DocumentReadings;
  readonly keptStalePageCount: number;
  readonly reread: DocumentReread | null;
  readonly isChangingReread: boolean;
  readonly onReread: () => void;
  readonly onChangeReread: (rereadId: number, change: RereadChange) => void;
}

export const ReadingsCard: FC<ReadingsCardProps> = ({
  readings,
  keptStalePageCount,
  reread,
  isChangingReread,
  onReread,
  onChangeReread,
}) => {
  const { t } = useTranslation();
  const notice = readingsNotice(t, readings);
  return (
    <section className="card" aria-labelledby="readings-title">
      <h2 id="readings-title" className="card-title">
        {t('Readings')}
      </h2>
      {reread === null ? (
        <EngineReadings readings={readings} keptStalePageCount={keptStalePageCount} onReread={onReread} />
      ) : (
        <RereadProgress
          reread={reread}
          readings={readings}
          isChangingReread={isChangingReread}
          onChangeReread={onChangeReread}
        />
      )}
      {notice !== null && (
        <div className="notice readings-notice">
          <Icon name="alert" />
          <p>{notice}</p>
        </div>
      )}
    </section>
  );
};

interface EngineReadingsProps {
  readonly readings: DocumentReadings;
  readonly keptStalePageCount: number;
  readonly onReread: () => void;
}

const EngineReadings: FC<EngineReadingsProps> = ({ readings, keptStalePageCount, onReread }) => {
  const { t } = useTranslation();
  const reread = rereadButton(t, rereadOffer(readings, keptStalePageCount));
  return (
    <>
      {/* biome-ignore lint/a11y/noRedundantRoles: Safari drops the role of a list drawn without its markers. */}
      <ul className="readings-list" role="list">
        {readingLines(t, readings).map(({ key, label, tag, pageCountText }) => (
          <li key={key} className={tag?.tone === 'current' ? 'reading-line is-current' : 'reading-line'}>
            <span className="reading-engine">
              {label}
              {tag !== null && (
                <>
                  {' '}
                  <span className={`reading-tag reading-tag-${tag.tone}`}>{tag.text}</span>
                </>
              )}
            </span>
            <span className="reading-count">{pageCountText}</span>
          </li>
        ))}
      </ul>
      {reread !== null && (
        <div className="button-row readings-actions">
          <button type="button" className="btn btn-primary" disabled={!reread.isAvailable} onClick={onReread}>
            {reread.isAvailable && <Icon name="refresh" />}
            {reread.label}
          </button>
        </div>
      )}
    </>
  );
};

interface RereadProgressProps {
  readonly reread: DocumentReread;
  readonly readings: DocumentReadings;
  readonly isChangingReread: boolean;
  readonly onChangeReread: (rereadId: number, change: RereadChange) => void;
}

const RereadProgress: FC<RereadProgressProps> = ({ reread, readings, isChangingReread, onChangeReread }) => {
  const { t } = useTranslation();
  const text = rereadProgressText(t, reread, readings);
  const isRunning = reread.state === 'running';
  return (
    <div className="reread-progress" aria-live="polite">
      <p className="reread-progress-line">
        <strong>{text.heading}</strong>
        {` · ${text.details}`}
      </p>
      <progress
        className="progress-bar"
        max={1}
        value={rereadProgressRatio(reread)}
        aria-label={t('Re-read progress')}
      />
      {text.failedNotice !== null && <p className="hint">{text.failedNotice}</p>}
      {text.pausedNotice !== null && <p className="hint">{text.pausedNotice}</p>}
      <div className="button-row readings-actions">
        {isRunning ? (
          <button
            type="button"
            className="btn"
            disabled={isChangingReread}
            onClick={() => onChangeReread(reread.id, 'pause')}
          >
            <Icon name="pause" />
            {t('Pause')}
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-primary"
            disabled={isChangingReread}
            onClick={() => onChangeReread(reread.id, 'resume')}
          >
            <Icon name="play" />
            {t('Resume')}
          </button>
        )}
        <button
          type="button"
          className="btn btn-danger"
          disabled={isChangingReread}
          onClick={() => onChangeReread(reread.id, 'cancel')}
        >
          <Icon name="x" />
          {t('Cancel')}
        </button>
      </div>
    </div>
  );
};
