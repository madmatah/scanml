import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import type { DocumentWithPages } from '../domain/document-details.ts';
import { sampleDocument } from '../domain/document-summary.test-support.ts';
import { SAMPLE_DOCUMENT_ID, samplePageDetails } from '../domain/page-details.test-support.ts';
import type { PageDetails } from '../domain/page-details.ts';
import {
  CURRENT_READING_ID,
  EARLIER_READING_ID,
  sampleComparedSide,
  sampleComparison,
  sampleRecordedReading,
  sampleTimeline,
  TURNED_READING_ID,
} from '../domain/page-readings.test-support.ts';
import type { ReadingComparison, RecordedReading } from '../domain/page-readings.ts';
import { sampleDocumentReadings } from '../domain/reading-engines.test-support.ts';
import { ApiError, NetworkError } from './api-errors.ts';
import {
  type ComparisonLoad,
  type ComparisonLoader,
  createComparisonLoader,
  type ReadingChoiceOutcome,
} from './comparison-loader.ts';

interface PendingCall<Answer> {
  readonly arguments: readonly unknown[];
  readonly answer: (answer: Answer) => Promise<void>;
  readonly fail: (failure: unknown) => Promise<void>;
}

interface FakeCalls<Answer> {
  readonly calls: PendingCall<Answer>[];
  readonly call: (...callArguments: unknown[]) => Promise<Answer>;
}

interface Arrangement {
  readonly pageReads: FakeCalls<PageDetails>;
  readonly documentReads: FakeCalls<DocumentWithPages>;
  readonly readingLists: FakeCalls<RecordedReading[]>;
  readonly comparisonReads: FakeCalls<ReadingComparison>;
  readonly choices: FakeCalls<void>;
  readonly leaving: AbortController;
  readonly loads: ComparisonLoad[];
  readonly refreshFailures: unknown[];
  readonly pickFailures: unknown[];
  readonly busyChanges: boolean[];
  readonly loader: ComparisonLoader;
}

interface ShownState {
  readonly phase: string;
  readonly pickedId?: string | null;
  readonly comparedId?: string | null;
  readonly isComparing?: boolean;
}

const NOT_FOUND = 404;
const CONFLICT = 409;
const SERVER_ERROR = 500;

const settle = async (): Promise<void> => {
  await new Promise((resolve) => setImmediate(resolve));
};

const createFakeCalls = <Answer>(): FakeCalls<Answer> => {
  const calls: PendingCall<Answer>[] = [];
  return {
    calls,
    call: (...callArguments) =>
      new Promise((resolve, reject) => {
        calls.push({
          arguments: callArguments,
          answer: async (answer) => {
            resolve(answer);
            await settle();
          },
          fail: async (failure) => {
            reject(failure);
            await settle();
          },
        });
      }),
  };
};

const sampleDocumentWithPages = (): DocumentWithPages => {
  return {
    ...sampleDocument({ title: 'Example Book' }),
    slug: 'example-book',
    notes: '',
    unwarp: true,
    folder: '/data/USER/scanmylib/library/example-book',
    pages: [],
    readings: sampleDocumentReadings(),
  };
};

const comparisonWith = (pickedId: string): ReadingComparison => {
  return sampleComparison({ picked: sampleComparedSide({ readingId: pickedId, characterCount: 1610 }) });
};

