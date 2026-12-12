import { type RefObject, useCallback } from 'react';
import { useTranslation } from 'react-i18next';

import { type FormulaTypesetter, useSanitizedHtml } from '../sanitized-html/use-sanitized-html.ts';
import { localizeHiddenCharacters } from './hidden-characters.ts';

// A reading's illustrations are served under its own id, and a reading never changes: they need no version.
export const useComparedText = (
  sanitizedHtml: string,
  typesetFormulas: FormulaTypesetter,
): RefObject<HTMLDivElement | null> => {
  const { t } = useTranslation();
  const prepare = useCallback((content: DocumentFragment) => localizeHiddenCharacters(t, content), [t]);
  return useSanitizedHtml(sanitizedHtml, prepare, typesetFormulas);
};
