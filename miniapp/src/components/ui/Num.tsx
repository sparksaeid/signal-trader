/**
 * Numbers that show what changed.
 *
 * This app is mostly numbers, and a number that snaps from one value to another
 * tells the reader that it changed but not *how much* or *which way*. Digits
 * that transition individually answer both, in the time it takes to glance.
 * That is continuity, the first of the three reasons motion is allowed here.
 *
 * **The sign colour crosses through neutral rather than snapping red to green.**
 * A direct swap reads as a glitch; a pass through the foreground colour reads as
 * a value moving through zero, which is what actually happened.
 *
 * **Colour is never alone.** Every P&L carries its sign, so the meaning survives
 * a colour-blind reader, a screen reader, and a black-and-white screenshot.
 *
 * All of these are direction-isolated (`.tnum`): a price is not prose, and RTL
 * layout is entitled to move a minus sign that is not isolated.
 */

import NumberFlow from '@number-flow/react'

import { cn } from '@/design/cn'
import { prefersReducedMotion } from '@/design/motion'
import { MISSING, direction } from '@/shared/format'

type Value = string | number | null | undefined

function parse(value: Value): number | null {
  if (value === null || value === undefined || value === '') return null
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export interface NumProps {
  value: Value
  /** Decimal places. A ceiling, not a promise -- see `shared/format`. */
  fraction?: number
  minFraction?: number
  prefix?: string
  suffix?: string
  className?: string
  /** Turn off the digit transition for a value that is not live. */
  still?: boolean
}

/** A plain quantity: size, leverage, a count of targets. */
export function Num({
  value,
  fraction = 8,
  minFraction = 0,
  prefix,
  suffix,
  className,
  still = false,
}: NumProps) {
  const raw = parse(value)
  if (raw === null) {
    return <span className={cn('tnum text-fg-faint', className)}>{MISSING}</span>
  }
  // A value that rounds to zero at this precision is zero, unsigned. The trade
  // sheet showed fees of "-0.00": a negated zero -- or -0.0004 -- formats with
  // its sign, which reads as a charge that is not there.
  const parsed = Math.abs(raw) < 0.5 * 10 ** -fraction ? 0 : raw

  // NumberFlow's own Format type is narrower than Intl.NumberFormatOptions --
  // it cannot animate scientific notation, which is correct and is not something
  // this app ever asks for.
  const format = {
    minimumFractionDigits: minFraction,
    maximumFractionDigits: fraction,
  } as const

  return (
    <span className={cn('tnum', className)}>
      {prefix}
      {still || prefersReducedMotion() ? (
        new Intl.NumberFormat('en-US', format).format(parsed)
      ) : (
        <NumberFlow value={parsed} format={format} locales="en-US" />
      )}
      {suffix}
    </span>
  )
}

/** A USDT amount. Two decimals, and it does not pretend to more precision. */
export function Money({ value, fraction = 2, ...rest }: NumProps) {
  return <Num value={value} fraction={fraction} minFraction={fraction} {...rest} />
}

export interface SignedProps extends NumProps {
  /** Show the colour as well as the sign. Off for a neutral context. */
  tinted?: boolean
}

/**
 * A profit or a loss.
 *
 * The plus in front of a gain is not decoration: this is read on a lock screen,
 * and the sign is the fastest thing on it.
 */
export function Signed({ value, fraction = 2, tinted = true, className, ...rest }: SignedProps) {
  const parsed = parse(value)
  const way = direction(parsed)

  return (
    <Num
      value={parsed}
      fraction={fraction}
      minFraction={fraction}
      className={cn(
        'transition-colors duration-300',
        tinted && way === 'up' && 'text-long',
        tinted && way === 'down' && 'text-short',
        tinted && way === 'flat' && 'text-fg-dim',
        className,
      )}
      prefix={parsed !== null && parsed > 0 ? '+' : undefined}
      {...rest}
    />
  )
}

/** A percentage. Stored as written: 2.5 means 2.5%. */
export function Percent({ value, fraction = 2, ...rest }: NumProps) {
  return <Num value={value} fraction={fraction} suffix="%" {...rest} />
}

/** A signed percentage, for a change over a period. */
export function SignedPercent({ value, fraction = 2, ...rest }: SignedProps) {
  return <Signed value={value} fraction={fraction} suffix="%" {...rest} />
}
