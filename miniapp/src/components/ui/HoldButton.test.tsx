/**
 * The hold, which is the kill switch's only guard.
 *
 * A tap is too easy to hit by accident on a phone in a pocket, so this control
 * exists to make contact deliberate. Every test here is that one property under
 * a different attack -- because a hold button that quietly becomes a tap is
 * worse than a plain button, which at least never claimed otherwise.
 *
 * Two of these are regressions and both shipped. The ring was never reset after
 * a successful hold, so the *second* press animated from full to full, finished
 * at once and fired: the guard held exactly once per page load. And under
 * `prefers-reduced-motion` the hold was measured by an animation that did not
 * run, so it fired on pointer-down.
 */

import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { HoldButton } from '@/components/ui/HoldButton'

const HOLD = 600

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

function draw(onComplete: () => void, props: Record<string, unknown> = {}) {
  render(<HoldButton label="stop" onComplete={onComplete} duration={HOLD} {...props} />)
  return screen.getByRole('button', { name: 'stop' })
}

function hold(button: HTMLElement, ms: number) {
  fireEvent.pointerDown(button)
  act(() => {
    vi.advanceTimersByTime(ms)
  })
}

function release(button: HTMLElement) {
  fireEvent.pointerUp(button)
}

describe('the guard', () => {
  it('does not fire on a tap', () => {
    const fired = vi.fn()
    const button = draw(fired)

    fireEvent.pointerDown(button)
    release(button)
    act(() => {
      vi.advanceTimersByTime(2_000)
    })

    expect(fired).not.toHaveBeenCalled()
  })

  it('does not fire on a hold that is let go early', () => {
    const fired = vi.fn()
    const button = draw(fired)

    hold(button, HOLD - 50)
    release(button)
    act(() => {
      vi.advanceTimersByTime(2_000)
    })

    expect(fired).not.toHaveBeenCalled()
  })

  it('fires once the contact is long enough', () => {
    const fired = vi.fn()
    hold(draw(fired), HOLD)
    expect(fired).toHaveBeenCalledTimes(1)
  })

  it('stays a hold on every press after the first', () => {
    // The regression. The ring was left full after a successful hold, so the
    // next press animated from full to full, completed immediately and fired --
    // the button became a tap from its second use onward, on a kill switch.
    const fired = vi.fn()
    const button = draw(fired)

    hold(button, HOLD)
    release(button)
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(fired).toHaveBeenCalledTimes(1)

    // A tap, now that it has fired once.
    fireEvent.pointerDown(button)
    release(button)
    act(() => {
      vi.advanceTimersByTime(2_000)
    })
    expect(fired, 'the second press must still require a hold').toHaveBeenCalledTimes(1)

    // And a real hold still works.
    hold(button, HOLD)
    expect(fired).toHaveBeenCalledTimes(2)
  })

  it('still requires the full hold under reduced motion', async () => {
    // The other regression. The hold used to be measured by the ring's
    // animation, and with reduced motion there was no animation to wait for --
    // so it fired on pointer-down. Anyone with that setting had a tap-to-stop
    // button while the comment above it promised otherwise.
    const motion = await import('@/design/motion')
    vi.spyOn(motion, 'prefersReducedMotion').mockReturnValue(true)

    const fired = vi.fn()
    const button = draw(fired)

    fireEvent.pointerDown(button)
    expect(fired, 'pointer-down alone must never be enough').not.toHaveBeenCalled()

    act(() => {
      vi.advanceTimersByTime(HOLD)
    })
    expect(fired).toHaveBeenCalledTimes(1)
  })

  it('does not fire when disabled', () => {
    const fired = vi.fn()
    hold(draw(fired, { disabled: true }), HOLD * 3)
    expect(fired).not.toHaveBeenCalled()
  })

  it('is cancelled by a pointer released outside the button', () => {
    // A finger that slides off never fires pointerup on the element. Without
    // the window listener the timer would run to completion and fire anyway.
    const fired = vi.fn()
    const button = draw(fired)

    fireEvent.pointerDown(button)
    act(() => {
      vi.advanceTimersByTime(HOLD - 100)
    })
    fireEvent.pointerUp(window)
    act(() => {
      vi.advanceTimersByTime(2_000)
    })

    expect(fired).not.toHaveBeenCalled()
  })

  it('does not fire after the button has gone', () => {
    // A press interrupted by a tab switch or a sheet closing must not arrive
    // afterwards, when whatever it would act on may no longer be there.
    const fired = vi.fn()
    const view = render(<HoldButton label="stop" onComplete={fired} duration={HOLD} />)
    fireEvent.pointerDown(screen.getByRole('button', { name: 'stop' }))
    view.unmount()
    act(() => {
      vi.advanceTimersByTime(2_000)
    })

    expect(fired).not.toHaveBeenCalled()
  })
})
