/**
 * The control that has to look like a control.
 *
 * The first version was a bare "i": twenty pixels square, in the same dim grey
 * as the paragraph beside it, with no label and no chevron. It worked perfectly
 * and nobody would ever have tapped it, which is the same as it not being
 * there. Every test here is about being findable, not about the disclosure
 * mechanics -- those were never the part that failed.
 */

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { InfoNote } from '@/components/ui/InfoNote'

const QUESTION = 'What happens with a different number of targets?'
const ANSWER = 'Only the first three are used.'

function draw() {
  render(<InfoNote question={QUESTION}>{ANSWER}</InfoNote>)
  return screen.getByRole('button')
}

describe('the info disclosure', () => {
  it('shows the question rather than hiding it behind an icon', () => {
    // The label is the affordance. An "i" says there is information; the
    // question says what the information is about, which is what makes it
    // worth a tap.
    expect(draw()).toHaveTextContent(QUESTION)
  })

  it('is one control, not an icon sitting next to some text', () => {
    // The old one was a 20px button beside a separate paragraph, so the
    // paragraph was not part of the target and the target was not obviously
    // attached to the paragraph.
    const button = draw()
    expect(button).toContainElement(screen.getByText(QUESTION))
  })

  it('says whether it is open, and what it opens', async () => {
    const user = userEvent.setup()
    const button = draw()

    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText(ANSWER)).not.toBeInTheDocument()

    await user.click(button)

    expect(button).toHaveAttribute('aria-expanded', 'true')
    const answer = await screen.findByText(ANSWER)
    // Bound to the button, so a screen reader reaches the answer from the
    // question rather than finding an unlabelled region further down.
    expect(button.getAttribute('aria-controls')).toBe(answer.closest('[id]')?.id)
  })

  it('closes again, and stays open until it is asked to close', async () => {
    // An explanation that dismisses itself is one the reader has to earn twice.
    const user = userEvent.setup()
    const button = draw()

    await user.click(button)
    expect(await screen.findByText(ANSWER)).toBeInTheDocument()

    await user.click(document.body)
    expect(screen.getByText(ANSWER), 'a click elsewhere must not close it').toBeInTheDocument()

    await user.click(button)
    await waitFor(() => expect(screen.queryByText(ANSWER)).not.toBeInTheDocument())
  })

  it('opens on a tap, because a webview has no hover', async () => {
    // Telegram runs this on a phone. A tooltip bound to hover either never
    // opens or opens on the tap meant for something else.
    const user = userEvent.setup()
    const button = draw()

    await user.hover(button)
    expect(button, 'hover alone must not open it').toHaveAttribute('aria-expanded', 'false')

    await user.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'true')
  })

  it('gives the finger something to hit', () => {
    // The number this exists for. The button it replaced was 20px square;
    // anything under about 44 is a control people miss and stop trying.
    const button = draw()
    const height = Number(/min-h-(\d+)/.exec(button.className)?.[1])
    expect(height * 4, 'the tap target must clear 44px').toBeGreaterThanOrEqual(44)
    expect(button.className).toContain('w-full')
  })

  it('does not render in the same colour as the text around it', () => {
    // The other half of why the first version disappeared: dim grey, on a row
    // of dim grey, is decoration.
    const button = draw()
    expect(button.innerHTML).toMatch(/bg-accent|text-accent/)
  })

  afterEach(() => vi.restoreAllMocks())
})
