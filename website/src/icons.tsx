import type { ReactNode } from 'react';

const paths = {
  terminal: <><path d="m5 6 6 6-6 6M13 18h6" /></>,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M4.9 4.9l1.5 1.5m11.2 11.2 1.5 1.5M2 12h2m16 0h2M4.9 19.1l1.5-1.5M17.6 6.4l1.5-1.5" /></>,
  moon: <path d="M20.9 13.35a9 9 0 0 1-10.25-10.25A9 9 0 1 0 20.9 13.35Z" />,
  github: <path fill="currentColor" stroke="none" d="M12 .9a11.1 11.1 0 0 0-3.5 21.63c.55.1.75-.24.75-.53v-2.07c-3.08.67-3.73-1.31-3.73-1.31-.5-1.29-1.23-1.62-1.23-1.62-1.01-.69.08-.67.08-.67 1.11.08 1.69 1.14 1.69 1.14.99 1.69 2.59 1.2 3.22.92.1-.71.39-1.2.7-1.48-2.46-.28-5.05-1.23-5.05-5.48 0-1.21.43-2.2 1.14-2.98-.11-.28-.5-1.41.11-2.94 0 0 .93-.3 3.05 1.14a10.6 10.6 0 0 1 5.55 0c2.12-1.44 3.05-1.14 3.05-1.14.61 1.53.22 2.66.11 2.94a4.28 4.28 0 0 1 1.14 2.98c0 4.26-2.59 5.19-5.06 5.47.4.34.75 1.02.75 2.06V22c0 .3.2.63.77.52A11.1 11.1 0 0 0 12 .9Z" />,
  replay: <><path d="M4 11a8 8 0 1 1 1.5 5M4 5v6h6" /></>,
  copy: <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" /></>,
  check: <path d="m5 12 4 4L19 6" />,
  diagnostic: <path d="M2 12h5l3-7 4 14 3-7h5" />,
  history: <><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5v5l3 2" /></>,
  shield: <><path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z" /><path d="m9 12 2 2 4-4" /></>,
  coffee: <><path d="M4 9h13v7a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4V9Zm13 1h2a2.5 2.5 0 0 1 0 5h-2M3 22h17M8 2c2 1 2 3 0 4m5-4c2 1 2 3 0 4" /></>,
  windows: <path fill="currentColor" stroke="none" d="M3 4h8v8H3zm10 0h8v8h-8zM3 14h8v8H3zm10 0h8v8h-8z" />,
  package: <><path d="M12 3 3 8v8l9 5 9-5V8l-9-5Z M3 8l9 5 9-5M12 13v8M7.5 5.5l9 5" /></>,
  menu: <path d="M4 7h16M4 12h16M4 17h16" />,
  close: <path d="m6 6 12 12M18 6 6 18" />,
  mouse: <><rect x="7" y="3" width="10" height="18" rx="5" /><path d="M12 7v4" /></>,
  minus: <path d="M6 12h12" />,
  plus: <path d="M6 12h12m-6-6v12" />,
} satisfies Record<string, ReactNode>;

export function Icon({ name, size = 20 }: { name: keyof typeof paths; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths[name]}
    </svg>
  );
}

export function Brand() {
  return (
    <a className="brand" href="#top" aria-label="Faultline home">
      <span className="brand-mark">
        <svg viewBox="0 0 48 48" width="28" height="28" aria-hidden="true">
          <path fill="currentColor" d="M12 13h26l-5 6H17l-5 6zm0 13h18l-5 6h-7l-6 7z" />
        </svg>
      </span>
      <span>FAULTLINE</span>
    </a>
  );
}
