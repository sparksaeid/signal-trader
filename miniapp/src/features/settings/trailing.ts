/**
 * Moving the stop as targets fill -- the four ways the client asked for it.
 *
 * The server stores this as rules (`src/domain/brackets.py::evaluate_trailing`):
 * "when target N fills, move the stop to the entry, or to target K". Nobody
 * wants to write rules, so the screen offers what the client described on
 * 2026-09-16 and turns each into rules:
 *
 * - **off** -- the stop stays where the signal put it;
 * - **to entry at TP1** -- target 1 fills, the stop moves to the entry;
 * - **step** -- TP1 to the entry, TP2 to TP1, TP3 to TP2, and so on;
 * - **custom** -- for each target, "don't move", "entry", or an earlier target.
 *
 * Pure, so every mapping is tested without a component.
 */

export type TrailMode = 'off' | 'breakeven' | 'step' | 'custom'

/** Where the stop goes when a target fills: nowhere, the entry, or target `k`. */
export type TrailChoice = 'none' | 'entry' | `tp${number}`

// The API intentionally types JSON columns as records. Keeping that index
// signature here makes this stricter view assignable to the wire type without
// throwing away the useful action/index checks in the settings code.
export interface TrailRule extends Record<string, unknown> {
  on?: 'tp'
  index: number
  action: 'sl_to_entry' | 'sl_to_tp'
  tp_index?: number
  offset_pct?: string
}

/** The server's ceiling on targets, and so on rules. */
export const MAX_TARGETS = 5

export function presetRules(mode: TrailMode, targets: number): TrailRule[] {
  const count = Math.min(Math.max(targets, 1), MAX_TARGETS)
  if (mode === 'breakeven') return [{ index: 1, action: 'sl_to_entry' }]
  if (mode === 'step') {
    return Array.from({ length: count }, (_, i) =>
      i === 0
        ? { index: 1, action: 'sl_to_entry' as const }
        : { index: i + 1, action: 'sl_to_tp' as const, tp_index: i },
    )
  }
  return []
}

/** Rules read as the per-target choices the custom table shows. */
export function choicesFrom(rules: readonly TrailRule[], targets: number): TrailChoice[] {
  const count = Math.min(Math.max(targets, 1), MAX_TARGETS)
  return Array.from({ length: count }, (_, i) => {
    const rule = rules.find((r) => Number(r.index) === i + 1)
    if (!rule) return 'none'
    if (rule.action === 'sl_to_entry') return 'entry'
    const k = Number(rule.tp_index)
    return Number.isInteger(k) && k >= 1 && k <= i ? (`tp${k}` as TrailChoice) : 'none'
  })
}

export function rulesFromChoices(choices: readonly TrailChoice[]): TrailRule[] {
  const rules: TrailRule[] = []
  choices.forEach((choice, i) => {
    if (choice === 'entry') rules.push({ index: i + 1, action: 'sl_to_entry' })
    else if (choice !== 'none') {
      rules.push({ index: i + 1, action: 'sl_to_tp', tp_index: Number(choice.slice(2)) })
    }
  })
  return rules
}

function key(rules: readonly TrailRule[]): string {
  return rules
    .map(
      (r) => `${Number(r.index)}:${r.action}:${r.action === 'sl_to_tp' ? Number(r.tp_index) : ''}`,
    )
    .sort()
    .join('|')
}

export function sameRules(a: readonly TrailRule[], b: readonly TrailRule[]): boolean {
  return key(a) === key(b)
}

/** Which of the four the stored settings are. */
export function detectMode(
  enabled: boolean,
  rules: readonly TrailRule[],
  targets: number,
): TrailMode {
  if (!enabled || rules.length === 0) return 'off'
  if (sameRules(rules, presetRules('breakeven', targets))) return 'breakeven'
  if (sameRules(rules, presetRules('step', targets))) return 'step'
  return 'custom'
}

/** The options one target's row offers: never a later target than itself. */
export function choicesFor(index: number): TrailChoice[] {
  const earlier = Array.from({ length: index - 1 }, (_, k) => `tp${k + 1}` as TrailChoice)
  return ['none', 'entry', ...earlier]
}

/** Stored rules, read defensively: the column is JSON and the client holds no schema. */
export function parseRules(raw: readonly Record<string, unknown>[] | undefined): TrailRule[] {
  return (raw ?? [])
    .map((r) => ({
      on: 'tp' as const,
      index: Number(r.index),
      action: r.action === 'sl_to_tp' ? ('sl_to_tp' as const) : ('sl_to_entry' as const),
      tp_index: r.tp_index === undefined || r.tp_index === null ? undefined : Number(r.tp_index),
      offset_pct: typeof r.offset_pct === 'string' ? r.offset_pct : undefined,
    }))
    .filter((r) => Number.isInteger(r.index) && r.index >= 1)
}
