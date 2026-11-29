import { lazy, Suspense } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router'
import { AppShell } from '@/components/layout/AppShell'
import { Toaster } from '@/components/ui/sonner'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ThemeProvider } from '@/lib/theme'
import { EmptyState } from '@/components/common'
import { Compass } from 'lucide-react'

// One chunk per page: the first paint only loads the shell and the page you open.
const Home = lazy(() => import('@/pages/Home'))
const Review = lazy(() => import('@/pages/Review'))
const Brands = lazy(() => import('@/pages/Brands'))
const Design = lazy(() => import('@/pages/Design'))
const Assets = lazy(() => import('@/pages/Assets'))
const Pipeline = lazy(() => import('@/pages/Pipeline'))

function NotFound() {
  return (
    <main id="main" className="mx-auto w-full max-w-3xl px-4 py-16">
      <EmptyState icon={Compass} title="Page not found">
        This page does not exist. Use the menu to find your way.
      </EmptyState>
    </main>
  )
}

export default function App() {
  return (
    <ThemeProvider>
      <TooltipProvider delayDuration={300}>
        <BrowserRouter basename="/app">
          <Suspense fallback={<div className="min-h-dvh" aria-busy="true" />}>
            <Routes>
              <Route element={<AppShell />}>
                <Route index element={<Suspense fallback={null}><Home /></Suspense>} />
                <Route path="review" element={<Suspense fallback={null}><Review /></Suspense>} />
                <Route path="brands" element={<Suspense fallback={null}><Brands /></Suspense>} />
                <Route path="design" element={<Suspense fallback={null}><Design /></Suspense>} />
                <Route path="assets" element={<Suspense fallback={null}><Assets /></Suspense>} />
                <Route path="pipeline" element={<Suspense fallback={null}><Pipeline /></Suspense>} />
                <Route path="*" element={<NotFound />} />
              </Route>
            </Routes>
          </Suspense>
        </BrowserRouter>
        <Toaster
          position="bottom-right"
          richColors={false}
          closeButton
          mobileOffset={{ bottom: 'calc(64px + env(safe-area-inset-bottom))' }}
        />
      </TooltipProvider>
    </ThemeProvider>
  )
}