const arrange = (): Arrangement => {
  const pageReads = createFakeCalls<PageDetails>();
  const documentReads = createFakeCalls<DocumentWithPages>();
  const readingLists = createFakeCalls<RecordedReading[]>();
  const comparisonReads = createFakeCalls<ReadingComparison>();
  const choices = createFakeCalls<void>();
  const leaving = new AbortController();
  const loads: ComparisonLoad[] = [];
  const refreshFailures: unknown[] = [];
  const pickFailures: unknown[] = [];
  const busyChanges: boolean[] = [];
  const loader = createComparisonLoader({
    readPage: (signal) => pageReads.call(signal),
    readDocument: (documentId, signal) => documentReads.call(documentId, signal),
    listReadings: (signal) => readingLists.call(signal),
    readComparison: (readingId, signal) => comparisonReads.call(readingId, signal),
    makeReadingCurrent: (readingId) => choices.call(readingId),
    leaving: leaving.signal,
    onChange: (load) => loads.push(load),
    onRefreshFailed: (failure) => refreshFailures.push(failure),
    onPickFailed: (failure) => pickFailures.push(failure),
    onBusyChange: (isBusy) => busyChanges.push(isBusy),
  });
  return {
    pageReads,
    documentReads,
    readingLists,
    comparisonReads,
    choices,
    leaving,
    loads,
    refreshFailures,
    pickFailures,
    busyChanges,
    loader,
  };
};

const startLoad = async (arrangement: Arrangement): Promise<void> => {
  void arrangement.loader.load();
  await settle();
};

const answerFirstReads = async (
  arrangement: Arrangement,
  callIndex: number,
  readings: RecordedReading[],
): Promise<void> => {
  await arrangement.pageReads.calls[callIndex]?.answer(samplePageDetails());
  await arrangement.readingLists.calls[callIndex]?.answer(readings);
  await arrangement.documentReads.calls[callIndex]?.answer(sampleDocumentWithPages());
};

const showTimeline = async (arrangement: Arrangement): Promise<void> => {
  await startLoad(arrangement);
  await answerFirstReads(arrangement, 0, sampleTimeline());
  await arrangement.comparisonReads.calls[0]?.answer(comparisonWith(EARLIER_READING_ID));
};

// The sample readings once the imported one is made current.
const timelineAfterChoice = (): RecordedReading[] => {
  return sampleTimeline().map((reading) => ({ ...reading, isCurrent: reading.id === EARLIER_READING_ID }));
};

const shownStates = (loads: readonly ComparisonLoad[]): ShownState[] => {
  return loads.map((load) =>
    load.phase === 'loaded'
      ? {
          phase: load.phase,
          pickedId: load.pickedId,
          comparedId: load.comparison?.picked.readingId ?? null,
          isComparing: load.isComparing,
        }
      : { phase: load.phase },
  );
};

