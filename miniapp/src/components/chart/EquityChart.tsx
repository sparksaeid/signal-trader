/**
 * The equity curve, on TradingView's own renderer.
 *
 * `lightweight-charts` rather than a React charting library, for one reason that
 * matters and one that shows: it is canvas, so a thousand points pan at sixty
 * frames on a phone, and it is the renderer the client's eye already knows from
 * every exchange they have used. It looks like a trading app because it *is* the
 * one.
 *
 * **A baseline series, not an area series.** The first version filled the whole
 * curve one colour, which is pretty and says nothing: an equity curve's only
 * interesting question is *where were you against where you started*, and a
 * single fill answers it nowhere. A baseline splits at the period's opening
 * value -- green above, red below -- so the moment the account went underwater
 * is visible without reading an axis, and so is the moment it came back. A
 * dashed rule marks the split, so it is stated rather than left implied by a
 * change of colour.
 *
 * **It is scrubbable, and the scrub drives the hero.** Dragging along the chart
 * reports the value and time under the finger, and the number at the top of the
 * screen becomes that value. This is the interaction every exchange app has and
 * the reason is not decoration: the alternative is a tooltip, and a tooltip on a
 * phone is a thing your own thumb covers up.
 *
 * **Canvas does not inherit CSS**, which is the other wiring this file exists
 * for. The design tokens are read once into the chart's options and pushed again
 * whenever the scheme changes. A chart that keeps its dark colours after a
 * switch to light is the most obvious way a themed app is caught not being
 * themed.
 */

