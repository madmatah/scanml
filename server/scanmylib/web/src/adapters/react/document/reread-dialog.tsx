import { type FC, useId } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';

import type { DocumentWithPages } from '../../../domain/document-details.ts';
import type { RereadLaunch, RereadPreview } from '../../../domain/document-rereads.ts';
import type { NumberFormatting } from '../../../domain/formatting.ts';
import { Icon } from '../shell/icon.tsx';
import { LoadingState } from '../shell/loading-state.tsx';
import { rereadDialogText, rereadDialogTitle } from './reread-text.ts';
import { type RereadOutcome, useRereadDialog } from './use-reread-dialog.ts';

export interface RereadDialogProps {
  readonly documentTitle: string;
  readonly formatting: NumberFormatting;
  readonly readPreview: (signal: AbortSignal) => Promise<RereadPreview>;
  readonly launch: (launch: RereadLaunch) => Promise<DocumentWithPages>;
  readonly onClosed: (outcome: RereadOutcome) => void;
}

export const RereadDialog: FC<RereadDialogProps> = ({ documentTitle, formatting, readPreview, launch, onClosed }) => {
  const { t } = useTranslation();
  const titleId = useId();
  const {
    dialog,
    cancelButton,
    preview,
    includesKept,
    canLaunch,
    isBusy,
    onIncludesKeptChange,
    onFormSubmit,
    onCancel,
    onClose,
  } = useRereadDialog(readPreview, launch, onClosed);
  const text = preview === null ? null : rereadDialogText(t, formatting, preview, includesKept);

  // aria-disabled rather than disabled, so that the focused button keeps the focus while the launch is sent.
  const busyState = isBusy ? 'true' : undefined;

  return createPortal(
    <dialog
      ref={dialog}
      className="dialog reread-dialog"
      aria-labelledby={titleId}
      aria-busy={preview === null}
      onCancel={(event) => {
        // Escape must not drop a launch that is being sent.
        if (isBusy) event.preventDefault();
      }}
      onClose={onClose}
    >
      <form
        className="dialog-body"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          onFormSubmit();
        }}
      >
        <h2 id={titleId} className="dialog-title">
          {rereadDialogTitle(t, documentTitle)}
        </h2>
        {text === null ? (
          <LoadingState />
        ) : (
          <>
            <p className="reread-engines">
              <span>{text.sources}</span>
              <Icon name="arrow-right" />
              <span>{text.engine}</span>
            </p>
            {text.rows.length > 0 && (
              <dl className="reread-costs">
                {text.rows.map(({ name, label, text: rowText }) => (
                  <div key={name} className="reread-cost">
                    <dt>{label}</dt>
                    <dd>{rowText}</dd>
                  </div>
                ))}
              </dl>
            )}
            {text.keptNotice !== null && (
              <div className="notice reread-kept">
                <Icon name="pin" />
                <p>
                  {text.keptNotice}{' '}
                  <label className="reread-kept-choice">
                    <input
                      type="checkbox"
                      name="include-kept"
                      checked={includesKept}
                      onChange={(event) => onIncludesKeptChange(event.target.checked)}
                    />
                    <span>{text.keptChoice}</span>
                  </label>
                </p>
              </div>
            )}
            <p className="dialog-text">{text.explanation}</p>
          </>
        )}
        <div className="dialog-actions">
          <button ref={cancelButton} type="button" className="btn" aria-disabled={busyState} onClick={onCancel}>
            {t('Cancel')}
          </button>
          <button type="submit" className="btn btn-primary" disabled={!canLaunch} aria-disabled={busyState}>
            {text?.launchLabel ?? t('Re-read…')}
          </button>
        </div>
      </form>
    </dialog>,
    document.body,
  );
};
