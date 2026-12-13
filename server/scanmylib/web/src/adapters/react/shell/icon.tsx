import type { FC } from 'react';

// Line icons, 24 pixels square, stroked in the color of their text (.icon in app.css). They are decorative: the text
// beside them, or the label of their control, carries the meaning.
const ICON_PATHS = {
  alert: 'M12 3.5 21.5 20h-19zM12 10v4.5M12 17.25h.01',
  archive: 'M3 4h18v4H3zM5 8v12h14V8M10 12h4',
  'arrow-right': 'M5 12h14M13 6l6 6-6 6',
  book: 'M3.5 5.5c2.9-1.2 5.8-1.2 8.5.6 2.7-1.8 5.6-1.8 8.5-.6v13.4c-2.9-1.1-5.8-1.1-8.5.6-2.7-1.7-5.6-1.7-8.5-.6zM12 6.1v13.4',
  camera:
    'M4 8h3l1.8-2.8h6.4L17 8h3a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1zM12 17.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z',
  check: 'M5 12.5 9.5 17 19 7',
  'chevron-left': 'M15 18l-6-6 6-6',
  'chevron-right': 'M9 18l6-6-6-6',
  columns: 'M4 4h6.5v16H4zM13.5 4H20v16h-6.5z',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  download: 'M12 3.5v12M7 10.5l5 5 5-5M5 20.5h14',
  edit: 'M4 20h4L19.5 8.5l-4-4L4 16zM13.5 6.5l4 4',
  expand: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5',
  external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
  eye: 'M2.5 12S6 5 12 5s9.5 7 9.5 7-3.5 7-9.5 7-9.5-7-9.5-7zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  'eye-off': 'M2.5 12S6 5 12 5s9.5 7 9.5 7-3.5 7-9.5 7-9.5-7-9.5-7zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM4 4l16 16',
  grid: 'M4 4h6.5v6.5H4zM13.5 4H20v6.5h-6.5zM4 13.5h6.5V20H4zM13.5 13.5H20V20h-6.5z',
  grip: 'M9 5.5h.01M15 5.5h.01M9 12h.01M15 12h.01M9 18.5h.01M15 18.5h.01',
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  move: 'M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3',
  pause: 'M9 5v14M15 5v14',
  phone: 'M7.5 2.5h9a1 1 0 0 1 1 1v17a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1v-17a1 1 0 0 1 1-1zM11 18h2',
  pin: 'M12 17v5M8 3h8l-1 6 3 4H6l3-4z',
  play: 'M7 5l12 7-12 7z',
  plus: 'M12 5v14M5 12h14',
  refresh: 'M20 11a8 8 0 0 0-14.9-3.9M4 4v4h4M4 13a8 8 0 0 0 14.9 3.9M20 20v-4h-4',
  reorder: 'M7 20V4M3 8l4-4 4 4M17 4v16M13 16l4 4 4-4',
  'rotate-left': 'M5.5 9.25A7.5 7.5 0 1 0 12 5.5M15 2.5l-3 3 3 3',
  'rotate-right': 'M18.5 9.25A7.5 7.5 0 1 1 12 5.5M9 2.5l3 3-3 3',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4',
  'sign-out': 'M9 20H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h3M16 17l5-5-5-5M21 12H9',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  undo: 'M9 14 4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11',
  upload: 'M12 15.5v-12M7 8.5l5-5 5 5M5 20.5h14',
  x: 'M6 6l12 12M18 6 6 18',
} as const;

export type IconName = keyof typeof ICON_PATHS;

export const Icon: FC<{ readonly name: IconName }> = ({ name }) => {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d={ICON_PATHS[name]} />
    </svg>
  );
};