import {
  BaselineSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import { useCallback, useEffect, useRef } from 'react'

import { cn } from '@/design/cn'

export interface EquityPoint {
  /** Seconds since the epoch, UTC. The chart owns the axis; we own the values. */
  time: number
  value: number
}

export interface EquityChartProps {
  points: EquityPoint[]
  height?: number
  /** Intraday ranges need the clock; a month of daily closes does not. Without
      this an hourly series prints the same day number at every tick. */
  intraday?: boolean
  /**
   * Called with the point under the finger while scrubbing, and with `null` when
   * the finger leaves. The caller decides what to do with it -- here, the hero
   * number becomes it.
   */
  onScrub?: (point: EquityPoint | null) => void
  className?: string
}

function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

/**
 * Every colour the canvas needs, read from the DOM rather than duplicated here.
 *
 * `rgb(x y z / a)` is what a token looks like in this palette, and the chart
 * wants a plain string, so the alpha variants are built with `color-mix` at read
 * time instead of by string surgery on a format that might change.
 */
function palette() {
  const mix = (colour: string, percent: number) =>
    `color-mix(in srgb, ${colour} ${percent}%, transparent)`
  const long = token('--long')
  const short = token('--short')
  return {
    long,
    short,
    longFillTop: mix(long, 34),
    longFillBottom: mix(long, 2),
    shortFillTop: mix(short, 2),
    shortFillBottom: mix(short, 34),
    text: token('--fg-faint'),
    grid: token('--line'),
    crosshair: token('--fg-dim'),
  }
}

export function EquityChart({
  points,
  height = 200,
  intraday = false,
  onScrub,
  className,
}: EquityChartProps) {
  const host = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const series = useRef<ISeriesApi<'Baseline'> | null>(null)
  // Held in a ref so changing the handler does not tear the chart down and
  // rebuild it -- which would restart the draw animation on every parent render.
  const scrub = useRef(onScrub)
  scrub.current = onScrub

  const styleSeries = useCallback((target: ISeriesApi<'Baseline'>, base: number) => {
    const colours = palette()
    target.applyOptions({
      baseValue: { type: 'price', price: base },
      topLineColor: colours.long,
      topFillColor1: colours.longFillTop,
      topFillColor2: colours.longFillBottom,
      bottomLineColor: colours.short,
      bottomFillColor1: colours.shortFillTop,
      bottomFillColor2: colours.shortFillBottom,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      // An equity curve is read for shape; four decimals on the axis is noise,
      // and the exact figure is the hero above.
      priceFormat: { type: 'price', precision: 0, minMove: 1 },
    })
  }, [])

  useEffect(() => {
    const element = host.current
    if (!element) return

    const colours = palette()
    const opening = points.length ? points[0].value : 0

    const instance = createChart(element, {
      height,
      layout: {
        background: { color: 'transparent' },
        textColor: colours.text,
        fontFamily: getComputedStyle(document.body).fontFamily,
        attributionLogo: false,
      },
      grid: {
        vertLines: { visible: false },
        // One faint set of horizontals. Two axes of grid on a 160px chart is a
        // net, not a reference.
        horzLines: { color: colours.grid },
      },
      rightPriceScale: {
        borderVisible: false,
        scaleMargins: { top: 0.14, bottom: 0.14 },
      },
      timeScale: {
        borderVisible: false,
        timeVisible: intraday,
        secondsVisible: false,
        fixLeftEdge: true,
        fixRightEdge: true,
      },
      crosshair: {
        // Magnet mode: the crosshair snaps to the series rather than floating
        // between points, so a thumb-width of imprecision still reads an exact
        // value.
        mode: 1,
        vertLine: {
          color: colours.crosshair,
          width: 1,
          style: 3,
          labelVisible: false,
        },
        horzLine: { color: colours.crosshair, width: 1, style: 3, labelVisible: true },
      },
      // The chart is a readout, not a workspace: panning and zooming it inside a
      // vertically-scrolling screen fights the scroll and wins by accident.
      handleScale: false,
      handleScroll: false,
      localization: { locale: 'en-US' },
    })

    const line = instance.addSeries(BaselineSeries)
    styleSeries(line, opening)

    chart.current = instance
    series.current = line

    // The dashed rule at the opening value, so the split is stated rather than
    // left implied by a colour change.
    //
    // No axis label on it. The library fills that label with the line's own
    // colour and picks its text contrast automatically, which for a near
    // transparent grid token comes out as a stark white box -- the loudest
    // element on a chart whose whole job is to be quiet. The dashed rule plus
    // the red/green split says everything the label would have, and the exact
    // figure is one scrub away.
    line.createPriceLine({
      price: opening,
      color: colours.grid,
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: false,
      title: '',
    })

    const resize = new ResizeObserver(([entry]) => {
      instance.applyOptions({ width: Math.floor(entry.contentRect.width) })
    })
    resize.observe(element)

    instance.subscribeCrosshairMove((param) => {
      const handler = scrub.current
      if (!handler) return
      const value = param.seriesData.get(line) as { value?: number } | undefined
      if (!param.time || value?.value === undefined) {
        handler(null)
        return
      }
      handler({ time: param.time as number, value: value.value })
    })

    // The scheme lives on the root element's dataset, so an attribute observer
    // is the seam -- there is no event for it, and polling for a theme is absurd.
    const theme = new MutationObserver(() => {
      const next = palette()
      instance.applyOptions({
        layout: { textColor: next.text },
        grid: { horzLines: { color: next.grid } },
        crosshair: {
          vertLine: { color: next.crosshair },
          horzLine: { color: next.crosshair },
        },
      })
      styleSeries(line, opening)
    })
    theme.observe(document.documentElement, { attributeFilter: ['data-scheme'] })

    return () => {
      resize.disconnect()
      theme.disconnect()
      instance.remove()
      chart.current = null
      series.current = null
    }
  }, [height, intraday, points, styleSeries])

  useEffect(() => {
    if (!series.current) return
    series.current.setData(
      points.map((point) => ({ time: point.time as UTCTimestamp as Time, value: point.value })),
    )
    chart.current?.timeScale().fitContent()
  }, [points])

  return (
    <div
      ref={host}
      dir="ltr"
      className={cn('w-full touch-pan-y', className)}
      style={{ height }}
      // Leaving the chart has to clear the readout, or the hero keeps showing a
      // value from wherever the finger last was.
      onPointerLeave={() => scrub.current?.(null)}
      onPointerCancel={() => scrub.current?.(null)}
    />
  )
}
