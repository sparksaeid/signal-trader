/**
 * The segmented control, and the bug that hid inside it for four commits.
 *
 * The indicator was anchored with `start-0` -- a *logical* inset resolving to
 * `right: 0` under RTL -- and translated by `offsetLeft`, which is physical.
 * The two summed to 230px past the right end of a 341px track: not crooked,
 * **outside the element**, which is why several rounds of screenshots missed it
 * and the client found it in a minute.
 *
 * jsdom has no layout, so `offsetLeft` is always 0 here and the *position*
 * cannot be asserted. What can be asserted is the thing that was actually
 * wrong: the anchor and the measurement must use the same axis. A physical
 * measurement demands a physical anchor, and that is a static property of the
 * markup.
 */

import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { Segment } from '@/components/ui/Segment'

const OPTIONS = [
  { value: 'open' as const, label: 'باز', badge: 3 },
  { value: 'pending' as const, label: 'در انتظار', badge: 2 },
  { value: 'closed' as const, label: 'بسته' },
]

function setup(value: (typeof OPTIONS)[number]['value'] = 'open') {
  const onChange = vi.fn()
  const view = render(<Segment options={OPTIONS} value={value} onChange={onChange} />)
  const track = screen.getByRole('tablist')
  return { onChange, track, view }
}

describe('Segment', () => {
  it('anchors its indicator physically, because it measures physically', () => {
    const { track } = setup()
    const indicator = track.querySelector(':scope > span')

    expect(indicator).not.toBeNull()
    // `left-0`, never `start-0`. The whole defect in one assertion.
    expect(indicator).toHaveClass('left-0')
    expect(indicator?.className).not.toMatch(/\bstart-0\b/)
  })

  it('positions the indicator with a transform it can be inspected on', () => {
    const { track } = setup()
    const indicator = track.querySelector(':scope > span') as HTMLElement

    // The style attribute is the contract: a CSS transition drives this, not an
    // animation library, precisely so the rendered value equals the state.
    expect(indicator.style.transform).toMatch(/^translateX\(-?\d+px\)$/)
    expect(indicator.style.width).not.toBe('')
  })

  it('marks exactly one option selected, and it is the value given', () => {
    setup('pending')
    const selected = screen
      .getAllByRole('tab')
      .filter((tab) => tab.getAttribute('aria-selected') === 'true')
    expect(selected).toHaveLength(1)
    expect(selected[0]).toHaveTextContent('در انتظار')
  })

  it('reports the option that was tapped, not its neighbour', async () => {
    const { onChange } = setup('open')
    await userEvent.click(screen.getByRole('tab', { name: /بسته/ }))
    expect(onChange).toHaveBeenCalledWith('closed')
  })

  it('does not fire for the option already selected', async () => {
    const { onChange } = setup('open')
    await userEvent.click(screen.getByRole('tab', { name: /باز/ }))
    expect(onChange).not.toHaveBeenCalled()
  })

  it('renders a badge only where there is a count', () => {
    setup()
    expect(screen.getByRole('tab', { name: /باز/ })).toHaveTextContent('۳')
    // "بسته" has no badge; it must not invent a zero.
    expect(screen.getByRole('tab', { name: /بسته/ }).textContent?.trim()).toBe('بسته')
  })
})
