/**
 * A mapped haptic vocabulary.
 *
 * Every touch gets an answer, and the map is fixed so the same *class* of event
 * always feels the same. That is what makes it read as a language rather than as
 * noise: the owner learns, without being told, that a soft tap means something
 * opened and a hard one means something irreversible just happened.
 *
 * Named by intent rather than by intensity. A call site says `haptic.confirm()`,
 * not `impactOccurred('heavy')` -- so changing what "confirm" feels like is one
 * edit here rather than a search across thirty components.
 *
 * Everything degrades to nothing outside Telegram, which is where this runs
 * during development.
 */

import { webApp } from '@/shared/telegram'

type ImpactStyle = 'light' | 'medium' | 'heavy' | 'rigid' | 'soft'
type NotificationType = 'error' | 'success' | 'warning'

function impact(style: ImpactStyle): void {
  try {
    webApp()?.HapticFeedback?.impactOccurred(style)
  } catch {
    // A haptic that throws must never take a user action with it.
  }
}

function notify(type: NotificationType): void {
  try {
    webApp()?.HapticFeedback?.notificationOccurred(type)
  } catch {
    /* see above */
  }
}

function selection(): void {
  try {
    webApp()?.HapticFeedback?.selectionChanged()
  } catch {
    /* see above */
  }
}

export const haptic = {
  /** Tab switch, toggle, segment change -- anything where a choice moved. */
  select: selection,

  /** A button was pressed. The most common one, and the lightest. */
  press: () => impact('light'),

  /** A sheet opened, or a card peeked. Something arrived over the content. */
  surface: () => impact('soft'),

  /** Pull-to-refresh crossed its threshold: let go now and it will fire. */
  threshold: () => impact('medium'),

  /**
   * A destructive action completed -- the kill switch armed, a position closed.
   *
   * Heavy on purpose. This is the one the owner should feel through a pocket.
   */
  confirm: () => impact('heavy'),

  /** A take-profit filled. Money arrived. */
  gain: () => notify('success'),

  /** A stop was hit, or an order failed. */
  loss: () => notify('error'),

  /** Something needs attention but nothing was lost. */
  warn: () => notify('warning'),

  /**
   * One detent on a continuous control.
   *
   * The detail this map exists for: three sliders that must sum to 100 give a
   * tick at each step, so the sum can be *felt* without being read.
   */
  detent: selection,
} as const

export type Haptic = keyof typeof haptic
