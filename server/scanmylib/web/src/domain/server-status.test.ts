import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { sampleServerStatus } from './server-status.test-support.ts';
import { hasQueueMoved, pageQueueKeyOf, queueKeyOf } from './server-status.ts';

describe('The server status', () => {
  describe('The queueKeyOf() function', () => {
    describe('When no status is known', () => {
      let key: string | null;
      beforeEach(() => {
        key = queueKeyOf(null);
      });

      it('should give none', () => {
        assert.equal(key, null);
      });
    });

    describe('When two statuses differ only by the done count of the queue', () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          queueKeyOf(sampleServerStatus({ queue: { doneCount: 10 } })),
          queueKeyOf(sampleServerStatus({ queue: { doneCount: 11 } })),
        ];
      });

      it('should give each its own key, since a page whose text is ready changes a document', () => {
        assert.notEqual(keys[0], keys[1]);
      });
    });

    describe('When two statuses differ only by the re-read requests', () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          queueKeyOf(sampleServerStatus({ queue: { rereadWaitingCount: 4, rereadReadingCount: 1 } })),
          queueKeyOf(sampleServerStatus({ queue: { rereadWaitingCount: 3, rereadReadingCount: 1 } })),
          queueKeyOf(
            sampleServerStatus({ queue: { rereadWaitingCount: 3, rereadReadingCount: 0, rereadFailedCount: 1 } }),
          ),
        ];
      });

      it('should give each its own key, since a re-read changes a book that keeps the status of its pages', () => {
        assert.equal(new Set(keys).size, keys.length);
      });
    });

    describe("When two statuses differ only by the books' re-reads that run and that are paused", () => {
      const lastPageBeingRead = { rereadWaitingCount: 0, rereadReadingCount: 1 };
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          queueKeyOf(
            sampleServerStatus({
              queue: { ...lastPageBeingRead, documentRereadRunningCount: 1, documentRereadPausedCount: 0 },
            }),
          ),
          queueKeyOf(
            sampleServerStatus({
              queue: { ...lastPageBeingRead, documentRereadRunningCount: 0, documentRereadPausedCount: 1 },
            }),
          ),
          queueKeyOf(
            sampleServerStatus({
              queue: { ...lastPageBeingRead, documentRereadRunningCount: 0, documentRereadPausedCount: 0 },
            }),
          ),
        ];
      });

      it('should give each its own key, since a pause, a resume or a cancel changes the card of the book', () => {
        assert.equal(new Set(keys).size, keys.length);
      });
    });

    describe('When two statuses differ only by the state of the engine', () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          queueKeyOf(sampleServerStatus({ engine: { state: 'idle' } })),
          queueKeyOf(sampleServerStatus({ engine: { state: 'ready' } })),
        ];
      });

      it('should give them the same key, since no document changed', () => {
        assert.equal(keys[0], keys[1]);
      });
    });
  });

  describe('The pageQueueKeyOf() function', () => {
    describe('When two statuses differ only by the done count of the queue', () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          pageQueueKeyOf(sampleServerStatus({ queue: { doneCount: 10 } })),
          pageQueueKeyOf(sampleServerStatus({ queue: { doneCount: 11 } })),
        ];
      });

      it('should give each its own key, since a page whose text is ready changes the counts of its document', () => {
        assert.notEqual(keys[0], keys[1]);
      });
    });

    describe('When two statuses differ only by the re-read requests', () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          pageQueueKeyOf(sampleServerStatus({ queue: { rereadWaitingCount: 4, rereadReadingCount: 1 } })),
          pageQueueKeyOf(
            sampleServerStatus({ queue: { rereadWaitingCount: 3, rereadReadingCount: 0, rereadFailedCount: 2 } }),
          ),
        ];
      });

      it('should give them the same key, since a re-read leaves the status of each page as it is', () => {
        assert.equal(keys[0], keys[1]);
      });
    });

    describe("When two statuses differ only by the books' re-reads that run and that are paused", () => {
      let keys: (string | null)[];
      beforeEach(() => {
        keys = [
          pageQueueKeyOf(
            sampleServerStatus({ queue: { documentRereadRunningCount: 1, documentRereadPausedCount: 0 } }),
          ),
          pageQueueKeyOf(
            sampleServerStatus({ queue: { documentRereadRunningCount: 0, documentRereadPausedCount: 1 } }),
          ),
        ];
      });

      it('should give them the same key, since a pause changes no document of the library', () => {
        assert.equal(keys[0], keys[1]);
      });
    });
  });

  describe('The hasQueueMoved() function', () => {
    const situations: {
      situation: string;
      previousKey: string | null;
      key: string;
      rule: string;
      expected: boolean;
    }[] = [
      {
        situation: 'When the first status comes',
        previousKey: null,
        key: '0/0/7/0',
        rule: 'should not count it as a move, since the list was just loaded',
        expected: false,
      },
      {
        situation: 'When the queue is as it was',
        previousKey: '0/0/7/0',
        key: '0/0/7/0',
        rule: 'should not count it as a move',
        expected: false,
      },
      {
        situation: 'When the queue changed',
        previousKey: '0/1/7/0',
        key: '0/0/8/0',
        rule: 'should count it as a move, so that the library loads again',
        expected: true,
      },
    ];

    for (const { situation, previousKey, key, rule, expected } of situations) {
      describe(situation, () => {
        let hasMoved: boolean;
        beforeEach(() => {
          hasMoved = hasQueueMoved(previousKey, key);
        });

        it(rule, () => {
          assert.equal(hasMoved, expected);
        });
      });
    }
  });
});
