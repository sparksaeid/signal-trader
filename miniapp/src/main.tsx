import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import './index.css'
import '@/shared/i18n'

import { App } from '@/App'
import { Providers } from '@/app/providers'
import { watchTheme } from '@/app/theme'
import { initTelegram } from '@/shared/telegram'

initTelegram()
watchTheme()

const root = document.getElementById('root')
if (!root) throw new Error('#root is missing from index.html')

createRoot(root).render(
  <StrictMode>
    <Providers>
      <App />
    </Providers>
  </StrictMode>,
)
