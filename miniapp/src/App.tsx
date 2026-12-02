/**
 * Application shell.
 *
 * All five tabs are rendered once and kept mounted; only visibility changes. A
 * tab is created lazily the first time it is opened (`visited`), so a cold start
 * does no work for screens the owner has not looked at -- but once opened, a
 * screen never unmounts, and its scroll position, form state and cached queries
 * persist for the rest of the session.
 *
 * **Switching now has motion, and it is the smallest amount that works.** The
 * arriving tab fades in and rises four pixels; the leaving one just goes. That
 * is continuity -- it answers "where did this come from" -- and it is four
 * pixels because a full slide would fight the fact that the tabs are siblings,
 * not a stack. Before this, switching was a `display` flip with no motion at
 * all, which read as the screen being replaced rather than revealed.
 *
 * The mounted-but-hidden trees keep `display: none`, so a hidden tab costs
 * nothing to render and its scrollTop survives.
 */

import { motion } from 'motion/react'
import { Suspense, lazy, type ComponentType } from 'react'

import { AppHeader } from '@/components/AppHeader'
import { OutsideTelegram } from '@/components/OutsideTelegram'
import { BottomNav } from '@/components/BottomNav/BottomNav'
import { Skeleton } from '@/components/ui/Skeleton'
import { ToastProvider } from '@/components/ui/Toast'
import { TABS, useTabs, type Tab } from '@/app/tabs'
import { DashboardScreen } from '@/features/dashboard/DashboardScreen'
import { prefersReducedMotion, spring } from '@/design/motion'
import { initData } from '@/shared/telegram'

/**
 * The dashboard is in the bundle; the other four are fetched when first opened.
 *
 * The shell already mounts a tab only once it has been visited, so the *work*
 * was lazy -- but every screen's code was still in the one chunk the app cannot
 * start without. That chunk was 709 kB, and more than half of it is settings:
 * eleven gates, the target-share editor, onboarding, routing and the models
 * screen, none of which the owner opens on a launch where they just want to see
 * a position.
 *
 * This is the launch the owner actually feels. The VPS is one core on a slow
 * link, and the first thing it has to do is hand over the whole application
 * before anything at all is drawn.
 *
 * The dashboard stays static on purpose: it is the tab the app opens on, so
 * splitting it would buy a second request on the critical path and nothing
 * else. `KitScreen` -- the design-system gallery behind `#kit` -- is split for
 * the opposite reason: nobody but a developer will ever open it, and it has no
 * business in the bundle everybody downloads.
 */
const SCREENS: Record<Tab, ComponentType> = {
  dashboard: DashboardScreen,
  positions: lazy(() =>
    import('@/features/positions/PositionsScreen').then((m) => ({ default: m.PositionsScreen })),
  ),
  signals: lazy(() =>
    import('@/features/signals/SignalsScreen').then((m) => ({ default: m.SignalsScreen })),
  ),
  reports: lazy(() =>
    import('@/features/reports/ReportsScreen').then((m) => ({ default: m.ReportsScreen })),
  ),
  settings: lazy(() =>
    import('@/features/settings/SettingsScreen').then((m) => ({ default: m.SettingsScreen })),
  ),
}

const KitScreen = lazy(() =>
  import('@/features/kit/KitScreen').then((m) => ({ default: m.KitScreen })),
)

/**
 * What a tab shows while its code is on the way.
 *
 * Skeletons rather than a spinner, like everywhere else in this app: a spinner
 * says the app does not know what it is about to show. After the first open the
 * chunk is in the browser's cache -- `/assets` is served `immutable` -- so this
 * is seen once per screen per install and never again.
 */
function ScreenLoading() {
  return (
    <div className="space-y-3 p-4">
      <Skeleton height={72} />
      <Skeleton height={140} />
      <Skeleton height={140} />
    </div>
  )
}

/**
 * The design-system gallery, reachable at `#kit`.
 *
 * A hash rather than a route because this app has no router: the five tabs are
 * the navigation, and adding one for a development surface would put it in the
 * production bundle's structure.
 */
const KIT_HASH = '#kit'

export function App() {
  if (typeof window !== 'undefined' && window.location.hash === KIT_HASH) {
    return (
      <Suspense fallback={<ScreenLoading />}>
        <KitScreen />
      </Suspense>
    )
  }

  // Checked once, here, rather than discovered five times as a failed request.
  // Without Telegram there is no `initData`, so there is no token and every
  // query fails -- and five red "something went wrong" panels would be five
  // wrong answers to a question that has a right one. Nothing went wrong; the
  // app is simply somewhere it cannot be told who is using it.
  if (!initData()) {
    return <OutsideTelegram />
  }

  return (
    <ToastProvider>
      <Tabs />
    </ToastProvider>
  )
}

function Tabs() {
  const active = useTabs((s) => s.active)
  const visited = useTabs((s) => s.visited)
  const reduced = prefersReducedMotion()

  return (
    <div className="relative h-full">
      <AppHeader />

      {TABS.map((tab) => {
        const Screen = SCREENS[tab]
        const isActive = tab === active
        if (!visited.has(tab)) return null
        return (
          <motion.div
            key={tab}
            aria-hidden={!isActive}
            // `display` rather than unmounting: the browser preserves scrollTop
            // on a hidden element and discards it on a removed one.
            className="absolute inset-0"
            style={{ display: isActive ? 'block' : 'none' }}
            // The arriving screen rises and fades in from wherever it was left.
            // The leaving one animates too, but it is `display: none` by then, so
            // nothing is drawn for it -- which is the trick that gets a real
            // transition out of five permanently-mounted trees.
            //
            // An earlier version faded an opaque overlay across the whole app on
            // every switch. That is a flash of background colour, and it read as
            // the screen being *replaced* rather than revealed.
            initial={false}
            animate={
              reduced ? { opacity: 1, y: 0 } : { opacity: isActive ? 1 : 0, y: isActive ? 0 : 10 }
            }
            transition={spring.standard}
          >
            {/* One boundary per tab, not one around all of them: a shared
                boundary would blank the tab the owner is looking at while the
                tab they just asked for is fetched. */}
            <Suspense fallback={<ScreenLoading />}>
              <Screen />
            </Suspense>
          </motion.div>
        )
      })}

      <BottomNav />
    </div>
  )
}
