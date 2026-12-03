/**
 * A labelled text input. The first one in this app, and the reason is the point.
 *
 * Nothing here was typeable until the owner had to add an exchange account:
 * every other control is a switch, a stepper or a choice, because every other
 * setting is a value the system already knows the shape of. A credential is the
 * one thing it cannot offer a list for.
 *
 * **`secret` is not `type="password"` with a nicer name.** It also turns off
 * autocomplete, autocapitalisation, spellcheck and autocorrect. On a phone
 * keyboard those are not cosmetic: autocapitalise silently uppercases the first
 * character of an API key, and the resulting failure is the venue saying
 * "Incorrect apiKey" to a key the owner can see is correct. It cost an
 * afternoon somewhere for everyone who has ever built this screen.
 *
 * **The value is never persisted anywhere by this component.** No draft, no
 * `localStorage`, no query cache. It lives in the parent's state until the
 * request carries it away, which is the shortest life this app can give it.
 */

import { useId } from 'react'

import { cn } from '@/design/cn'

export function Field({
  label,
  value,
  onChange,
  hint,
  placeholder,
  secret = false,
  inputMode,
  autoFocus = false,
  disabled = false,
  className,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  hint?: string
  placeholder?: string
  /** A credential: hidden, and with every helpful keyboard behaviour off. */
  secret?: boolean
  inputMode?: 'text' | 'numeric' | 'tel'
  autoFocus?: boolean
  disabled?: boolean
  className?: string
}) {
  const id = useId()

  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      <label htmlFor={id} className="text-fg-dim text-xs">
        {label}
      </label>
      <input
        id={id}
        type={secret ? 'password' : 'text'}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        disabled={disabled}
        autoFocus={autoFocus}
        inputMode={inputMode}
        // A key is not a word in any language. Left-to-right and unstyled by
        // the document's RTL direction, or the characters are shown in an
        // order nobody can check against what they pasted.
        dir={secret ? 'ltr' : 'auto'}
        autoComplete={secret ? 'off' : undefined}
        autoCorrect={secret ? 'off' : undefined}
        autoCapitalize={secret ? 'none' : undefined}
        spellCheck={secret ? false : undefined}
        className={cn(
          'bg-surface-2 border-line focus:border-accent w-full rounded-md border px-3 py-2.5',
          'text-sm outline-none transition-colors disabled:opacity-50',
          secret && 'tnum text-start',
        )}
      />
      {hint ? <p className="text-fg-faint text-[10px] leading-relaxed">{hint}</p> : null}
    </div>
  )
}
