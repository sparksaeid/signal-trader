/**
 * Every key the code asks for has to exist, or the screen prints the key.
 *
 * `common.on` shipped as a literal `common.on` on the channel sheet, next to a
 * toggle, in Persian. i18next's default for a missing key is to render the key
 * itself -- there is no error, no warning in production, and nothing that looks
 * broken to a test that only renders one screen.
 *
 * The existing catalogue test compares the two languages against each other, so
 * it cannot see this: a key missing from *both* files is symmetrical and passes.
 * This one compares the catalogue against the source that uses it.
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

import en from '@/shared/i18n/locales/en.json'

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')

/** Every leaf path in the catalogue, dotted. */
function leaves(node: unknown, prefix = ''): string[] {
  if (typeof node !== 'object' || node === null) return [prefix]
  return Object.entries(node).flatMap(([key, value]) =>
    leaves(value, prefix ? `${prefix}.${key}` : key),
  )
}

function sources(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === 'test' ? [] : sources(full)
    if (!/\.tsx?$/.test(entry.name) || /\.test\.tsx?$/.test(entry.name)) return []
    return [full]
  })
}

/**
 * Literal keys only: `c.t('trades.title')`, never `c.t(\`x.${y}\`)`.
 *
 * The interpolated ones are the majority of the risky cases and cannot be
 * checked this way -- they are covered by rendering the screens instead. This
 * catches the plain mistake, which is the one that actually happened.
 */
function literalKeys(text: string): string[] {
  const found = new Set<string>()
  // Comments first. `useCopy`'s own docstring shows `t('trades.title')` as an
  // example, and an example is not a usage.
  text = text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
  for (const match of text.matchAll(/\bc\.tn?\(\s*'([a-zA-Z][\w.]*)'/g)) found.add(match[1])
  for (const match of text.matchAll(/\bt\(\s*'([a-zA-Z][\w.]*)'/g)) found.add(match[1])
  return [...found]
}

describe('the copy keys', () => {
  it('all exist in the catalogue', () => {
    const known = new Set(leaves(en))
    const missing: string[] = []

    for (const file of sources(SRC)) {
      const text = fs.readFileSync(file, 'utf8')
      for (const key of literalKeys(text)) {
        // i18next stores a plural under `key_one` / `key_other`, so the base
        // name that `tn` is called with is never itself a leaf.
        const plural = ['_one', '_other', '_zero', '_two', '_few', '_many']
        const exists =
          known.has(key) ||
          plural.some((suffix) => known.has(key + suffix)) ||
          // A dotted prefix of a real key is a namespace, not a leaf.
          [...known].some((k) => k.startsWith(`${key}.`))
        if (!exists) {
          missing.push(`${path.relative(SRC, file)}: ${key}`)
        }
      }
    }

    expect(missing, 'asked for by the code, absent from the catalogue').toEqual([])
  })

  it('finds keys at all, so a broken matcher cannot pass this file', () => {
    // Without this, a regex that matches nothing makes the test above green
    // forever -- the most comfortable way for a guard like this to die.
    const sample = "const x = c.t('settings.accounts')\nconst y = t('common.save')"
    expect(literalKeys(sample).sort()).toEqual(['common.save', 'settings.accounts'])
  })
})
