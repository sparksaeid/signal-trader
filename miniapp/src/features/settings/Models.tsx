/**
 * The models that read the messages, and the order they are tried in.
 *
 * **This was configuration and it should not have been.** Provider, model name
 * and both fallbacks lived in environment variables on the box -- so the one
 * credential in this system most likely to need changing in a hurry was the one
 * that needed SSH to change. Everything else the owner holds, they hold from
 * here.
 *
 * The reason it needs changing in a hurry is not hypothetical: Groq refuses
 * roughly one call in twelve from a sanctioned address at the network edge, and
 * Google geo-checks the API key rather than the connection, so a proxy does not
 * reliably rescue Gemini either. Which provider answers changes with the
 * weather.
 *
 * **The list is the setting.** Top is tried first; anything that cannot be
 * reached falls through to the next. That is why this is a reorderable list
 * rather than a "primary" field and a "fallback" field -- there is no natural
 * number of fallbacks, and the pair the settings file offered was one.
 *
 * **Moving a row is two taps, not a drag.** A drag inside a Telegram webview
 * fights the sheet's own scroll and its dismiss gesture, and loses often enough
 * that the owner cannot tell whether the reorder took. Arrows are unglamorous
 * and they work on the first try.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useState } from 'react'

import { Badge } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Field } from '@/components/ui/Field'
import { Sheet } from '@/components/ui/Sheet'
import { EmptyState } from '@/components/ui/States'
import { Card, Row } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { spring } from '@/design/motion'
import { ApiError } from '@/shared/api/client'
import {
  useAddLlmProvider,
  useCheckLlmProvider,
  useDeleteLlmProvider,
  useLlmProviders,
  useReorderLlmProviders,
  useSetLlmKey,
  useUpdateLlmProvider,
} from '@/shared/api/queries'
import type { LlmProvider } from '@/shared/api/types'
import { useCopy } from '@/shared/i18n/useCopy'

function why(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

/**
 * What the last real call to this model reported.
 *
 * Three states, not two. `null` means never checked, which every row that
 * existed before the check did is -- drawing that as a cross would accuse a
 * model that has been working all week of being broken, and drawing it as a
 * tick would be a claim nobody made.
 *
 * This is the thing that was missing: a key this address cannot use looks
 * exactly like one that works, and the difference only surfaces hours later as
 * every signal being refused in a sentence about "the model".
 */
function CheckBadge({ ok }: { ok: boolean | null }) {
  const c = useCopy()
  if (ok === null) return null
  return (
    <Badge tone={ok ? 'long' : 'short'}>
      {c.t(ok ? 'settings.models.answered' : 'settings.models.refused')}
    </Badge>
  )
}

/**
 * The providers offered, and whether each needs a key and a URL.
 *
 * Kept here rather than fetched because it describes *this screen's form*, not
 * the server's state: which fields to draw for a choice. The server's own list
 * of accepted values is the literal in `api/schemas/llm.py`, and the tests hold
 * the two together.
 */
const PROVIDERS: {
  code: LlmProvider['provider']
  needsKey: boolean
  needsUrl: boolean
  placeholder: string
}[] = [
  { code: 'gemini', needsKey: true, needsUrl: false, placeholder: 'gemini-2.0-flash' },
  { code: 'groq', needsKey: true, needsUrl: false, placeholder: 'openai/gpt-oss-120b' },
  { code: 'openrouter', needsKey: true, needsUrl: false, placeholder: 'openai/gpt-oss-20b' },
  { code: 'openai_compat', needsKey: true, needsUrl: true, placeholder: 'gpt-4o-mini' },
  // A local model answers on the machine and has nothing to authenticate with.
  { code: 'ollama', needsKey: false, needsUrl: true, placeholder: 'llama3' },
]

