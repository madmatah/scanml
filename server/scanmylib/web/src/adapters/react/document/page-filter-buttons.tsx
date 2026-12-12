import type { FC } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocumentReadings, PageFilter } from '../../../domain/reading-engines.ts';
import { pageFilterButtons } from './readings-text.ts';

export interface PageFilterButtonsProps {
  readonly readings: DocumentReadings;
  readonly keptPageCount: number;
  readonly pageFilter: PageFilter;
  readonly onPageFilterChange: (pageFilter: PageFilter) => void;
}

export const PageFilterButtons: FC<PageFilterButtonsProps> = ({
  readings,
  keptPageCount,
  pageFilter,
  onPageFilterChange,
}) => {
  const { t } = useTranslation();
  const buttons = pageFilterButtons(t, readings, keptPageCount);
  if (buttons.length === 0) return null;
  return (
    <fieldset className="toggle-group" aria-label={t('Show', { context: 'pages' })}>
      {buttons.map(({ filter, label, isAvailable }) => (
        <button
          key={filter}
          type="button"
          className="toggle-button"
          aria-pressed={filter === pageFilter}
          aria-disabled={isAvailable ? undefined : 'true'}
          onClick={() => {
            if (isAvailable) onPageFilterChange(filter);
          }}
        >
          {label}
        </button>
      ))}
    </fieldset>
  );
};
