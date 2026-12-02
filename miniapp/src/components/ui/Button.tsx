/**
 * The button, and the three seconds of physics that decide how the app feels.
 *
 * **Press-down is instant; only the release springs.** One frame down to 0.965,
 * then `spring.snappy` on the way back. A transition on press-down is the single
 * most common reason an interface feels laggy under a thumb -- the finger is
 * already there and the surface has not acknowledged it.
 *
 * **A disabled button is not a dead one.** It keeps its shape and its label and
 * loses its contrast, because a control that vanishes when unavailable teaches
 * the owner that the app is unpredictable. `aria-disabled` rather than the
 * `disabled` attribute, so it stays focusable and a screen reader can still say
 * what it is.
 *
 * **Loading replaces the label rather than adding to it**, at the same width, so
 * nothing on the screen moves while a request is in flight. There is no spinner:
 * the label dims and the shape holds. A spinner is what an app shows when it does
 * not know what it is doing.
 */

import { motion } from 'motion/react'
import { forwardRef, type ReactNode } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { PRESS_SCALE, spring } from '@/design/motion'

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'destructive'
export type ButtonSize = 'sm' | 'md' | 'lg'

const VARIANTS: Record<ButtonVariant, string> = {
  // One primary action per screen. The accent exists for this and for selection,
  // and for nothing decorative.
  primary: 'bg-accent text-accent-fg',
  secondary: 'bg-surface-2 text-fg border border-line',
  ghost: 'bg-transparent text-fg-dim',
  // The one place a semantic colour reaches a control. Still not the P&L red:
  // this says "this will destroy something", not "you lost money".
  destructive: 'bg-short-wash text-short border border-short/25',
}

const SIZES: Record<ButtonSize, string> = {
  // 44px minimum height on every size: below that a thumb misses, and the miss
  // rate is invisible in testing and obvious in use.
  sm: 'h-11 px-4 text-sm rounded-md gap-2',
  md: 'h-12 px-5 text-base rounded-md gap-2',
  lg: 'h-14 px-6 text-md rounded-lg gap-3',
}

export interface ButtonProps {
  children: ReactNode
  variant?: ButtonVariant
  size?: ButtonSize
  disabled?: boolean
  loading?: boolean
  /** Fills its container. Used inside sheets, where a button owns the width. */
  block?: boolean
  icon?: ReactNode
  className?: string
  type?: 'button' | 'submit'
  onClick?: () => void
  'aria-label'?: string
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    children,
    variant = 'secondary',
    size = 'md',
    disabled = false,
    loading = false,
    block = false,
    icon,
    className,
    type = 'button',
    onClick,
    ...rest
  },
  ref,
) {
  const inert = disabled || loading

  return (
    <motion.button
      ref={ref}
      type={type}
      aria-disabled={inert || undefined}
      aria-busy={loading || undefined}
      // Not the `disabled` attribute: that removes the element from the tab
      // order, so a keyboard user cannot discover why the action is unavailable.
      onClick={inert ? undefined : onClick}
      onPointerDown={inert ? undefined : haptic.press}
      whileTap={inert ? undefined : { scale: PRESS_SCALE, transition: { duration: 0 } }}
      transition={spring.snappy}
      className={cn(
        'inline-flex items-center justify-center font-medium select-none',
        'transition-colors duration-150',
        VARIANTS[variant],
        SIZES[size],
        block && 'w-full',
        inert && 'opacity-45',
        className,
      )}
      {...rest}
    >
      {icon ? <span className="shrink-0">{icon}</span> : null}
      <span className={cn('truncate', loading && 'opacity-60')}>{children}</span>
    </motion.button>
  )
})
