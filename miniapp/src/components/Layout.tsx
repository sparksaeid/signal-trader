/**
 * Layout primitives shared by every screen.
 *
 * Each screen is its own scroll container. That is what makes a tab switch
 * preserve scroll position: the browser keeps `scrollTop` on an element that is
 * merely hidden, and would lose it on one that is unmounted.
 */

import type { ReactNode } from 'react'

export function Screen({
  title,
  subtitle,
  children,
}: {
  title: string
  subtitle?: string
  children: ReactNode
}) {
  return (
    <div
      className="h-full overflow-y-auto overscroll-contain px-4 pt-4"
      style={{ paddingBottom: 'calc(var(--nav-height) + var(--safe-bottom) + 28px)' }}
    >
      <header className="mb-4">
        <h1 className="text-[22px] leading-tight font-bold tracking-tight">{title}</h1>
        {subtitle ? <p className="mt-0.5 text-[13px] text-hint">{subtitle}</p> : null}
      </header>
      <div className="flex flex-col gap-3">{children}</div>
    </div>
  )
}

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <section
      className={`rounded-2xl border border-line bg-surface p-4 ${className}`}
      style={{ background: 'var(--surface-1)' }}
    >
      {children}
    </section>
  )
}

export function CardTitle({ children }: { children: ReactNode }) {
  return (
    <h2 className="mb-3 text-[11px] font-semibold tracking-[0.08em] text-hint uppercase">
      {children}
    </h2>
  )
}

export function Row({
  label,
  value,
  tone = 'default',
}: {
  label: ReactNode
  value: ReactNode
  tone?: 'default' | 'long' | 'short' | 'warn' | 'muted'
}) {
  const color = {
    default: 'var(--tg-text)',
    long: 'var(--c-long)',
    short: 'var(--c-short)',
    warn: 'var(--c-warn)',
    muted: 'var(--tg-hint)',
  }[tone]

  return (
    <div className="flex items-center justify-between gap-3 py-1.5 text-[14px]">
      <span className="text-hint">{label}</span>
      <span className="tnum font-medium" style={{ color }}>
        {value}
      </span>
    </div>
  )
}

export function Stat({
  label,
  value,
  tone = 'default',
}: {
  label: string
  value: ReactNode
  tone?: 'default' | 'long' | 'short'
}) {
  const color = {
    default: 'var(--tg-text)',
    long: 'var(--c-long)',
    short: 'var(--c-short)',
  }[tone]

  return (
    <div className="flex-1 rounded-xl px-3 py-2.5" style={{ background: 'var(--surface-2)' }}>
      <div className="text-[11px] text-hint">{label}</div>
      <div className="tnum mt-0.5 text-[17px] font-semibold" style={{ color }}>
        {value}
      </div>
    </div>
  )
}

export function Badge({
  children,
  tone = 'muted',
}: {
  children: ReactNode
  tone?: 'muted' | 'long' | 'short' | 'warn' | 'accent'
}) {
  const color = {
    muted: 'var(--tg-hint)',
    long: 'var(--c-long)',
    short: 'var(--c-short)',
    warn: 'var(--c-warn)',
    accent: 'var(--tg-button)',
  }[tone]

  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium"
      style={{ color, background: `color-mix(in srgb, ${color} 14%, transparent)` }}
    >
      {children}
    </span>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 py-16 text-center">
      <div className="size-12 rounded-2xl" style={{ background: 'var(--surface-2)' }} aria-hidden />
      <p className="text-[13px] text-hint">{children}</p>
    </div>
  )
}
