import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { sampleDocumentReadings } from '../domain/reading-engines.test-support.ts';
import type { DocumentReadings } from '../domain/reading-engines.ts';
import { sampleServerStatus } from '../domain/server-status.test-support.ts';
import type { ServerStatus } from '../domain/server-status.ts';
import { NetworkError } from './api-errors.ts';
import { watchEngineReachability } from './engine-reachability.ts';
import {
  createFakePageVisibility,
  createFakeStatusSource,
  type FakeStatusSource,
  settle,
} from './engine-status.test-support.ts';
import { createEngineStatus, type EngineStatus, type EngineStatusState } from './engine-status.ts';
import { createFakeScheduler, type FakeScheduler } from './scheduler.test-support.ts';

const ENGINE_REACHABLE = sampleServerStatus({ engine: { isReachable: true } });
const ENGINE_UNREACHABLE = sampleServerStatus({ engine: { isReachable: false, state: null } });
const ENGINE_STILL_REACHABLE = sampleServerStatus({ engine: { isReachable: true } });
const QUEUE_MOVED = sampleServerStatus({ engine: { isReachable: true }, queue: { doneCount: 1201 } });
const NOTHING_KNOWN: EngineStatusState = { connection: 'unknown', status: null };
const KNOWN_REACHABLE: EngineStatusState = { connection: 'online', status: ENGINE_REACHABLE };
const READ_WITH_ENGINE_REACHABLE = sampleDocumentReadings();
const READ_WITH_ENGINE_UNREACHABLE = sampleDocumentReadings({ currentEngine: null, stalePageCount: null });

interface Arrangement {
  readonly source: FakeStatusSource;
  readonly scheduler: FakeScheduler;
  readonly engineStatus: EngineStatus;
  readonly changes: (ServerStatus | null)[];
  shownReadings: DocumentReadings | null;
}

const arrange = (): Arrangement => {
  const source = createFakeStatusSource();
  const scheduler = createFakeScheduler();
  const engineStatus = createEngineStatus(source, createFakePageVisibility(true), scheduler);
  return { source, scheduler, engineStatus, changes: [], shownReadings: READ_WITH_ENGINE_REACHABLE };
};

const recordChanges = (arrangement: Arrangement): (() => void) => {
  return () => {
    arrangement.changes.push(arrangement.engineStatus.getSnapshot().status);
  };
};

const watch = (arrangement: Arrangement, from: EngineStatusState): (() => void) => {
  return watchEngineReachability(arrangement.engineStatus, recordChanges(arrangement), {
    from,
    shownReadings: () => arrangement.shownReadings,
  });
};

const answerFirstPoll = async (arrangement: Arrangement, status: ServerStatus): Promise<void> => {
  arrangement.engineStatus.start();
  arrangement.source.answer(status);
  await settle();
};

const answerNextPoll = async (arrangement: Arrangement, status: ServerStatus): Promise<void> => {
  arrangement.scheduler.runPending();
  arrangement.source.answer(status);
  await settle();
};

const failNextPoll = async (arrangement: Arrangement): Promise<void> => {
  arrangement.scheduler.runPending();
  arrangement.source.fail(new NetworkError());
  await settle();
};

