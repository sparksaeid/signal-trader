/**
 * The navigation icons, redrawn.
 *
 * The first set was five outline glyphs that thickened when selected -- a house,
 * a trend arrow, a waveform, a bar chart, a gear. Generic, and the client said
 * so. Two things were wrong with them.
 *
 * **They were not about this app.** A house and a gear could belong to any
 * product ever shipped. These are drawn from the objects the app is actually
 * about: a candle for the market, a ladder for a position's targets, a burst for
 * a signal arriving, a curve for the equity report, and sliders for the controls
 * -- which are what the settings tab really is, not a machine part.
 *
 * **They only got thicker.** A weight change is the weakest state signal there
 * is; at 22px it reads as a rendering artefact. Each icon now *fills* when
 * selected -- a solid shape against an outline is unmistakable at a glance, in a
 * greyscale screenshot, and to someone who cannot distinguish the accent colour.
 *
 * Drawn on a 24 grid, inline, so they inherit `currentColor` and cost no
 * request. Five icons do not justify a dependency.
 */

interface IconProps {
  className?: string
  filled?: boolean
}

const base = {
  width: 24,
  height: 24,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
}

/** Dashboard: a candle. The first shape a trader reads, before any word. */
export function IconHome({ className, filled }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M12 3v3.2M12 17.8V21" />
      <rect
        x="8.4"
        y="6.2"
        width="7.2"
        height="11.6"
        rx="2"
        fill={filled ? 'currentColor' : 'none'}
        stroke="currentColor"
      />
    </svg>
  )
}

/** Trades: the take-profit ladder -- three rungs, the shape of a position. */
export function IconTrades({ className, filled }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M4 19h16" opacity={0.9} />
      <rect
        x="5.5"
        y="13.5"
        width="13"
        height="2.6"
        rx="1.3"
        fill={filled ? 'currentColor' : 'none'}
      />
      <rect x="5.5" y="9" width="9" height="2.6" rx="1.3" fill={filled ? 'currentColor' : 'none'} />
      <rect
        x="5.5"
        y="4.5"
        width="5"
        height="2.6"
        rx="1.3"
        fill={filled ? 'currentColor' : 'none'}
      />
    </svg>
  )
}

/** Signals: a burst arriving. Not a waveform -- a waveform is audio. */
export function IconSignals({ className, filled }: IconProps) {
  return (
    <svg {...base} className={className}>
      <circle cx="12" cy="12" r="2.6" fill={filled ? 'currentColor' : 'none'} />
      <path d="M7.8 7.8a5.9 5.9 0 0 0 0 8.4" opacity={filled ? 1 : 0.85} />
      <path d="M16.2 16.2a5.9 5.9 0 0 0 0-8.4" opacity={filled ? 1 : 0.85} />
      <path d="M5 5a9.9 9.9 0 0 0 0 14" opacity={filled ? 0.75 : 0.45} />
      <path d="M19 19a9.9 9.9 0 0 0 0-14" opacity={filled ? 0.75 : 0.45} />
    </svg>
  )
}

/** Reports: the equity curve, with the ground it is measured from. */
export function IconReports({ className, filled }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M4 20h16" opacity={0.9} />
      <path d="M4.5 15.5 9 10.5l3.4 3 6.1-7" />
      {filled && (
        <path
          d="M4.5 15.5 9 10.5l3.4 3 6.1-7V19H4.5Z"
          fill="currentColor"
          stroke="none"
          opacity={0.22}
        />
      )}
      <circle cx="18.6" cy="6.5" r="1.7" fill={filled ? 'currentColor' : 'none'} />
    </svg>
  )
}

/** Settings: sliders. This tab sets values; it does not repair a machine. */
export function IconSettings({ className, filled }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M4 8h9M17 8h3" />
      <path d="M4 16h4M12 16h8" />
      <circle cx="15" cy="8" r="2.4" fill={filled ? 'currentColor' : 'none'} />
      <circle cx="10" cy="16" r="2.4" fill={filled ? 'currentColor' : 'none'} />
    </svg>
  )
}
