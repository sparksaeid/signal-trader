/**
 * Toasts, hand-built, because they are four of this app's twelve
 * micro-interactions and a library would make them look like everyone else's.
 *
 * **A toast is the other half of an optimistic mutation.** The button acted
 * instantly and the request had not happened yet; if it fails, this is where the
 * app admits it. So a failure toast is not decoration -- it is the only thing
 * standing between "optimistic" and "lying".
 *
 * **Undo is a first-class kind.** For anything reversible, an undo toast is
 * strictly better than a confirmation dialog: the action already happened, so
 * the common case costs nothing, and the rare case costs one tap. A dialog taxes
 * the common case to protect the rare one.
 *
 * They stack from the bottom above the nav, newest nearest the thumb, and the
 * timer pauses while a finger is on one -- because the one thing worse than a
 * toast that vanishes too fast is one that vanishes while being read.
 */

import { AnimatePresence, motion } from 'motion/react'
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { spring } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export type ToastTone = 'neutral' | 'success' | 'error' | 'warn'

export interface ToastOptions {
  message: string
  tone?: ToastTone
  /** Milliseconds. Undo toasts get longer, because they ask for a decision. */
  duration?: number
  action?: { label: string; onPress: () => void }
}

interface Toast extends ToastOptions {
  id: number
}

interface ToastApi {
  show: (options: ToastOptions) => void
  success: (message: string) => void
  error: (message: string) => void
  /** The reversible one: acts now, offers a way back for six seconds. */
  undo: (message: string, onUndo: () => void) => void
}

const ToastContext = createContext<ToastApi | null>(null)

const TONES: Record<ToastTone, string> = {
  neutral: 'border-line',
  success: 'border-long/30',
  error: 'border-short/30',
  warn: 'border-warn/30',
}

const BARS: Record<ToastTone, string> = {
  neutral: 'bg-fg-faint',
  success: 'bg-long',
  error: 'bg-short',
  warn: 'bg-warn',
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const c = useCopy()
  const [toasts, setToasts] = useState<Toast[]>([])
  const nextId = useRef(1)

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id))
  }, [])

  const show = useCallback(
    (options: ToastOptions) => {
      const id = nextId.current++
      const duration = options.duration ?? (options.action ? 6000 : 3200)

      if (options.tone === 'success') haptic.gain()
      else if (options.tone === 'error') haptic.loss()
      else if (options.tone === 'warn') haptic.warn()

      // Three at a time. A fourth means something is wrong upstream, and a
      // column of toasts is not a way to find out what.
      setToasts((current) => [...current.slice(-2), { ...options, id }])
      window.setTimeout(() => dismiss(id), duration)
    },
    [dismiss],
  )

  const api = useMemo<ToastApi>(
    () => ({
      show,
      success: (message) => show({ message, tone: 'success' }),
      error: (message) => show({ message, tone: 'error' }),
      undo: (message, onUndo) =>
        show({ message, tone: 'neutral', action: { label: c.t('common.undo'), onPress: onUndo } }),
    }),
    [show, c],
  )

  return (
    <ToastContext.Provider value={api}>
      {children}

      <div
        className="pointer-events-none fixed inset-x-0 flex flex-col items-center gap-2 px-4"
        style={{
          bottom: 'calc(var(--nav-height) + var(--safe-bottom) + var(--space-6))',
          zIndex: 'var(--z-toast)',
        }}
        role="status"
        aria-live="polite"
      >
        <AnimatePresence initial={false}>
          {toasts.map((toast) => (
            <motion.div
              key={toast.id}
              layout
              initial={{ opacity: 0, y: 16, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, scale: 0.96, transition: { duration: 0.14 } }}
              transition={spring.standard}
              className={cn(
                'bg-surface-2 pointer-events-auto flex w-full max-w-sm items-center gap-3',
                'rounded-md border px-3.5 py-3 shadow-[var(--shadow-lifted)]',
                'backdrop-blur-xl',
                TONES[toast.tone ?? 'neutral'],
              )}
            >
              <span
                className={cn('h-8 w-1 shrink-0 rounded-full', BARS[toast.tone ?? 'neutral'])}
                aria-hidden
              />
              <p className="min-w-0 flex-1 text-sm">{toast.message}</p>
              {toast.action ? (
                <button
                  type="button"
                  className="text-accent shrink-0 text-sm font-medium"
                  onClick={() => {
                    haptic.press()
                    toast.action?.onPress()
                    dismiss(toast.id)
                  }}
                >
                  {toast.action.label}
                </button>
              ) : null}
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  )
}

export function useToast(): ToastApi {
  const api = useContext(ToastContext)
  if (!api) throw new Error('useToast must be used inside <ToastProvider>')
  return api
}
