/**
 * Tab state.
 *
 * The five tabs stay mounted for the life of the session and are hidden with
 * CSS rather than unmounted. That is the literal implementation of "no context
 * loss": scroll position, in-progress forms and cached queries all survive a tab
 * switch, and switching is a style change rather than a re-render.
 */

import { create } from 'zustand'

export const TABS = ['dashboard', 'positions', 'signals', 'reports', 'settings'] as const
export type Tab = (typeof TABS)[number]

interface TabState {
  active: Tab
  visited: Set<Tab>
  setActive: (tab: Tab) => void
}

export const useTabs = create<TabState>((set) => ({
  active: 'dashboard',
  visited: new Set<Tab>(['dashboard']),
  setActive: (tab) =>
    set((state) =>
      state.active === tab ? state : { active: tab, visited: new Set(state.visited).add(tab) },
    ),
}))
