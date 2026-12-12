// French is written only in the French catalog, so these tests compare with its entries instead of quoting it.
import assert from 'node:assert/strict';
import { before, beforeEach, describe, it } from 'node:test';

import frenchCatalog from '../../../../locales/fr.json' with { type: 'json' };
import { CATALOGS } from '../../i18next/catalogs.ts';
import { createLocalizationFor } from '../../i18next/localization.test-support.ts';
import type { Localization } from '../../i18next/localization.ts';
import { type HintContent, type HintElement, localizeHiddenCharacters } from './hidden-characters.ts';

const NARROW_NO_BREAK_SPACE = '\u202f';

const buildHint = (count: string | null, text: string): HintElement => {
  return { textContent: text, getAttribute: (name) => (name === 'data-count' ? count : null) };
};

const buildContent = (hints: readonly HintElement[]): HintContent => {
  return {
    querySelectorAll: (selectors) => (selectors === 'span.hidden-characters' ? hints : []),
  };
};

describe('The hidden characters', () => {
  let english: Localization;
  let french: Localization;
  before(async () => {
    english = await createLocalizationFor(['en-US'], CATALOGS);
    french = await createLocalizationFor(['fr-FR'], CATALOGS);
  });

  describe('The localizeHiddenCharacters() function', () => {
    describe('When the UI is in English', () => {
      let texts: (string | null)[];
      beforeEach(() => {
        const hints = [buildHint('1180', '… and 1180 more characters'), buildHint('1', '… and 1 more characters')];
        localizeHiddenCharacters(english.i18next.t, buildContent(hints));
        texts = hints.map((hint) => hint.textContent);
      });

      it('should write the count with the UI’s digits, and one character in the singular', () => {
        assert.deepEqual(texts, ['… and 1,180 more characters', '… and 1 more character']);
      });
    });

    describe('When the UI is in French', () => {
      let text: string | null;
      beforeEach(() => {
        const hint = buildHint('1180', '… and 1180 more characters');
        localizeHiddenCharacters(french.i18next.t, buildContent([hint]));
        text = hint.textContent;
      });

      it('should translate the hint from its count', () => {
        assert.equal(
          text,
          frenchCatalog['… and {{count, number}} more character_other'].replace(
            '{{count, number}}',
            `1${NARROW_NO_BREAK_SPACE}180`,
          ),
        );
      });
    });

    describe('When the count of a hint cannot be read', () => {
      let texts: (string | null)[];
      beforeEach(() => {
        const hints = [buildHint(null, '… and 12 more characters'), buildHint('12abc', '… and 12 more characters')];
        localizeHiddenCharacters(french.i18next.t, buildContent(hints));
        texts = hints.map((hint) => hint.textContent);
      });

      it('should keep the text the api wrote', () => {
        assert.deepEqual(texts, ['… and 12 more characters', '… and 12 more characters']);
      });
    });
  });
});