describe('The comparison loader', () => {
  describe('The load() method', () => {
    describe('When the page has earlier readings', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
      });

      it('should show the page, its document, its readings and the comparison of the newest earlier one', () => {
        assert.deepEqual(arrangement.loads, [
          {
            phase: 'loaded',
            page: samplePageDetails(),
            document: sampleDocumentWithPages(),
            readings: sampleTimeline(),
            pickedId: EARLIER_READING_ID,
            comparison: comparisonWith(EARLIER_READING_ID),
            isComparing: false,
          },
        ]);
      });

      it('should read each with the signal of the screen', () => {
        assert.deepEqual(
          [
            arrangement.pageReads.calls[0]?.arguments,
            arrangement.readingLists.calls[0]?.arguments,
            arrangement.documentReads.calls[0]?.arguments,
            arrangement.comparisonReads.calls[0]?.arguments,
          ],
          [
            [arrangement.leaving.signal],
            [arrangement.leaving.signal],
            [SAMPLE_DOCUMENT_ID, arrangement.leaving.signal],
            [EARLIER_READING_ID, arrangement.leaving.signal],
          ],
        );
      });
    });

    describe('When the page has a single reading', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await startLoad(arrangement);
        await answerFirstReads(arrangement, 0, [sampleRecordedReading()]);
        await arrangement.comparisonReads.calls[0]?.answer(comparisonWith(CURRENT_READING_ID));
      });

      it('should compare the current reading with itself, to show its text, and pick none', () => {
        assert.deepEqual(
          {
            comparedIds: arrangement.comparisonReads.calls.map((call) => call.arguments[0]),
            states: shownStates(arrangement.loads),
          },
          {
            comparedIds: [CURRENT_READING_ID],
            states: [{ phase: 'loaded', pickedId: null, comparedId: CURRENT_READING_ID, isComparing: false }],
          },
        );
      });
    });

    describe('When the page has no recorded reading', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await startLoad(arrangement);
        await answerFirstReads(arrangement, 0, []);
      });

      it('should show the page with no comparison, and read none', () => {
        assert.deepEqual(
          { states: shownStates(arrangement.loads), comparisonReads: arrangement.comparisonReads.calls.length },
          { states: [{ phase: 'loaded', pickedId: null, comparedId: null, isComparing: false }], comparisonReads: 0 },
        );
      });
    });

    describe('When the first load fails', () => {
      const failure = new ApiError(SERVER_ERROR, 'the store is unavailable');
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await startLoad(arrangement);
        await arrangement.pageReads.calls[0]?.fail(failure);
      });

      it('should show the failure in place of the screen', () => {
        assert.deepEqual(arrangement.loads, [{ phase: 'failed', failure }]);
      });
    });

    describe('When the readings were shown', () => {
      describe('When a new load keeps the pick, and fails', () => {
        const failure = new ApiError(SERVER_ERROR, 'the store is unavailable');
        let arrangement: Arrangement;
        beforeEach(async () => {
          arrangement = arrange();
          await showTimeline(arrangement);
          await startLoad(arrangement);
          await arrangement.pageReads.calls[1]?.fail(failure);
        });

        it('should keep the readings shown, and tell the failure apart', () => {
          assert.deepEqual(
            { phases: arrangement.loads.map((load) => load.phase), refreshFailures: arrangement.refreshFailures },
            { phases: ['loaded'], refreshFailures: [failure] },
          );
        });
      });

      describe('When a new load cannot reach the api', () => {
        let arrangement: Arrangement;
        beforeEach(async () => {
          arrangement = arrange();
          await showTimeline(arrangement);
          await startLoad(arrangement);
          await arrangement.pageReads.calls[1]?.fail(new NetworkError());
        });

        it('should keep the readings shown, and leave the engine’s banner to say so', () => {
          assert.deepEqual(
            { phases: arrangement.loads.map((load) => load.phase), refreshFailures: arrangement.refreshFailures },
            { phases: ['loaded'], refreshFailures: [] },
          );
        });
      });

      describe('When the page is gone', () => {
        const failure = new ApiError(NOT_FOUND, 'page not found');
        let arrangement: Arrangement;
        beforeEach(async () => {
          arrangement = arrange();
          await showTimeline(arrangement);
          await startLoad(arrangement);
          await arrangement.pageReads.calls[1]?.fail(failure);
        });

        it('should show the failure in place of the screen', () => {
          assert.deepEqual(arrangement.loads.at(-1), { phase: 'failed', failure });
        });
      });

      describe('When a new load lists the picked reading again', () => {
        let arrangement: Arrangement;
        beforeEach(async () => {
          arrangement = arrange();
          await showTimeline(arrangement);
          void arrangement.loader.pick(TURNED_READING_ID);
          await settle();
          await arrangement.comparisonReads.calls[1]?.answer(comparisonWith(TURNED_READING_ID));
          await startLoad(arrangement);
          await answerFirstReads(arrangement, 1, sampleTimeline());
        });

        it('should compare the same reading again', () => {
          assert.equal(arrangement.comparisonReads.calls[2]?.arguments[0], TURNED_READING_ID);
        });
      });
    });

    describe('When the screen is left during the load', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await startLoad(arrangement);
        arrangement.leaving.abort();
        await arrangement.pageReads.calls[0]?.fail(new DOMException('aborted', 'AbortError'));
      });

      it('should show nothing more', () => {
        assert.deepEqual(arrangement.loads, []);
      });
    });
  });

  describe('The pick() method', () => {
    describe('When another earlier reading is picked', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.pick(TURNED_READING_ID);
        await settle();
        await arrangement.comparisonReads.calls[1]?.answer(comparisonWith(TURNED_READING_ID));
      });

      it('should mark it picked at once, then show its comparison once read', () => {
        assert.deepEqual(shownStates(arrangement.loads), [
          { phase: 'loaded', pickedId: EARLIER_READING_ID, comparedId: EARLIER_READING_ID, isComparing: false },
          { phase: 'loaded', pickedId: TURNED_READING_ID, comparedId: EARLIER_READING_ID, isComparing: true },
          { phase: 'loaded', pickedId: TURNED_READING_ID, comparedId: TURNED_READING_ID, isComparing: false },
        ]);
      });

      it('should read its comparison with the signal of the screen', () => {
        assert.deepEqual(arrangement.comparisonReads.calls[1]?.arguments, [
          TURNED_READING_ID,
          arrangement.leaving.signal,
        ]);
      });
    });

    describe('When a reading is picked before the comparison of the one picked before it comes', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.pick(TURNED_READING_ID);
        void arrangement.loader.pick(EARLIER_READING_ID);
        await settle();
        await arrangement.comparisonReads.calls[2]?.answer(comparisonWith(EARLIER_READING_ID));
        await arrangement.comparisonReads.calls[1]?.answer(comparisonWith(TURNED_READING_ID));
      });

      it('should show only the comparison of the last pick', () => {
        assert.deepEqual(shownStates(arrangement.loads).at(-1), {
          phase: 'loaded',
          pickedId: EARLIER_READING_ID,
          comparedId: EARLIER_READING_ID,
          isComparing: false,
        });
      });
    });

    describe('When the comparison of the picked reading fails', () => {
      const failure = new ApiError(SERVER_ERROR, 'the store lacks the text of this reading');
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.pick(TURNED_READING_ID);
        await settle();
        await arrangement.comparisonReads.calls[1]?.fail(failure);
      });

      it('should go back to the comparison shown before, and tell the failure apart from a refresh’s', () => {
        assert.deepEqual(
          {
            shown: shownStates(arrangement.loads).at(-1),
            pickFailures: arrangement.pickFailures,
            refreshFailures: arrangement.refreshFailures,
          },
          {
            shown: {
              phase: 'loaded',
              pickedId: EARLIER_READING_ID,
              comparedId: EARLIER_READING_ID,
              isComparing: false,
            },
            pickFailures: [failure],
            refreshFailures: [],
          },
        );
      });
    });

    describe('When the current reading is picked', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.pick(CURRENT_READING_ID);
        await settle();
      });

      it('should change nothing, since the current reading is always shown', () => {
        assert.deepEqual(
          { loads: arrangement.loads.length, comparisonReads: arrangement.comparisonReads.calls.length },
          { loads: 1, comparisonReads: 1 },
        );
      });
    });

    describe('When a reading is picked while a choice is in progress', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.makeCurrent(EARLIER_READING_ID, () => {});
        await settle();
        void arrangement.loader.pick(TURNED_READING_ID);
        await settle();
        await arrangement.choices.calls[0]?.answer();
        await answerFirstReads(arrangement, 1, timelineAfterChoice());
        await arrangement.comparisonReads.calls[1]?.answer(comparisonWith(CURRENT_READING_ID));
      });

      it('should ignore the pick, so that the page read again shows the choice', () => {
        assert.deepEqual(arrangement.loads.at(-1), {
          phase: 'loaded',
          page: samplePageDetails(),
          document: sampleDocumentWithPages(),
          readings: timelineAfterChoice(),
          pickedId: CURRENT_READING_ID,
          comparison: comparisonWith(CURRENT_READING_ID),
          isComparing: false,
        });
      });
    });

    describe('When the screen is left while the comparison is read', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.pick(TURNED_READING_ID);
        await settle();
        arrangement.leaving.abort();
        await arrangement.comparisonReads.calls[1]?.fail(new DOMException('aborted', 'AbortError'));
      });

      it('should show nothing more, and tell no failure', () => {
        assert.deepEqual(
          { loads: arrangement.loads.length, pickFailures: arrangement.pickFailures },
          { loads: 2, pickFailures: [] },
        );
      });
    });
  });

  describe('The makeCurrent() method', () => {
    describe('When an earlier reading made at the page’s rotation is made current', () => {
      let arrangement: Arrangement;
      let outcomes: ReadingChoiceOutcome[];
      let busyBeforeTheReload: boolean[];
      beforeEach(async () => {
        arrangement = arrange();
        outcomes = [];
        await showTimeline(arrangement);
        void arrangement.loader.makeCurrent(EARLIER_READING_ID, (outcome) => outcomes.push(outcome));
        await settle();
        await arrangement.choices.calls[0]?.answer();
        busyBeforeTheReload = [...arrangement.busyChanges];
        await answerFirstReads(arrangement, 1, timelineAfterChoice());
        await arrangement.comparisonReads.calls[1]?.answer(
          sampleComparison({
            current: sampleComparedSide({ readingId: EARLIER_READING_ID }),
            picked: sampleComparedSide({ readingId: CURRENT_READING_ID }),
          }),
        );
      });

      it('should ask the api to make that reading current', () => {
        assert.deepEqual(arrangement.choices.calls[0]?.arguments, [EARLIER_READING_ID]);
      });

      it('should tell that it succeeded', () => {
        assert.deepEqual(outcomes, [{ kind: 'succeeded' }]);
      });

      it('should read the page again and pick the reading it left, so that the owner sees what they left', () => {
        assert.deepEqual(shownStates(arrangement.loads).at(-1), {
          phase: 'loaded',
          pickedId: CURRENT_READING_ID,
          comparedId: CURRENT_READING_ID,
          isComparing: false,
        });
      });

      it('should stay busy until the page shows the choice', () => {
        assert.deepEqual(
          { beforeTheReload: busyBeforeTheReload, after: arrangement.busyChanges },
          { beforeTheReload: [true], after: [true, false] },
        );
      });
    });

    describe('When the api refuses the choice', () => {
      const failure = new ApiError(CONFLICT, 'the page changed while its reading was being chosen');
      let arrangement: Arrangement;
      let outcomes: ReadingChoiceOutcome[];
      beforeEach(async () => {
        arrangement = arrange();
        outcomes = [];
        await showTimeline(arrangement);
        void arrangement.loader.makeCurrent(EARLIER_READING_ID, (outcome) => outcomes.push(outcome));
        await settle();
        await arrangement.choices.calls[0]?.fail(failure);
        await answerFirstReads(arrangement, 1, sampleTimeline());
        await arrangement.comparisonReads.calls[1]?.answer(comparisonWith(EARLIER_READING_ID));
      });

      it('should tell the failure', () => {
        assert.deepEqual(outcomes, [{ kind: 'failed', failure }]);
      });

      it('should read the page again, since it may have changed, and keep the pick', () => {
        assert.deepEqual(shownStates(arrangement.loads).at(-1), {
          phase: 'loaded',
          pickedId: EARLIER_READING_ID,
          comparedId: EARLIER_READING_ID,
          isComparing: false,
        });
      });
    });

    describe('When a reading made at another rotation of the page is asked for', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.makeCurrent(TURNED_READING_ID, () => {});
        await settle();
      });

      it('should ask the api nothing, which would refuse it', () => {
        assert.deepEqual(
          { choices: arrangement.choices.calls.length, busyChanges: arrangement.busyChanges },
          { choices: 0, busyChanges: [] },
        );
      });
    });

    describe('When a second choice comes before the first one ends', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await showTimeline(arrangement);
        void arrangement.loader.makeCurrent(EARLIER_READING_ID, () => {});
        void arrangement.loader.makeCurrent(EARLIER_READING_ID, () => {});
        await settle();
      });

      it('should drop it', () => {
        assert.equal(arrangement.choices.calls.length, 1);
      });
    });
  });
});