describe('The engine reachability', () => {
  describe('The watchEngineReachability() function', () => {
    describe('When the watch starts from no known status, on a book read while the engine could not be reached', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        arrangement.shownReadings = READ_WITH_ENGINE_UNREACHABLE;
        watch(arrangement, NOTHING_KNOWN);
        await answerFirstPoll(arrangement, ENGINE_UNREACHABLE);
      });

      it('should not count the first status as a change, since the screen has just loaded', () => {
        assert.deepEqual(arrangement.changes, []);
      });

      describe('When the engine can then be reached', () => {
        beforeEach(async () => {
          await answerNextPoll(arrangement, ENGINE_REACHABLE);
        });

        it('should count it as a change, so that the screen loads again', () => {
          assert.deepEqual(arrangement.changes, [ENGINE_REACHABLE]);
        });

        describe('When the engine then stops', () => {
          beforeEach(async () => {
            await answerNextPoll(arrangement, ENGINE_UNREACHABLE);
          });

          it('should count that change too', () => {
            assert.deepEqual(arrangement.changes, [ENGINE_REACHABLE, ENGINE_UNREACHABLE]);
          });
        });
      });
    });

    describe('When the watch starts from no known status, on a book read while the engine could be reached', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        watch(arrangement, NOTHING_KNOWN);
        await answerFirstPoll(arrangement, ENGINE_UNREACHABLE);
      });

      it('should count a first status that finds the engine stopped as a change, since the book was read before', () => {
        assert.deepEqual(arrangement.changes, [ENGINE_UNREACHABLE]);
      });
    });

    describe('When the first status comes before the book loads', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        arrangement.shownReadings = null;
        watch(arrangement, NOTHING_KNOWN);
        await answerFirstPoll(arrangement, ENGINE_REACHABLE);
      });

      it('should count no change, since there is no book to load again yet', () => {
        assert.deepEqual(arrangement.changes, []);
      });

      describe('When the book then loads, read while the engine could not be reached, and the next status finds it reachable', () => {
        beforeEach(async () => {
          arrangement.shownReadings = READ_WITH_ENGINE_UNREACHABLE;
          await answerNextPoll(arrangement, ENGINE_STILL_REACHABLE);
        });

        it('should count it as a change, since the book was read while the engine was away', () => {
          assert.deepEqual(arrangement.changes, [ENGINE_STILL_REACHABLE]);
        });
      });
    });

    describe('When the watch starts while the api cannot be reached', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        await answerFirstPoll(arrangement, ENGINE_REACHABLE);
        await failNextPoll(arrangement);
        arrangement.shownReadings = null;
        watch(arrangement, arrangement.engineStatus.getSnapshot());
        await answerNextPoll(arrangement, ENGINE_REACHABLE);
      });

      it('should count the api answering again as a change, so that a book that could not load loads now', () => {
        assert.deepEqual(arrangement.changes, [ENGINE_REACHABLE]);
      });
    });

    describe('When the queue moves while the engine stays reachable', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        watch(arrangement, KNOWN_REACHABLE);
        await answerFirstPoll(arrangement, QUEUE_MOVED);
      });

      it('should count no change, since the queue has a watch of its own', () => {
        assert.deepEqual(arrangement.changes, []);
      });
    });

    describe('When the watch starts from the status known when the screen opens', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        watch(arrangement, KNOWN_REACHABLE);
        await answerFirstPoll(arrangement, ENGINE_UNREACHABLE);
      });

      it('should count the first status that differs as a change, so that an engine stopped meanwhile is not missed', () => {
        assert.deepEqual(arrangement.changes, [ENGINE_UNREACHABLE]);
      });
    });

    describe('When the status known when the screen opens finds the engine reachable, on a book read while it could not be reached', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        arrangement.shownReadings = READ_WITH_ENGINE_UNREACHABLE;
        watch(arrangement, KNOWN_REACHABLE);
        await answerFirstPoll(arrangement, ENGINE_STILL_REACHABLE);
      });

      it('should count the next status as a change, since the engine came back after the book was read', () => {
        assert.deepEqual(arrangement.changes, [ENGINE_STILL_REACHABLE]);
      });

      describe('When the book loads again still without the current engine, and the engine stays reachable', () => {
        beforeEach(async () => {
          await answerNextPoll(arrangement, QUEUE_MOVED);
        });

        it('should count no further change, so that a book whose engine the api cannot name does not load at each status', () => {
          assert.deepEqual(arrangement.changes, [ENGINE_STILL_REACHABLE]);
        });
      });
    });

    describe('When the api itself cannot be reached', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        watch(arrangement, KNOWN_REACHABLE);
        await answerFirstPoll(arrangement, ENGINE_REACHABLE);
        await failNextPoll(arrangement);
      });

      it('should count no change, since the status kept says nothing new of the engine', () => {
        assert.deepEqual(arrangement.changes, []);
      });

      describe('When the api answers again, with the engine still reachable', () => {
        beforeEach(async () => {
          await answerNextPoll(arrangement, ENGINE_REACHABLE);
        });

        it('should count it as a change, since a deploy may have replaced the engine meanwhile', () => {
          assert.deepEqual(arrangement.changes, [ENGINE_REACHABLE]);
        });

        describe('When the queue then moves while the engine stays reachable', () => {
          beforeEach(async () => {
            await answerNextPoll(arrangement, QUEUE_MOVED);
          });

          it('should count no further change, since the screen has loaded again since the api answered', () => {
            assert.deepEqual(arrangement.changes, [ENGINE_REACHABLE]);
          });
        });
      });
    });

    describe('When the watch has stopped', () => {
      let arrangement: Arrangement;
      beforeEach(async () => {
        arrangement = arrange();
        const stopWatching = watch(arrangement, KNOWN_REACHABLE);
        stopWatching();
        await answerFirstPoll(arrangement, ENGINE_UNREACHABLE);
      });

      it('should count no change, so that a screen left loads nothing', () => {
        assert.deepEqual(arrangement.changes, []);
      });
    });
  });
});
