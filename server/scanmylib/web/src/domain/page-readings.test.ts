import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import {
  CURRENT_READING_ID,
  EARLIER_READING_ID,
  sampleComparedSide,
  sampleComparison,
  sampleRecordedReading,
  sampleTimeline,
  TURNED_READING_ID,
} from './page-readings.test-support.ts';
import {
  type ChoiceRefusal,
  canBeMadeCurrent,
  choiceRefusalOf,
  defaultPickOf,
  keptPickOf,
  type LengthChange,
  type LengthLineName,
  lengthChangeOf,
  lengthLineNameOf,
  type ReadingDay,
  type ReadingNote,
  type RecordedReading,
  readingDayOf,
  readingNoteOf,
} from './page-readings.ts';
import { sampleEngine } from './reading-engines.test-support.ts';

const NOW = new Date('2026-12-12T15:00:00+00:00');
const OLDER_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.6', pipelineVersion: 'v1.6' });
const CURRENT_ENGINE = sampleEngine({ name: 'paddleocr-vl', model: 'PaddleOCR-VL-1.8', pipelineVersion: 'v1.8' });
const OTHER_FAMILY_ENGINE = sampleEngine({ name: 'example-engine', model: 'ExampleOCR-2', pipelineVersion: '1' });
const UNNAMED_ENGINE = sampleEngine({ name: null, model: null, pipelineVersion: null });

