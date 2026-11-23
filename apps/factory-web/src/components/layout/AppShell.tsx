import { useState, type ReactNode } from 'react'
import { NavLink, Outlet } from 'react-router'
import {
  Boxes, Columns3, Home, Inbox, LogOut, Monitor, Moon, MoreHorizontal, Palette, PanelLeftClose,
  PanelLeftOpen, RotateCw, Sun, Tags, Undo2,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { useTheme, type ThemeMode } from '@/lib/theme'
import { ReviewProvider, useReviewQueue, type CountStatus } from '@/lib/reviewQueue'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

const NAV = [
  { to: '/', label: 'Home', icon: Home, end: true },
  { to: '/review', label: 'Review', icon: Inbox },
  { to: '/brands', label: 'Brands', icon: Tags },
  { to: '/design', label: 'Design', icon: Palette },
  { to: '/assets', label: 'Assets', icon: Boxes },
  { to: '/pipeline', label: 'Pipeline', icon: Columns3 },
] as const

/** Review count shared with the Review page and Home (one fetch, see lib/reviewQueue). */
export const useReviewCount = () => {
  const { count, status, refresh } = useReviewQueue()
  return { count, status, refresh }
}

type Count = { count: number | null; status: CountStatus }

function Mark({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'grid size-7 shrink-0 place-items-center rounded-lg bg-brand text-[13px] font-extrabold text-[#18200a] shadow-[inset_0_-1px_0_rgba(0,0,0,.12)]',
        className,
      )}
    >
      F
    </span>
  )
}

const UNKNOWN_LABEL = 'Review count unavailable'

function CountBadge({ count, status, className }: Count & { className?: string }) {
  const base = 'ml-auto min-w-5 rounded-full px-1.5 text-center text-[11px] leading-5 font-semibold tabular-nums'
  if (status === 'error') {
    return (
      <span role="img" aria-label={UNKNOWN_LABEL} title={UNKNOWN_LABEL} className={cn(base, 'bg-muted text-muted-foreground', className)}>
        ?
      </span>
    )
  }
  if (!count) return null
  return (
    <span className={cn(base, 'bg-primary text-primary-foreground', className)}>
      {count > 99 ? '99+' : count}
      <span className="sr-only"> waiting</span>
    </span>
  )
}

const THEME_ICON: Record<ThemeMode, typeof Sun> = { light: Sun, dark: Moon, system: Monitor }

