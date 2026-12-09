import type { FC } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocumentReadings, PageFilter } from '../../../domain/reading-engines.ts';
import { pageFilterButtons } from './readings-text.ts';

export interface PageFilterButtonsProps {
  readonly readings: DocumentReadings;
  readonly pageFilter: PageFilter;
  readonly onPageFilterChange: (pageFilter: PageFilter) => void;
}

export const PageFilterButtons: FC<PageFilterButtonsProps> = ({ readings, pageFilter, onPageFilterChange }) => {
  const { t } = useTranslation();
  const buttons = pageFilterButtons(t, readings);
  if (buttons.length === 0) return null;
  return (
    <fieldset className="toggle-group" aria-label={t('Show', { context: 'pages' })}>
      {buttons.map(({ filter, label }) => (
        <button
          key={filter}
          type="button"
          className="toggle-button"
          aria-pressed={filter === pageFilter}
          onClick={() => onPageFilterChange(filter)}
        >
          {label}
        </button>
      ))}
    </fieldset>
  );
};
