import type { TFunction } from 'i18next';

export interface HintElement {
  getAttribute(qualifiedName: string): string | null;
  textContent: string | null;
}

export interface HintContent {
  querySelectorAll(selectors: string): Iterable<HintElement>;
}

const COUNT = /^\d+$/;

// The api writes the end of a shortened run of changes in English, and gives its count as an attribute; a hint whose
// count cannot be read keeps the api's text.
export const localizeHiddenCharacters = (t: TFunction, content: HintContent): void => {
  for (const hint of content.querySelectorAll('span.hidden-characters')) {
    const count = hint.getAttribute('data-count');
    if (count === null || !COUNT.test(count)) continue;
    hint.textContent = t('… and {{count, number}} more character', {
      count: Number(count),
      defaultValue_one: '… and {{count, number}} more character',
      defaultValue_other: '… and {{count, number}} more characters',
    });
  }
};
