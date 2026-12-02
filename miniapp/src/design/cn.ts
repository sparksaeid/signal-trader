/**
 * Class merging, so a caller's override actually wins.
 *
 * `clsx` alone concatenates, which means a component's own `px-4` and a caller's
 * `px-6` both end up in the class list and CSS source order decides -- silently,
 * and differently after a build. `tailwind-merge` resolves the conflict by
 * keeping the last one, which is the one the caller asked for.
 */

import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs))
}