export function ModelsSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  const { data: rows, isLoading } = useLlmProviders()
  const reorder = useReorderLlmProviders()
  const update = useUpdateLlmProvider()
  const remove = useDeleteLlmProvider()

  const [adding, setAdding] = useState(false)
  // The *id*, not the row.
  //
  // Holding the row meant the open sheet was a snapshot taken when it opened:
  // pressing "test" wrote the result, the list refetched, and the sheet went on
  // showing "not tested yet" over a verdict the server already had. Looking the
  // row up on every render means the sheet is the list, and there is no second
  // copy to go stale.
  const [keyingId, setKeyingId] = useState<number | null>(null)
  const [confirming, setConfirming] = useState<number | null>(null)

  // `Array.isArray`, not `?? []`. This is about blast radius rather than about
  // tolerating drift: a list that comes back the wrong shape should draw as
  // empty, not throw and take the whole settings tab down with it -- and the
  // kill switch and the live arm live on that tab. A genuine contract break
  // still shows up as an empty list and a failing test, which is loud enough.
  const providers = Array.isArray(rows) ? rows : []
  const keying = providers.find((row) => row.provider_id === keyingId) ?? null

  const move = (index: number, delta: number) => {
    const next = [...providers]
    const target = index + delta
    if (target < 0 || target >= next.length) return
    haptic.select()
    ;[next[index], next[target]] = [next[target], next[index]]
    reorder.mutate(
      next.map((row) => row.provider_id),
      { onError: (error) => toast.error(why(error, c.t('states.errorBody'))) },
    )
  }

  return (
    <>
      <Sheet
        open={open && !adding && keying === null}
        onClose={onClose}
        title={c.t('settings.models.title')}
        footer={
          <Button block variant="secondary" onClick={() => setAdding(true)}>
            {c.t('settings.models.add')}
          </Button>
        }
      >
        <div className="space-y-4">
          <p className="text-fg-faint px-1 text-[10px] leading-relaxed">
            {c.t('settings.models.intro')}
          </p>

          {isLoading ? null : providers.length === 0 ? (
            // Not an empty list. An owner who has added nothing is not broken:
            // the bot is using the model it was configured with, and saying so
            // is the difference between "set this up" and "you have not
            // overridden this".
            <EmptyState
              title={c.t('settings.models.noneTitle')}
              body={c.t('settings.models.none')}
            />
          ) : (
            <Card>
              <AnimatePresence initial={false}>
                {providers.map((row, index) => (
                  <motion.div
                    key={row.provider_id}
                    layout
                    transition={spring.snappy}
                    exit={{ opacity: 0, height: 0 }}
                  >
                    <Row
                      label={
                        <span className="flex min-w-0 items-center gap-2">
                          {/* The position, because the position is the setting.
                              A list whose order matters and does not say so
                              reads as an arbitrary list. */}
                          <span
                            className={cn(
                              'tnum grid size-5 shrink-0 place-items-center rounded-full text-[10px] font-medium',
                              index === 0 && row.is_enabled
                                ? 'bg-accent text-white'
                                : 'bg-surface-3 text-fg-faint',
                            )}
                          >
                            {c.n(index + 1)}
                          </span>
                          <span className={cn('truncate', !row.is_enabled && 'text-fg-faint')}>
                            {row.label}
                          </span>
                          {!row.is_enabled && <Badge tone="neutral">{c.t('common.off')}</Badge>}
                          <CheckBadge ok={row.last_check_ok} />
                          {row.key_fingerprint === null &&
                            PROVIDERS.find((p) => p.code === row.provider)?.needsKey && (
                              // A provider that cannot authenticate will fail on
                              // its first call. Said here rather than discovered
                              // from a parse that did not happen.
                              <Badge tone="warn">{c.t('settings.models.noKey')}</Badge>
                            )}
                        </span>
                      }
                      hint={`${c.t(`settings.models.provider.${row.provider}`)} · ${row.model}`}
                      value={
                        <span className="flex shrink-0 items-center gap-0.5">
                          <ArrowButton
                            direction="up"
                            disabled={index === 0}
                            label={c.t('settings.models.moveUp')}
                            onClick={() => move(index, -1)}
                          />
                          <ArrowButton
                            direction="down"
                            disabled={index === providers.length - 1}
                            label={c.t('settings.models.moveDown')}
                            onClick={() => move(index, 1)}
                          />
                        </span>
                      }
                      onClick={() => setKeyingId(row.provider_id)}
                    />
                  </motion.div>
                ))}
              </AnimatePresence>
            </Card>
          )}

          {confirming !== null && (
            <motion.div
              initial={{ opacity: 0, y: -4 }}
              animate={{ opacity: 1, y: 0 }}
              transition={spring.snappy}
              className="border-short/40 bg-short-wash space-y-2 rounded-md border p-3"
            >
              <p className="text-short text-xs font-medium">{c.t('settings.models.deleteTitle')}</p>
              <p className="text-fg-dim text-2xs leading-relaxed">
                {c.t('settings.models.deleteBody')}
              </p>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setConfirming(null)}
                  className="flex-1"
                >
                  {c.t('common.cancel')}
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  className="flex-1"
                  onClick={() =>
                    remove.mutate(confirming, {
                      onSuccess: () => {
                        toast.success(c.t('settings.models.deleted'))
                        setConfirming(null)
                      },
                      onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
                    })
                  }
                >
                  {c.t('settings.models.deleteCta')}
                </Button>
              </div>
            </motion.div>
          )}
        </div>
      </Sheet>

      <AddModelSheet open={adding} onClose={() => setAdding(false)} />
      <ModelSheet
        provider={keying}
        onClose={() => setKeyingId(null)}
        onDelete={(id) => {
          setKeyingId(null)
          setConfirming(id)
        }}
        onToggle={(row) =>
          update.mutate(
            { providerId: row.provider_id, patch: { is_enabled: !row.is_enabled } },
            { onError: (error) => toast.error(why(error, c.t('states.errorBody'))) },
          )
        }
      />
    </>
  )
}

