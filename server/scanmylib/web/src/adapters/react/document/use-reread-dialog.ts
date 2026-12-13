import { type RefObject, useEffect, useRef, useState } from 'react';

import type { DocumentWithPages } from '../../../domain/document-details.ts';
import {
  canLaunchReread,
  type RereadLaunch,
  type RereadPreview,
  selectRereadPages,
} from '../../../domain/document-rereads.ts';
import { useModal } from '../dialogs/use-modal.ts';

export type RereadOutcome =
  | { readonly kind: 'canceled' }
  | { readonly kind: 'launched'; readonly document: DocumentWithPages }
  | { readonly kind: 'failed'; readonly failure: unknown };

export interface RereadDialogState {
  readonly dialog: RefObject<HTMLDialogElement | null>;
  readonly cancelButton: RefObject<HTMLButtonElement | null>;
  readonly preview: RereadPreview | null;
  readonly includesKept: boolean;
  readonly canLaunch: boolean;
  readonly isBusy: boolean;
  readonly onIncludesKeptChange: (includesKept: boolean) => void;
  readonly onFormSubmit: () => void;
  readonly onCancel: () => void;
  readonly onClose: () => void;
}

export const useRereadDialog = (
  readPreview: (signal: AbortSignal) => Promise<RereadPreview>,
  launch: (launch: RereadLaunch) => Promise<DocumentWithPages>,
  onClosed: (outcome: RereadOutcome) => void,
): RereadDialogState => {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const outcome = useRef<RereadOutcome>({ kind: 'canceled' });
  const [preview, setPreview] = useState<RereadPreview | null>(null);
  const [includesKept, setIncludesKept] = useState(false);
  const [isBusy, setBusy] = useState(false);
  // Cancel has the focus, so that Enter never launches a long re-read by accident.
  const returnFocus = useModal(dialog, cancelButton);
  const canLaunch = preview !== null && canLaunchReread(selectRereadPages(preview, includesKept));

  // The preview lives and dies with the dialog: closed before the answer, it reads nothing more.
  useEffect(() => {
    const closing = new AbortController();
    readPreview(closing.signal).then(setPreview, (failure: unknown) => {
      if (closing.signal.aborted) return;
      outcome.current = { kind: 'failed', failure };
      dialog.current?.close();
    });
    return () => closing.abort();
  }, [readPreview]);

  const launchReread = async (shown: RereadPreview): Promise<void> => {
    setBusy(true);
    try {
      outcome.current = { kind: 'launched', document: await launch({ engine: shown.engine, includesKept }) };
    } catch (failure) {
      outcome.current = { kind: 'failed', failure };
    }
    dialog.current?.close();
  };

  return {
    dialog,
    cancelButton,
    preview,
    includesKept,
    canLaunch,
    isBusy,
    onIncludesKeptChange: setIncludesKept,
    onFormSubmit: () => {
      if (isBusy || preview === null || !canLaunch) return;
      // launchReread tells its failure through the dialog's outcome, so its promise never rejects.
      void launchReread(preview);
    },
    onCancel: () => {
      if (!isBusy) dialog.current?.close();
    },
    onClose: () => {
      returnFocus();
      onClosed(outcome.current);
    },
  };
};
