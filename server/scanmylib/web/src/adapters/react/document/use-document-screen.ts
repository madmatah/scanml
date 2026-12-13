import { type RefObject, useCallback, useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';

import type { Clipboard } from '../../../application/clipboard.ts';
import type { DocumentFields } from '../../../application/document-catalog.ts';
import { createDocumentLoader, type DocumentLoad, type DocumentLoader } from '../../../application/document-loader.ts';
import type { DocumentStore } from '../../../application/document-store.ts';
import { watchEngineReachability } from '../../../application/engine-reachability.ts';
import { callOncePerSnapshot, type EngineStatus } from '../../../application/engine-status.ts';
import { watchQueueMoves } from '../../../application/queue-moves.ts';
import type { Scheduler } from '../../../application/scheduler.ts';
import { type UploadQueue, watchSentUploads } from '../../../application/upload-queue.ts';
import type { DocumentDetails, DocumentWithPages } from '../../../domain/document-details.ts';
import type { RereadChange, RereadLaunch, RereadPreview } from '../../../domain/document-rereads.ts';
import { countKeptPages, type PageFilter, pageFilterInEffect } from '../../../domain/reading-engines.ts';
import type { ReadingOrder } from '../../../domain/reading-order.ts';
import { queueKeyOf } from '../../../domain/server-status.ts';
import { quoted } from '../../i18next/formatted-text.ts';
import { errorMessage } from '../shell/error-message.ts';
import { documentTitle, PATHS } from '../shell/navigation.ts';
import type { Toasts } from '../shell/toasts.ts';
import type { RereadOutcome } from './use-reread-dialog.ts';

export type OpenDialog = 'edit' | 'delete' | 'reread' | null;

export interface DocumentScreenServices {
  readonly store: DocumentStore;
  readonly engineStatus: EngineStatus;
  readonly scheduler: Scheduler;
  readonly toasts: Toasts;
  readonly clipboard: Clipboard;
  readonly uploads: UploadQueue<File>;
}

export interface DocumentScreenState {
  readonly load: DocumentLoad;
  readonly openDialog: OpenDialog;
  readonly isOrganizing: boolean;
  readonly isChangingReread: boolean;
  readonly includesScans: boolean;
  readonly markdownUrl: string;
  readonly archiveUrl: string;
  readonly heading: RefObject<HTMLHeadingElement | null>;
  readonly organizeButton: RefObject<HTMLButtonElement | null>;
  readonly pageFilter: PageFilter;
  readonly keptPageCount: number;
  readonly onEdit: () => void;
  readonly onDelete: () => void;
  readonly onSaveDetails: (fields: DocumentFields) => Promise<DocumentDetails>;
  readonly onEditClosed: (saved: DocumentDetails | null) => void;
  readonly onDeleteClosed: (isConfirmed: boolean, deletedTitle: string) => void;
  readonly onReread: () => void;
  readonly onReadRereadPreview: (signal: AbortSignal) => Promise<RereadPreview>;
  readonly onLaunchReread: (launch: RereadLaunch) => Promise<DocumentWithPages>;
  readonly onRereadClosed: (outcome: RereadOutcome) => void;
  readonly onChangeReread: (rereadId: number, change: RereadChange) => void;
  readonly onOrganize: () => void;
  readonly onSaveOrder: (order: ReadingOrder) => Promise<DocumentWithPages>;
  readonly onResetOrder: () => Promise<DocumentWithPages>;
  readonly onReload: () => void;
  readonly onDoneOrganizing: () => void;
  readonly onIncludesScansChange: (includesScans: boolean) => void;
  readonly onCopyFolder: (folder: string) => void;
  readonly onPageFilterChange: (pageFilter: PageFilter) => void;
}

export const useDocumentScreen = (
  documentId: string,
  { store, engineStatus, scheduler, toasts, clipboard, uploads }: DocumentScreenServices,
): DocumentScreenState => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [load, setLoad] = useState<DocumentLoad>({ phase: 'loading' });
  const [openDialog, setOpenDialog] = useState<OpenDialog>(null);
  const [isOrganizing, setOrganizing] = useState(false);
  const [isChangingReread, setChangingReread] = useState(false);
  const [includesScans, setIncludesScans] = useState(false);
  const [chosenPageFilter, setChosenPageFilter] = useState<PageFilter>('all');
  const loader = useRef<DocumentLoader | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const organizeButton = useRef<HTMLButtonElement>(null);
  const title = load.phase === 'loaded' ? load.document.title : null;
  const keptPageCount = load.phase === 'loaded' ? countKeptPages(load.document.pages) : 0;

  // The title of the previous screen stays until the document's own is known.
  useEffect(() => {
    if (title !== null) document.title = documentTitle(title);
  }, [title]);

  useEffect(() => {
    const leaving = new AbortController();
    let shownReadings: DocumentWithPages['readings'] | null = null;
    const documentLoader = createDocumentLoader({
      read: (signal) => store.readDocument(documentId, signal),
      scheduler,
      isUploading: () => uploads.isBusy(documentId),
      leaving: leaving.signal,
      onChange: (next) => {
        if (next.phase === 'loaded') shownReadings = next.document.readings;
        setLoad(next);
      },
      onDeleted: () => {
        toasts.show(t('This document has been deleted.'), 'error');
        void navigate(PATHS.home, { replace: true });
      },
    });
    const reloadForStatus = callOncePerSnapshot(engineStatus, () => documentLoader.load());
    // New pages from the phone, or pages whose text is now read, show without waiting for a refresh, counted from the
    // last known status, so that a page read before the first poll after opening is not missed.
    const stopWatchingQueue = watchQueueMoves(engineStatus, reloadForStatus, {
      from: engineStatus.getSnapshot().status,
      keyOf: queueKeyOf,
    });
    // Which engine is current, and so which pages an older engine read, is known only while the engine can be reached,
    // and a stopped engine moves no queue.
    const stopWatchingEngine = watchEngineReachability(engineStatus, reloadForStatus, {
      from: engineStatus.getSnapshot(),
      shownReadings: () => shownReadings,
    });
    // The pages of the photos sent from this screen show shortly after their upload.
    const stopWatchingUploads = watchSentUploads(uploads, documentId, () => documentLoader.loadAfterUpload());
    loader.current = documentLoader;
    documentLoader.load();
    return () => {
      leaving.abort();
      stopWatchingQueue();
      stopWatchingEngine();
      stopWatchingUploads();
    };
  }, [documentId, store, engineStatus, scheduler, uploads, toasts, t, navigate]);

  const edited = (saved: DocumentDetails | null): void => {
    setOpenDialog(null);
    if (saved === null || load.phase !== 'loaded') return;
    // The api answers the saved details without the pages and their readings, which they leave as they were.
    const { pages, readings, reread } = load.document;
    loader.current?.replace({ ...saved, pages, readings, reread });
    toasts.show(t('Details saved.'), 'success');
  };

  const deleteDocument = async (deletedTitle: string): Promise<void> => {
    try {
      await store.deleteDocument(documentId);
      toasts.show(t('Document {{title}} moved to the trash.', { title: quoted(t, deletedTitle) }), 'success');
      await navigate(PATHS.home, { replace: true });
    } catch (failure) {
      toasts.show(errorMessage(t, failure, t('Could not delete.')), 'error');
    }
  };

  // A change of the order and a refresh cannot cross: the loader tells them apart.
  const writeOrder = async (request: () => Promise<DocumentWithPages>): Promise<DocumentWithPages> => {
    const documentLoader = loader.current;
    if (documentLoader === null) throw new Error('The document is organized before it is loaded');
    return await documentLoader.writeOrder(request);
  };

  const stopOrganizing = (): void => {
    flushSync(() => setOrganizing(false));
    const button = organizeButton.current;
    // The button stays hidden when too few pages are left to organize.
    (button === null || button.hidden ? heading.current : button)?.focus();
  };

  const deleteClosed = (isConfirmed: boolean, deletedTitle: string): void => {
    setOpenDialog(null);
    // deleteDocument tells its failures in a toast, so its promise never rejects.
    if (isConfirmed) void deleteDocument(deletedTitle);
  };

  // The dialog reads its preview once it opens, and again only if the document it previews changes.
  const readRereadPreview = useCallback(
    (signal: AbortSignal) => store.readRereadPreview(documentId, signal),
    [store, documentId],
  );

  const rereadClosed = (outcome: RereadOutcome): void => {
    setOpenDialog(null);
    switch (outcome.kind) {
      case 'canceled':
        return;
      case 'launched':
        loader.current?.replace(outcome.document);
        return;
      case 'failed':
        toasts.show(errorMessage(t, outcome.failure, t('Could not re-read the book.')), 'error');
        // The api refuses when the book or the engine changed since the screen last read them.
        loader.current?.load();
        return;
      default:
        throw new Error(`Unknown outcome of a re-read's launch: ${JSON.stringify(outcome satisfies never)}`);
    }
  };

  const rereadChangeFailure = (change: RereadChange): string => {
    switch (change) {
      case 'pause':
        return t('Could not pause the re-read.');
      case 'resume':
        return t('Could not resume the re-read.');
      case 'cancel':
        return t('Could not cancel the re-read.');
    }
  };

  const changeReread = async (rereadId: number, change: RereadChange): Promise<void> => {
    setChangingReread(true);
    try {
      loader.current?.replace(await store.changeReread(documentId, rereadId, change));
    } catch (failure) {
      toasts.show(errorMessage(t, failure, rereadChangeFailure(change)), 'error');
      // The api refuses when the re-read ended since the screen last read the book, or another one was launched.
      loader.current?.load();
    } finally {
      setChangingReread(false);
    }
  };

  const copyFolder = async (folder: string): Promise<void> => {
    if (await clipboard.copyText(folder)) toasts.show(t('Folder path copied.'), 'success');
    else toasts.show(t('Could not copy: select the path by hand.'), 'error');
  };

  return {
    load,
    openDialog,
    isOrganizing,
    isChangingReread,
    includesScans,
    markdownUrl: store.markdownUrl(documentId),
    archiveUrl: store.archiveUrl(documentId, includesScans),
    heading,
    organizeButton,
    pageFilter:
      load.phase === 'loaded' ? pageFilterInEffect(chosenPageFilter, load.document.readings, keptPageCount) : 'all',
    keptPageCount,
    onEdit: () => setOpenDialog('edit'),
    onDelete: () => setOpenDialog('delete'),
    onSaveDetails: (fields) => store.updateDocument(documentId, fields),
    onEditClosed: edited,
    onDeleteClosed: deleteClosed,
    onReread: () => setOpenDialog('reread'),
    onReadRereadPreview: readRereadPreview,
    onLaunchReread: (launch) => store.launchReread(documentId, launch),
    onRereadClosed: rereadClosed,
    onChangeReread: (rereadId, change) => {
      // changeReread tells its failure in a toast, so its promise never rejects.
      void changeReread(rereadId, change);
    },
    onOrganize: () => setOrganizing(true),
    onSaveOrder: (order) => writeOrder(() => store.reorderPages(documentId, order)),
    onResetOrder: () => writeOrder(() => store.resetPageOrder(documentId)),
    onReload: () => loader.current?.load(),
    onDoneOrganizing: stopOrganizing,
    onIncludesScansChange: setIncludesScans,
    onCopyFolder: (folder) => {
      // copyFolder tells its outcome in a toast, and the clipboard's copy never rejects.
      void copyFolder(folder);
    },
    onPageFilterChange: setChosenPageFilter,
  };
};
