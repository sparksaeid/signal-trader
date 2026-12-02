/**
 * The server's vocabulary, fetched rather than duplicated.
 *
 * Every enum this UI renders already has its Persian and English sentence in
 * Python -- `domain/deny.py` for the refusals, `notifications/labels.py` for
 * everything else -- because the bot has needed them since phase 6. Copying
 * those tables into TypeScript would give the project two catalogues for one
 * vocabulary, kept in sync by hand, which is the defect it has already named in
 * three other places.
 *
 * So the client holds none of the words. It asks once, caches until the next
 * deploy, and looks a code up when it needs to draw it.
 *
 * **Both languages arrive together.** The payload is a few kilobytes, and it
 * means switching language is a re-render rather than a round trip -- a
 * language switch that waits on the network is a language switch that looks
 * broken.
 *
 * **An unknown code renders as itself.** A server that adds a deny reason
 * before the client has refetched should show `some_new_reason`, which is ugly
 * and true, rather than a blank space where the explanation was.
 */

import { useQuery } from '@tanstack/react-query'

import { api } from '@/shared/api/client'
import type { Language } from '@/shared/i18n'

export interface EnumValue {
  value: string
  fa: string
  en: string
  icon?: string | null
  /**
   * Which half of its enum this value belongs to, when the server splits one.
   *
   * Only `reject_code` carries it today, as `bot` or `message`, and the split
   * is a real decision rather than a styling hint: a rejection grouped `bot`
   * means the message was never read, so nothing about the owner's message
   * needs fixing and sending it again will work once the cause is dealt with.
   * Served rather than hard-coded here for the reason this whole module exists.
   */
  group?: string | null
}

export interface EnumCatalogue {
  generated_at: string
  enums: Record<string, EnumValue[]>
}

export const enumKeys = ['meta', 'enums'] as const

export function useEnums() {
  return useQuery({
    queryKey: enumKeys,
    // The `?v=` is a one-time cache bust and it has to stay.
    //
    // This URL used to be served with `Cache-Control: private, max-age=86400`.
    // A fresh `max-age` response is never revalidated, so its ETag is never
    // compared -- which means every client that fetched the catalogue before
    // that header was corrected is holding it, and will keep holding it, until
    // a day after they last opened the app. They would install a release that
    // adds `reject_code` and still read `llm_unavailable` as itself.
    //
    // A different URL has no cache entry, so the first launch after this ships
    // gets the real vocabulary. The server now sends `no-cache`, so the entry
    // this creates revalidates properly and a future addition needs no second
    // bump.
    queryFn: () => api<EnumCatalogue>('/api/v1/meta/enums?v=2'),
    // These are Python literals. They cannot change without a deploy, and a
    // deploy reloads the app.
    staleTime: Infinity,
    gcTime: Infinity,
  })
}

/**
 * The sentence for one enum value, in one language.
 *
 * Falls back to the raw code rather than to an empty string: a screen that
 * silently omits a refusal reason is a screen that tells the owner their signal
 * was refused and not why.
 */
export function labelFor(
  catalogue: EnumCatalogue | undefined,
  name: string,
  value: string | null | undefined,
  language: Language,
): string {
  if (!value) return ''
  const found = entryFor(catalogue, name, value)
  if (!found) return value
  return language === 'en' ? found.en : found.fa
}

/** The whole catalogue entry, for a caller that needs more than the words. */
export function entryFor(
  catalogue: EnumCatalogue | undefined,
  name: string,
  value: string | null | undefined,
): EnumValue | undefined {
  if (!value) return undefined
  return catalogue?.enums[name]?.find((entry) => entry.value === value)
}

/**
 * Whether a refusal was the bot's rather than the message's.
 *
 * Unknown codes count as the message's: a client that has not refetched the
 * catalogue should not promote something it cannot read into "the bot is
 * broken", which is the louder of the two things this decides.
 */
export function isBotsFault(
  catalogue: EnumCatalogue | undefined,
  code: string | null | undefined,
): boolean {
  return entryFor(catalogue, 'reject_code', code)?.group === 'bot'
}
