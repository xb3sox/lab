import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App'
import { setTransport } from '@/lib/api'

async function start() {
  // `--mode mock` (npm run dev:mock / build:mock) or VITE_MOCK=1: fake data, no network. Replaced at
  // build time, so a normal build drops this branch and the mock module entirely.
  if (import.meta.env.MODE === 'mock' || import.meta.env.VITE_MOCK === '1') {
    const { mockFetch } = await import('./mock')
    setTransport(mockFetch)
  }
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
}

void start()
