/**
 * The animation library animates. This is the test that says so.
 *
 * It exists because of a long false alarm, and the false alarm is the valuable
 * part. The nav indicator, the switch knob and the disclosure chevron all looked
 * frozen in a real browser -- `animate` writing once at mount and never again.
 * That reproduced on Motion 12 and 13, minified and unminified, with and without
 * StrictMode, which is a very convincing amount of evidence for a bug that did
 * not exist.
 *
 * **The cause was the instrument.** The automation pane runs its tab hidden;
 * `requestAnimationFrame` does not fire in a hidden tab; an animation driver
 * that is never ticked never arrives anywhere. `document.hidden` was true and
 * rAF fired zero times in five hundred milliseconds. Every future "the animation
 * does not run" measured through that pane is the same ghost, and the check is
 * one line: `requestAnimationFrame` must actually tick.
 *
 * What was genuinely broken in that area was one thing, and the client found it
 * by looking: the switch knob was `absolute` with no horizontal anchor, so its
 * animated `x` was measured from a place nobody chose and the knob sat half
 * outside its own pill. Anchor physically, travel physically -- see `Toggle`.
 */

import { act, render } from '@testing-library/react'
import { motion } from 'motion/react'
import { describe, expect, it } from 'vitest'

import { spring } from '@/design/motion'
import type { Transition } from 'motion/react'

const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 400))))

function Box({ x, transition }: { x: number; transition: Transition }) {
  return <motion.div data-testid="box" initial={false} animate={{ x }} transition={transition} />
}

async function travel(transition: Transition) {
  const { getByTestId, rerender } = render(<Box x={0} transition={transition} />)
  rerender(<Box x={120} transition={transition} />)
  await settle()
  return Number(/-?[\d.]+/.exec(getByTestId('box').style.transform)?.[0] ?? NaN)
}

describe('a changed `animate` reaches its target', () => {
  it('under a spring', async () => {
    expect(await travel(spring.snappy)).toBeCloseTo(120, 0)
  })

  it('under the instant transition reduced motion asks for', async () => {
    // `respectMotion` returns this. A reader who asked for less movement asked
    // for less movement -- not for controls that stop reporting their state.
    expect(await travel({ duration: 0 })).toBeCloseTo(120, 0)
  })

  it('needs a frame to do it, which a hidden tab never gives', async () => {
    // The shape of the false alarm, pinned. Read immediately, before any frame
    // has run, the value is still the old one -- exactly what a hidden tab shows
    // forever.
    const { getByTestId, rerender } = render(<Box x={0} transition={spring.snappy} />)
    rerender(<Box x={120} transition={spring.snappy} />)
    expect(getByTestId('box').style.transform).not.toContain('120')
    await settle()
    expect(getByTestId('box').style.transform).toContain('12')
  })
})
