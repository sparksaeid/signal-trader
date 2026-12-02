/**
 * The drawn empty state, which is the first thing a new owner sees.
 *
 * `FlowArt` says what the system does -- channel, then signal, then trade -- on
 * every screen that has nothing in it yet. It shipped with each box sitting
 * sixteen pixels below where it was drawn, so the labels rested against the top
 * edges and the arrows met the boxes at their corners. It looked like a broken
 * layout on the one screen whose job is to explain that nothing is broken.
 *
 * The cause is worth a test rather than a comment: in `motion`, `y` inside
 * `animate` is a *transform*, not the SVG `y` attribute of the same name sitting
 * two lines above it. Animating to `y: 16` to "match" `y={16}` reads as
 * obviously correct and leaves every box permanently translated.
 */

import { render, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { FlowArt } from '@/components/ui/States'

function draw() {
  const { container } = render(<FlowArt />)
  const svg = container.querySelector('svg')
  expect(svg, 'the illustration should render').not.toBeNull()
  return svg as SVGSVGElement
}

/** The vertical translation motion left on an element, in pixels. */
function translatedY(el: Element): number {
  const transform = (el as SVGElement).style.transform
  if (!transform || transform === 'none') return 0
  const match = /translateY\(([-\d.]+)px\)/.exec(transform)
  return match ? Number(match[1]) : 0
}

describe('the flow illustration', () => {
  /** Render, and wait for the entrance to finish. The rest position is the
   *  claim -- with the bug it settled at 16 and this never resolves. */
  async function settled() {
    const svg = draw()
    const rects = [...svg.querySelectorAll('rect')]
    await waitFor(() => {
      for (const rect of rects) {
        expect(translatedY(rect), 'a box must rest at its drawn position').toBe(0)
      }
    })
    return svg
  }

  it('leaves the boxes where they were drawn', async () => {
    // The regression. Every box carried transform: translateY(16px) once its
    // entrance finished, on top of the y={16} attribute that already placed it.
    await settled()
  })

  it('puts the arrows level with the middle of the boxes', async () => {
    // The property the reader actually sees. A box is y=16 and 32 tall, so its
    // centre is 32 -- which is where the connectors are drawn. Asserted from
    // the attributes because jsdom has no SVG layout to measure.
    const svg = await settled()
    const boxes = [...svg.querySelectorAll('rect')]
    const arrows = [...svg.querySelectorAll('path')]
    expect(boxes.length).toBe(3)
    expect(arrows.length, 'one connector between each pair').toBe(2)

    for (const box of boxes) {
      const top = Number(box.getAttribute('y')) + translatedY(box)
      const middle = top + Number(box.getAttribute('height')) / 2
      for (const arrow of arrows) {
        const y = Number(/M[\d.]+ ([\d.]+)/.exec(arrow.getAttribute('d') ?? '')?.[1])
        expect(y, 'the connector must meet the box at its middle').toBe(middle)
      }
    }
  })

  it('is still level when the reader has asked for less motion', async () => {
    // With reduced motion `initial` is skipped but `animate` still applies, so
    // a wrong resting value lands on exactly the people who never see the
    // animation that was supposed to justify it.
    const motion = await import('@/design/motion')
    vi.spyOn(motion, 'prefersReducedMotion').mockReturnValue(true)

    await settled()
    vi.restoreAllMocks()
  })
})