describe('The readings of a page', () => {
  describe('The defaultPickOf() function', () => {
    describe('When the page has earlier readings', () => {
      let pickedId: string | null;
      beforeEach(() => {
        pickedId = defaultPickOf(sampleTimeline());
      });

      it('should pick the newest reading that is not current, the one the last re-read replaced', () => {
        assert.equal(pickedId, EARLIER_READING_ID);
      });
    });

    describe('When the page has a single reading', () => {
      let pickedId: string | null;
      beforeEach(() => {
        pickedId = defaultPickOf([sampleRecordedReading()]);
      });

      it('should pick none, since the current reading is shown beside it anyway', () => {
        assert.equal(pickedId, null);
      });
    });
  });

  describe('The canBeMadeCurrent() function', () => {
    const rows: { situation: string; reading: RecordedReading; rule: string; expected: boolean }[] = [
      {
        situation: 'When an earlier reading was made at the page’s rotation',
        reading: sampleRecordedReading({ isCurrent: false, settings: null, isImported: true }),
        rule: 'should let it become current, whatever is known of its settings',
        expected: true,
      },
      {
        situation: 'When an earlier reading was made before a turn of the page',
        reading: sampleRecordedReading({ isCurrent: false, rotation: 90, matchesPageRotation: false }),
        rule: 'should refuse it, as the api does',
        expected: false,
      },
      {
        situation: 'When the reading is already current',
        reading: sampleRecordedReading(),
        rule: 'should refuse it, since nothing would change',
        expected: false,
      },
    ];

    for (const { situation, reading, rule, expected } of rows) {
      describe(situation, () => {
        let isAllowed: boolean;
        beforeEach(() => {
          isAllowed = canBeMadeCurrent(reading);
        });

        it(rule, () => {
          assert.equal(isAllowed, expected);
        });
      });
    }
  });

  describe('The choiceRefusalOf() function', () => {
    const rows: { situation: string; reading: RecordedReading; rule: string; expected: ChoiceRefusal | null }[] = [
      {
        situation: 'When an earlier reading was made at the page’s rotation',
        reading: sampleRecordedReading({ isCurrent: false, settings: null, isImported: true }),
        rule: 'should refuse nothing, so that the action shows',
        expected: null,
      },
      {
        situation: 'When an earlier reading was made before a turn of the page',
        reading: sampleRecordedReading({ isCurrent: false, rotation: 90, matchesPageRotation: false }),
        rule: 'should give its rotation as the reason, in place of an action that the api would refuse',
        expected: { kind: 'other-rotation', rotation: 90 },
      },
      {
        situation: 'When the rotation of the earlier reading is unknown',
        reading: sampleRecordedReading({ isCurrent: false, rotation: null, matchesPageRotation: false }),
        rule: 'should say that its rotation is unknown',
        expected: { kind: 'other-rotation', rotation: null },
      },
      {
        situation: 'When the reading is already current',
        reading: sampleRecordedReading({ matchesPageRotation: false }),
        rule: 'should refuse nothing, since the current reading offers no action',
        expected: null,
      },
    ];

    for (const { situation, reading, rule, expected } of rows) {
      describe(situation, () => {
        let refusal: ChoiceRefusal | null;
        beforeEach(() => {
          refusal = choiceRefusalOf(reading);
        });

        it(rule, () => {
          assert.deepEqual(refusal, expected);
        });
      });
    }
  });

  describe('The keptPickOf() function', () => {
    const rows: { situation: string; pickedId: string | null; rule: string; expected: string | null }[] = [
      {
        situation: 'When the pick is still an earlier reading',
        pickedId: TURNED_READING_ID,
        rule: 'should keep it',
        expected: TURNED_READING_ID,
      },
      {
        situation: 'When the pick became the current reading',
        pickedId: CURRENT_READING_ID,
        rule: 'should go back to the default pick',
        expected: EARLIER_READING_ID,
      },
      {
        situation: 'When the pick is no longer listed',
        pickedId: '00000000-0000-4000-8000-000000000000',
        rule: 'should go back to the default pick',
        expected: EARLIER_READING_ID,
      },
      {
        situation: 'When nothing was picked',
        pickedId: null,
        rule: 'should take the default pick',
        expected: EARLIER_READING_ID,
      },
    ];

    for (const { situation, pickedId, rule, expected } of rows) {
      describe(situation, () => {
        let keptId: string | null;
        beforeEach(() => {
          keptId = keptPickOf(sampleTimeline(), pickedId);
        });

        it(rule, () => {
          assert.equal(keptId, expected);
        });
      });
    }
  });

  describe('The readingNoteOf() function', () => {
    const rows: { situation: string; reading: RecordedReading; rule: string; expected: ReadingNote }[] = [
      {
        situation: 'When the reading is current',
        reading: sampleRecordedReading({ settings: null }),
        rule: 'should say it is current, whatever else is known of it',
        expected: { kind: 'current' },
      },
      {
        situation: 'When the reading was made before a turn of the page',
        reading: sampleRecordedReading({
          isCurrent: false,
          rotation: 90,
          matchesPageRotation: false,
          isImported: true,
        }),
        rule: 'should give its rotation, the reason it cannot be restored, before its import',
        expected: { kind: 'other-rotation', rotation: 90 },
      },
      {
        situation: 'When the rotation of the reading is unknown',
        reading: sampleRecordedReading({ isCurrent: false, rotation: null, matchesPageRotation: false }),
        rule: 'should say that its rotation is unknown',
        expected: { kind: 'other-rotation', rotation: null },
      },
      {
        situation: 'When the reading was imported',
        reading: sampleRecordedReading({ isCurrent: false, settings: null, isImported: true }),
        rule: 'should say it was imported',
        expected: { kind: 'imported' },
      },
      {
        situation: 'When the reading was made before the settings were recorded',
        reading: sampleRecordedReading({ isCurrent: false, settings: null }),
        rule: 'should say that its settings are unknown',
        expected: { kind: 'settings-unknown' },
      },
      {
        situation: 'When the reading recorded its settings at the page’s rotation',
        reading: sampleRecordedReading({ isCurrent: false }),
        rule: 'should say nothing',
        expected: { kind: 'none' },
      },
    ];

    for (const { situation, reading, rule, expected } of rows) {
      describe(situation, () => {
        let note: ReadingNote;
        beforeEach(() => {
          note = readingNoteOf(reading);
        });

        it(rule, () => {
          assert.deepEqual(note, expected);
        });
      });
    }
  });

  describe('The readingDayOf() function', () => {
    const rows: { situation: string; createdAt: string; rule: string; expected: ReadingDay }[] = [
      {
        situation: 'When the reading was made today',
        createdAt: '2026-12-12T12:00:00+00:00',
        rule: 'should be today',
        expected: { kind: 'today' },
      },
      {
        situation: 'When the reading was made earlier this year',
        createdAt: '2026-10-12T12:00:00+00:00',
        rule: 'should be its day, without the year',
        expected: { kind: 'day', date: new Date('2026-10-12T12:00:00+00:00'), isThisYear: true },
      },
      {
        situation: 'When the reading was made on the same day of another year',
        createdAt: '2025-12-12T12:00:00+00:00',
        rule: 'should be its day, with its year',
        expected: { kind: 'day', date: new Date('2025-12-12T12:00:00+00:00'), isThisYear: false },
      },
      {
        situation: 'When the moment of the reading cannot be read',
        createdAt: 'yesterday',
        rule: 'should be unknown',
        expected: { kind: 'unknown' },
      },
    ];

    for (const { situation, createdAt, rule, expected } of rows) {
      describe(situation, () => {
        let day: ReadingDay;
        beforeEach(() => {
          day = readingDayOf(createdAt, NOW);
        });

        it(rule, () => {
          assert.deepEqual(day, expected);
        });
      });
    }
  });

  describe('The lengthChangeOf() function', () => {
    const rows: { situation: string; current: number; picked: number; rule: string; expected: LengthChange | null }[] =
      [
        {
          situation: 'When the picked reading is longer',
          current: 1000,
          picked: 1610,
          rule: 'should give how much longer, to the percent',
          expected: { kind: 'longer', percent: 61 },
        },
        {
          situation: 'When the picked reading is shorter',
          current: 1000,
          picked: 754,
          rule: 'should give how much shorter, to the percent',
          expected: { kind: 'shorter', percent: 25 },
        },
        {
          situation: 'When the two readings differ by less than half a percent',
          current: 1000,
          picked: 1004,
          rule: 'should say they are the same length',
          expected: { kind: 'same' },
        },
        {
          situation: 'When the current text is empty',
          current: 0,
          picked: 120,
          rule: 'should give nothing, since there is nothing to measure against',
          expected: null,
        },
      ];

    for (const { situation, current, picked, rule, expected } of rows) {
      describe(situation, () => {
        let change: LengthChange | null;
        beforeEach(() => {
          change = lengthChangeOf(
            sampleComparison({
              current: sampleComparedSide({ characterCount: current }),
              picked: sampleComparedSide({ readingId: EARLIER_READING_ID, characterCount: picked }),
            }),
          );
        });

        it(rule, () => {
          assert.deepEqual(change, expected);
        });
      });
    }
  });

  describe('The lengthLineNameOf() function', () => {
    const rows: {
      situation: string;
      picked: RecordedReading;
      current: RecordedReading;
      rule: string;
      expected: LengthLineName;
    }[] = [
      {
        situation: 'When the picked reading is another version of the current engine’s family',
        picked: sampleRecordedReading({ isCurrent: false, engine: OLDER_ENGINE }),
        current: sampleRecordedReading({ engine: CURRENT_ENGINE }),
        rule: 'should name it by its version alone',
        expected: { kind: 'engine', name: '1.6' },
      },
      {
        situation: 'When the picked reading is of another engine',
        picked: sampleRecordedReading({ isCurrent: false, engine: OTHER_FAMILY_ENGINE }),
        current: sampleRecordedReading({ engine: CURRENT_ENGINE }),
        rule: 'should name it by its engine’s name',
        expected: { kind: 'engine', name: 'ExampleOCR 2' },
      },
      {
        situation: 'When both readings share their engine’s name',
        picked: sampleRecordedReading({ isCurrent: false, engine: CURRENT_ENGINE }),
        current: sampleRecordedReading({ engine: CURRENT_ENGINE }),
        rule: 'should name it by its day',
        expected: { kind: 'day' },
      },
      {
        situation: 'When the picked reading names no engine',
        picked: sampleRecordedReading({ isCurrent: false, engine: UNNAMED_ENGINE }),
        current: sampleRecordedReading({ engine: CURRENT_ENGINE }),
        rule: 'should name it by its day',
        expected: { kind: 'day' },
      },
    ];

    for (const { situation, picked, current, rule, expected } of rows) {
      describe(situation, () => {
        let name: LengthLineName;
        beforeEach(() => {
          name = lengthLineNameOf(picked, current, CURRENT_ENGINE);
        });

        it(rule, () => {
          assert.deepEqual(name, expected);
        });
      });
    }
  });
});
