import type { FC } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocumentReadings } from '../../../domain/reading-engines.ts';
import { Icon } from '../shell/icon.tsx';
import { readingLines, readingsNotice } from './readings-text.ts';

export interface ReadingsCardProps {
  readonly readings: DocumentReadings;
}

export const ReadingsCard: FC<ReadingsCardProps> = ({ readings }) => {
  const { t } = useTranslation();
  const notice = readingsNotice(t, readings);
  return (
    <section className="card" aria-labelledby="readings-title">
      <h2 id="readings-title" className="card-title">
        {t('Readings')}
      </h2>
      {/* biome-ignore lint/a11y/noRedundantRoles: Safari drops the role of a list drawn without its markers. */}
      <ul className="readings-list" role="list">
        {readingLines(t, readings).map(({ key, label, tag, pageCountText }) => (
          <li key={key} className={tag?.tone === 'current' ? 'reading-line is-current' : 'reading-line'}>
            <span className="reading-engine">
              {label}
              {tag !== null && (
                <>
                  {' '}
                  <span className={`reading-tag reading-tag-${tag.tone}`}>{tag.text}</span>
                </>
              )}
            </span>
            <span className="reading-count">{pageCountText}</span>
          </li>
        ))}
      </ul>
      {notice !== null && (
        <div className="notice readings-notice">
          <Icon name="alert" />
          <p>{notice}</p>
        </div>
      )}
    </section>
  );
};