function ThemeMenu({ compact }: { compact?: boolean }) {
  const { mode, setMode } = useTheme()
  const Icon = THEME_ICON[mode]
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size={compact ? 'icon' : 'sm'} className={cn(!compact && 'w-full justify-start')} aria-label="Theme">
          <Icon />
          {!compact && <span>Theme</span>}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="w-44">
        <DropdownMenuLabel>Appearance</DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuRadioGroup value={mode} onValueChange={(v) => setMode(v as ThemeMode)}>
          <DropdownMenuRadioItem value="system">System</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="light">Light</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="dark">Dark</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function readCollapsed(): boolean {
  try {
    return localStorage.getItem('fw-sidebar') === 'collapsed'
  } catch {
    return false
  }
}

function Sidebar({ collapsed, onToggle, count, status }: Count & { collapsed: boolean; onToggle: () => void }) {
  const { refresh } = useReviewQueue()
  return (
    <aside
      className={cn(
        'sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width] duration-200 md:flex',
        collapsed ? 'w-[68px]' : 'w-60',
      )}
    >
      <div className={cn('flex h-14 items-center gap-2.5 px-4', collapsed && 'justify-center px-0')}>
        <Mark />
        {!collapsed && <span className="text-[15px] font-semibold tracking-tight text-foreground">Factory</span>}
      </div>
      <nav aria-label="Main" className="flex flex-1 flex-col gap-0.5 px-3 pt-2">
        {NAV.map(({ to, label, icon: Icon, ...rest }) => {
          const link = (
            <NavLink
              key={to}
              to={to}
              end={'end' in rest}
              className={({ isActive }) =>
                cn(
                  'group relative flex h-9 items-center gap-3 rounded-md px-2.5 text-[13.5px] font-medium transition-colors',
                  'hover:bg-accent hover:text-foreground',
                  isActive ? 'bg-accent text-foreground' : 'text-sidebar-foreground/80',
                  collapsed && 'justify-center px-0',
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className={cn('size-[18px] shrink-0', isActive ? 'text-brand-ink' : 'opacity-70')} aria-hidden="true" />
                  {collapsed ? <span className="sr-only">{label}</span> : <span>{label}</span>}
                  {to === '/review' && !collapsed && <CountBadge count={count} status={status} />}
                  {to === '/review' && collapsed && (status === 'error' || count) ? (
                    <>
                      <span className={cn('absolute top-1.5 right-3 size-2 rounded-full', status === 'error' ? 'bg-muted-foreground' : 'bg-primary')} aria-hidden="true" />
                      {status === 'error' && <span className="sr-only"> ({UNKNOWN_LABEL})</span>}
                    </>
                  ) : null}
                </>
              )}
            </NavLink>
          )
          return collapsed ? (
            <Tooltip key={to}>
              <TooltipTrigger asChild>{link}</TooltipTrigger>
              <TooltipContent side="right">{label}</TooltipContent>
            </Tooltip>
          ) : (
            link
          )
        })}
        {status === 'error' && (
          <Button
            variant="ghost"
            size={collapsed ? 'icon' : 'sm'}
            className={cn('text-muted-foreground', !collapsed && 'w-full justify-start')}
            onClick={refresh}
            aria-label="Retry loading the review count"
          >
            <RotateCw />
            {!collapsed && <span>Retry review count</span>}
          </Button>
        )}
      </nav>
      <div className={cn('flex flex-col gap-0.5 border-t border-sidebar-border p-3', collapsed && 'items-center')}>
        <ThemeMenu compact={collapsed} />
        <Button variant="ghost" size={collapsed ? 'icon' : 'sm'} className={cn(!collapsed && 'w-full justify-start')} asChild>
          <a href="/creator" aria-label={collapsed ? 'Old pages' : undefined}>
            <Undo2 />
            {!collapsed && <span>Old pages</span>}
          </a>
        </Button>
        <Button variant="ghost" size={collapsed ? 'icon' : 'sm'} className={cn(!collapsed && 'w-full justify-start')} asChild>
          <a href="/logout" aria-label={collapsed ? 'Sign out' : undefined}>
            <LogOut />
            {!collapsed && <span>Sign out</span>}
          </a>
        </Button>
        <Button
          variant="ghost"
          size={collapsed ? 'icon' : 'sm'}
          className={cn('text-muted-foreground', !collapsed && 'w-full justify-start')}
          onClick={onToggle}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-pressed={collapsed}
        >
          {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
          {!collapsed && <span>Collapse</span>}
        </Button>
      </div>
    </aside>
  )
}

function MobileNav({ count, status }: Count) {
  const [open, setOpen] = useState(false)
  const main = NAV.slice(0, 4)
  return (
    <>
      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-40 border-t bg-background/90 pb-[env(safe-area-inset-bottom)] backdrop-blur-md md:hidden"
      >
        <ul className="grid grid-cols-5">
          {main.map(({ to, label, icon: Icon, ...rest }) => (
            <li key={to}>
              <NavLink
                to={to}
                end={'end' in rest}
                className={({ isActive }) =>
                  cn(
                    'relative flex h-14 flex-col items-center justify-center gap-0.5 text-[11px] font-medium',
                    isActive ? 'text-foreground' : 'text-muted-foreground',
                  )
                }
              >
                {({ isActive }) => (
                  <>
                    <Icon className={cn('size-5', isActive && 'text-brand-ink')} aria-hidden="true" />
                    {label}
                    {to === '/review' && status === 'error' ? (
                      <span
                        role="img"
                        aria-label={UNKNOWN_LABEL}
                        className="absolute top-1.5 left-[calc(50%+6px)] min-w-4 rounded-full bg-muted px-1 text-[10px] leading-4 font-semibold text-muted-foreground"
                      >
                        ?
                      </span>
                    ) : to === '/review' && count ? (
                      <span className="absolute top-1.5 left-[calc(50%+6px)] min-w-4 rounded-full bg-primary px-1 text-[10px] leading-4 font-semibold text-primary-foreground">
                        {count > 99 ? '99+' : count}
                        <span className="sr-only"> waiting</span>
                      </span>
                    ) : null}
                  </>
                )}
              </NavLink>
            </li>
          ))}
          <li>
            <button
              type="button"
              onClick={() => setOpen(true)}
              className="flex h-14 w-full flex-col items-center justify-center gap-0.5 text-[11px] font-medium text-muted-foreground"
            >
              <MoreHorizontal className="size-5" aria-hidden="true" />
              More
            </button>
          </li>
        </ul>
      </nav>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="bottom" className="rounded-t-2xl pb-[calc(env(safe-area-inset-bottom)+16px)]">
          <SheetHeader>
            <SheetTitle>More</SheetTitle>
            <SheetDescription>Everything else in the factory.</SheetDescription>
          </SheetHeader>
          <div className="grid gap-1 px-4">
            {NAV.slice(4).map(({ to, label, icon: Icon }) => (
              <NavLink key={to} to={to} onClick={() => setOpen(false)} className="flex h-11 items-center gap-3 rounded-md px-3 font-medium hover:bg-accent">
                <Icon className="size-[18px] opacity-70" aria-hidden="true" />
                {label}
              </NavLink>
            ))}
            <a href="/creator" className="flex h-11 items-center gap-3 rounded-md px-3 font-medium hover:bg-accent">
              <Undo2 className="size-[18px] opacity-70" aria-hidden="true" />
              Old pages
            </a>
            <a href="/logout" className="flex h-11 items-center gap-3 rounded-md px-3 font-medium hover:bg-accent">
              <LogOut className="size-[18px] opacity-70" aria-hidden="true" />
              Sign out
            </a>
            <div className="px-1 pt-1">
              <ThemeMenu />
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </>
  )
}

function Shell() {
  const [collapsed, setCollapsed] = useState(readCollapsed)
  const { count, status } = useReviewQueue()

  const toggle = () =>
    setCollapsed((c) => {
      try {
        localStorage.setItem('fw-sidebar', c ? 'open' : 'collapsed')
      } catch {
        /* ignore */
      }
      return !c
    })

  return (
    <>
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-foreground focus:px-3 focus:py-2 focus:text-background"
      >
        Skip to content
      </a>
      <div className="flex min-h-dvh">
        <Sidebar collapsed={collapsed} onToggle={toggle} count={count} status={status} />
        <div className="flex min-w-0 flex-1 flex-col pb-[calc(56px+env(safe-area-inset-bottom))] md:pb-0">
          <Outlet />
        </div>
      </div>
      <MobileNav count={count} status={status} />
    </>
  )
}

export function AppShell() {
  return (
    <ReviewProvider>
      <Shell />
    </ReviewProvider>
  )
}

/** Sticky page bar: title, optional subtitle and the page's primary action. */
export function TopBar({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="sticky top-0 z-30 border-b bg-background/85 backdrop-blur-md">
      <div className="mx-auto flex min-h-14 w-full max-w-6xl items-center gap-3 px-4 py-2.5 sm:px-6 lg:px-8">
        <Mark className="md:hidden" />
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-[15px] font-semibold tracking-tight">{title}</h1>
          {subtitle && <p className="truncate text-xs text-muted-foreground">{subtitle}</p>}
        </div>
        {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
      </div>
    </header>
  )
}

export function Page({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <main id="main" tabIndex={-1} className={cn('mx-auto w-full max-w-6xl flex-1 px-4 py-6 outline-none sm:px-6 lg:px-8 lg:py-8', className)}>
      {children}
    </main>
  )
}