function ArrowButton({
  direction,
  disabled,
  label,
  onClick,
}: {
  direction: 'up' | 'down'
  disabled: boolean
  label: string
  onClick: () => void
}) {
  return (
    <motion.button
      type="button"
      aria-label={label}
      disabled={disabled}
      whileTap={disabled ? undefined : { scale: 0.88, transition: { duration: 0 } }}
      transition={spring.snappy}
      onClick={(event) => {
        // The row underneath opens a sheet. Without this, reordering opens it
        // on every tap.
        event.stopPropagation()
        onClick()
      }}
      className={cn(
        'grid size-8 place-items-center rounded-sm transition-colors',
        disabled ? 'text-fg-faint/40' : 'text-fg-dim hover:bg-surface-3 cursor-pointer',
      )}
    >
      <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor">
        <path
          d={direction === 'up' ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'}
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </motion.button>
  )
}

/** One provider: its key, its switch, and the way out. */
function ModelSheet({
  provider,
  onClose,
  onDelete,
  onToggle,
}: {
  provider: LlmProvider | null
  onClose: () => void
  onDelete: (id: number) => void
  onToggle: (row: LlmProvider) => void
}) {
  const c = useCopy()
  const toast = useToast()
  const setKey = useSetLlmKey()
  const check = useCheckLlmProvider()
  const [apiKey, setApiKey] = useState('')

  if (!provider) return null
  const spec = PROVIDERS.find((p) => p.code === provider.provider)

  const submit = () => {
    setKey.mutate(
      { providerId: provider.provider_id, apiKey: apiKey.trim() },
      {
        onSuccess: (saved) => {
          // The rotation re-checks the key, so say what the model answered
          // rather than only that the write succeeded. "Saved" on a key the
          // provider rejects is the sentence that started all this.
          if (saved.last_check_ok === false) {
            toast.error(saved.last_check_error ?? c.t('settings.models.refused'))
          } else {
            toast.success(c.t('settings.models.keySaved'))
          }
          setApiKey('')
          onClose()
        },
        onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
      },
    )
  }

  return (
    <Sheet open onClose={onClose} title={provider.label}>
      <div className="space-y-4">
        <Card>
          <Row
            label={c.t('settings.models.model')}
            value={<span className="text-fg-dim">{provider.model}</span>}
          />
          <Row
            label={c.t('settings.models.enabled')}
            hint={c.t('settings.models.enabledHint')}
            value={
              <Button
                size="sm"
                variant={provider.is_enabled ? 'primary' : 'ghost'}
                onClick={() => onToggle(provider)}
              >
                {c.t(provider.is_enabled ? 'common.on' : 'common.off')}
              </Button>
            }
          />
        </Card>

        {/* What the model itself said, last time it was asked.

            A key that this address cannot use is indistinguishable from one
            that works until a signal arrives, and then the only symptom is
            every message being refused hours later. So the answer is kept, and
            asking again is one tap -- a key geo-blocked today works from
            another address tomorrow, and Groq refuses about one call in twelve
            from a sanctioned one, so "it failed once" is not "it is wrong". */}
        <div className="space-y-2">
          <Card>
            <Row
              label={c.t('settings.models.check')}
              hint={
                provider.last_check_ok === null
                  ? c.t('settings.models.neverChecked')
                  : provider.last_check_ok
                    ? c.t('settings.models.answeredHint')
                    : (provider.last_check_error ?? c.t('settings.models.refused'))
              }
              value={
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={check.isPending}
                  onClick={() =>
                    check.mutate(provider.provider_id, {
                      onSuccess: (result) =>
                        result.ok
                          ? toast.success(c.t('settings.models.answered'))
                          : toast.error(result.detail),
                      onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
                    })
                  }
                >
                  {check.isPending ? c.t('common.saving') : c.t('settings.models.checkCta')}
                </Button>
              }
            />
          </Card>
        </div>

        {spec?.needsKey && (
          <div className="space-y-2">
            <Field
              label={c.t('settings.models.apiKey')}
              hint={
                provider.key_fingerprint
                  ? c.t('settings.models.keySet')
                  : c.t('settings.models.keyMissing')
              }
              value={apiKey}
              onChange={setApiKey}
              secret
            />
            {/* Write-only by construction. There is nothing to pre-fill because
                no endpoint returns a stored key -- not even to the owner who
                set it. */}
            <Button
              block
              variant="primary"
              disabled={apiKey.trim().length < 8 || setKey.isPending}
              onClick={submit}
            >
              {setKey.isPending ? c.t('common.saving') : c.t('settings.models.saveKey')}
            </Button>
          </div>
        )}

        <button
          type="button"
          onClick={() => onDelete(provider.provider_id)}
          className="hover:bg-short-wash w-full cursor-pointer rounded-md px-3 py-2.5 text-start transition-colors"
        >
          <span className="text-short text-xs">{c.t('settings.models.delete')}</span>
        </button>
      </div>
    </Sheet>
  )
}

function AddModelSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  const add = useAddLlmProvider()

  const [provider, setProvider] = useState<LlmProvider['provider']>('gemini')
  const [label, setLabel] = useState('')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')

  const spec = PROVIDERS.find((p) => p.code === provider)
  const complete =
    label.trim() !== '' &&
    model.trim() !== '' &&
    (!spec?.needsKey || apiKey.trim().length >= 8) &&
    (!spec?.needsUrl || baseUrl.trim() !== '')

  const reset = () => {
    setLabel('')
    setModel('')
    setBaseUrl('')
    setApiKey('')
  }

  const submit = () => {
    add.mutate(
      {
        label: label.trim(),
        provider,
        model: model.trim(),
        base_url: spec?.needsUrl ? baseUrl.trim() : null,
        api_key: spec?.needsKey ? apiKey.trim() : null,
      },
      {
        onSuccess: (saved) => {
          // Saving asks the model to answer, once. It is saved either way --
          // the owner's typing is not thrown away and the reason may be a rate
          // limit that clears -- but a model that did not answer is saved
          // switched off, and that has to be said out loud rather than left to
          // be discovered from a toggle nobody looked at.
          if (saved.last_check_ok === false) {
            toast.error(saved.last_check_error ?? c.t('settings.models.addedButOff'))
          } else {
            toast.success(c.t('settings.models.added'))
          }
          reset()
          onClose()
        },
        onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
      },
    )
  }

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={c.t('settings.models.addTitle')}
      footer={
        <Button block variant="primary" disabled={!complete || add.isPending} onClick={submit}>
          {add.isPending ? c.t('common.saving') : c.t('settings.models.addCta')}
        </Button>
      }
    >
      <div className="space-y-4">
        <div className="space-y-1.5">
          <p className="text-fg-dim text-xs">{c.t('settings.models.providerLabel')}</p>
          {/* A list rather than chips: five options with a sentence each do not
              fit on a phone as a chip row, and the sentence is what tells the
              owner which one they want. */}
          <Card>
            {PROVIDERS.map((item) => (
              <Row
                key={item.code}
                label={c.t(`settings.models.provider.${item.code}`)}
                hint={c.t(`settings.models.providerHint.${item.code}`)}
                onClick={() => {
                  setProvider(item.code)
                  if (label.trim() === '') setLabel(c.t(`settings.models.provider.${item.code}`))
                }}
                value={
                  item.code === provider ? <Badge tone="accent">{c.t('common.on')}</Badge> : null
                }
              />
            ))}
          </Card>
        </div>

        <Field label={c.t('settings.models.label')} value={label} onChange={setLabel} />
        <Field
          label={c.t('settings.models.model')}
          hint={c.t('settings.models.modelHint', { example: spec?.placeholder ?? '' })}
          value={model}
          onChange={setModel}
        />
        {spec?.needsUrl && (
          <Field label={c.t('settings.models.baseUrl')} value={baseUrl} onChange={setBaseUrl} />
        )}
        {spec?.needsKey && (
          <Field label={c.t('settings.models.apiKey')} value={apiKey} onChange={setApiKey} secret />
        )}

        <p className="text-fg-faint text-[10px] leading-relaxed">
          {c.t('settings.models.addNote')}
        </p>
      </div>
    </Sheet>
  )
}
