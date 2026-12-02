/**
 * Floating bottom navigation.
 *
 * A detached pill rather than an edge-to-edge bar: it reads as a control sitting
 * above the content instead of cropping it, and it stays clear of the home
 * indicator via `safe-area-inset-bottom`.
 *
 * The selection indicator is a single element that slides between items -- one
 * moving object is easier for the eye to follow than five cross-fading ones.
 * Its position is *measured* from the active button rather than computed from a
 * percentage: percentage insets and RTL disagree in ways that are easy to get
 * subtly wrong, and measuring is also what lets labels of different widths
 * (Persian vs English) line up exactly.
 */

import { motion } from 'motion/react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { IconHome, IconReports, IconSettings, IconSignals, IconTrades } from '@/components/Icons'
import { TABS, useTabs, type Tab } from '@/app/tabs'
import { haptic } from '@/design/haptics'
import { spring } from '@/design/motion'

const ICONS: Record<Tab, typeof IconHome> = {
  dashboard: IconHome,
  positions: IconTrades,
  signals: IconSignals,
  reports: IconReports,
  settings: IconSettings,
}

export function BottomNav() {
  const { t, i18n } = useTranslation()
  const active = useTabs((s) => s.active)
  const setActive = useTabs((s) => s.setActive)

  const trackRef = useRef<HTMLDivElement>(null)
  const itemRefs = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({})
  const [pill, setPill] = useState<{ x: number; w: number } | null>(null)

  const measure = useCallback(() => {
    const button = itemRefs.current[active]
    if (!button) return
    // offsetLeft is a physical offset inside the positioned track, so this is
    // correct in both LTR and RTL without any direction arithmetic.
    setPill({ x: button.offsetLeft, w: button.offsetWidth })
  }, [active])

  // Layout effect, not effect: measuring after paint would show one frame of the
  // pill in the wrong place.
  useLayoutEffect(measure, [measure, i18n.language])

  useEffect(() => {
    const track = trackRef.current
    if (!track || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(track)
    return () => observer.disconnect()
  }, [measure])

  return (
    <nav
      aria-label={t('nav.dashboard')}
      // The named scale, not a literal. `z-50` here put the nav *above* the sheet
      // (`--z-sheet: 40`), so an open sheet had its last rows covered by floating
      // chrome -- which is the precise failure the scale in `tokens.css` exists to
      // make impossible, defeated by one hardcoded number.
      className="pointer-events-none fixed inset-x-0 bottom-0 flex justify-center px-3"
      style={{ zIndex: 'var(--z-nav)', paddingBottom: 'calc(var(--safe-bottom) + 10px)' }}
    >
      <div
        ref={trackRef}
        className="pointer-events-auto relative flex w-full max-w-md items-stretch rounded-[26px] p-1.5"
        style={{
          background: 'var(--glass-bg)',
          backdropFilter: 'blur(var(--glass-blur)) saturate(var(--glass-saturate))',
          WebkitBackdropFilter: 'blur(var(--glass-blur)) saturate(var(--glass-saturate))',
          // No border. An outline was the loudest thing about this bar, and a
          // pane floating over content is separated by its shadow and its blur
          // already -- the hairline was drawing a box nobody asked for. What is
          // left is a single soft lift plus a one-pixel highlight along the top,
          // which is how real glass catches light.
          boxShadow:
            '0 1px 0 0 rgb(255 255 255 / 6%) inset, 0 12px 32px -8px rgb(0 0 0 / 28%), 0 2px 8px -2px rgb(0 0 0 / 12%)',
        }}
      >
        {pill && (
          <motion.span
            aria-hidden
            className="absolute top-1.5 bottom-1.5 left-0 rounded-lg"
            initial={false}
            animate={{ x: pill.x, width: pill.w }}
            transition={spring.standard}
            style={{ background: 'var(--accent-wash)' }}
          />
        )}

        {TABS.map((tab) => {
          const Icon = ICONS[tab]
          const selected = tab === active
          return (
            <button
              key={tab}
              ref={(el) => {
                itemRefs.current[tab] = el
              }}
              type="button"
              // Named for a screen reader even while the caption is hidden: an
              // icon-only button is announced as "button" and nothing else.
              aria-label={t(`nav.${tab}`)}
              aria-current={selected ? 'page' : undefined}
              onClick={() => {
                if (!selected) haptic.select()
                setActive(tab)
              }}
              className="relative z-10 flex flex-1 flex-col items-center justify-center gap-1 rounded-lg py-1.5 transition-colors duration-200"
              style={{ color: selected ? 'var(--accent)' : 'var(--fg-faint)' }}
            >
              <motion.span
                animate={{ y: selected ? -2 : 0, scale: selected ? 1.12 : 1 }}
                transition={spring.snappy}
              >
                <Icon className="size-[22px]" filled={selected} />
              </motion.span>
              {/* Only the selected tab is named. Five labels at once is five
                  things competing to be read; one label is a caption. The icons
                  carry the rest, which is what they are for. */}
              <motion.span
                className="text-[10px] leading-none font-medium"
                initial={false}
                animate={{
                  opacity: selected ? 1 : 0,
                  height: selected ? 12 : 0,
                  marginTop: selected ? 2 : 0,
                }}
                transition={spring.snappy}
                style={{ overflow: 'hidden' }}
              >
                {t(`nav.${tab}`)}
              </motion.span>
            </button>
          )
        })}
      </div>
    </nav>
  )
}
