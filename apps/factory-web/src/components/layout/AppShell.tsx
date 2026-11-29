import { useState, type ReactNode } from 'react'
import { NavLink, Outlet, useMatch } from 'react-router'
import {
  Home, Inbox, LogOut, Monitor, Moon, MoreHorizontal, Palette, PanelLeftClose,
  PanelLeftOpen, RotateCw, Sun, Tags, Undo2,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { useTheme, type ThemeMode } from '@/lib/theme'
import { ReviewProvider, useReviewQueue, type CountStatus } from '@/lib/reviewQueue'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupContent, SidebarHeader, SidebarMenu,
  SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarProvider, useSidebar,
} from '@/components/ui/sidebar'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

// Four places: the daily loop (Home, Review), making things (Create), and setup (Brands).
// "All posts" (/pipeline) is reached from Home; old /assets links redirect to Create.
const NAV = [
  { to: '/', label: 'Home', icon: Home, end: true },
  { to: '/review', label: 'Review', icon: Inbox },
  { to: '/design', label: 'Create', icon: Palette },
  { to: '/brands', label: 'Brands', icon: Tags },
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
        'grid size-7 shrink-0 place-items-center rounded-md bg-foreground text-meta font-bold text-background',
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

function ThemeMenu({ inSidebar }: { inSidebar?: boolean }) {
  const { mode, setMode } = useTheme()
  const Icon = THEME_ICON[mode]
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        {inSidebar ? (
          <SidebarMenuButton tooltip="Theme">
            <Icon />
            <span>Theme</span>
          </SidebarMenuButton>
        ) : (
          <Button variant="ghost" size="sm" className="w-full justify-start">
            <Icon />
            <span>Theme</span>
          </Button>
        )}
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

function readOpen(): boolean {
  try {
    return localStorage.getItem('fw-sidebar') !== 'collapsed'
  } catch {
    return true
  }
}

function NavItem({ to, label, icon: Icon, end, count, status }: Count & {
  to: string
  label: string
  icon: typeof Home
  end?: boolean
}) {
  const active = !!useMatch({ path: to, end: !!end })
  const isReview = to === '/review'
  const dot = isReview && (status === 'error' || !!count)
  return (
    <SidebarMenuItem>
      <SidebarMenuButton asChild isActive={active} tooltip={label}>
        <NavLink to={to} end={end} className="relative">
          <Icon aria-hidden="true" />
          <span>{label}</span>
          {dot && (
            <span
              aria-hidden="true"
              className={cn(
                'absolute top-1 right-1 hidden size-2 rounded-full group-data-[collapsible=icon]:block',
                status === 'error' ? 'bg-muted-foreground' : 'bg-primary',
              )}
            />
          )}
        </NavLink>
      </SidebarMenuButton>
      {isReview && <SidebarMenuBadge className="p-0"><CountBadge count={count} status={status} className="ml-0" /></SidebarMenuBadge>}
    </SidebarMenuItem>
  )
}

function CollapseButton() {
  const { open, toggleSidebar } = useSidebar()
  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        onClick={toggleSidebar}
        tooltip={open ? 'Collapse' : 'Expand'}
        aria-label={open ? 'Collapse sidebar' : 'Expand sidebar'}
        aria-pressed={!open}
        className="text-muted-foreground"
      >
        {open ? <PanelLeftClose /> : <PanelLeftOpen />}
        <span>Collapse</span>
      </SidebarMenuButton>
    </SidebarMenuItem>
  )
}

function AppSidebar({ count, status }: Count) {
  const { refresh } = useReviewQueue()
  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <div className="flex h-10 items-center gap-2.5 px-0.5">
          <Mark />
          <span className="text-title font-semibold tracking-tight text-foreground group-data-[collapsible=icon]:hidden">
            Factory
          </span>
        </div>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupContent>
            <nav aria-label="Main">
              <SidebarMenu>
                {NAV.map((n) => (
                  <NavItem key={n.to} to={n.to} label={n.label} icon={n.icon} end={'end' in n} count={count} status={status} />
                ))}
                {status === 'error' && (
                  <SidebarMenuItem>
                    <SidebarMenuButton onClick={refresh} tooltip="Retry review count" aria-label="Retry loading the review count" className="text-muted-foreground">
                      <RotateCw />
                      <span>Retry review count</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                )}
              </SidebarMenu>
            </nav>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter className="border-t border-sidebar-border">
        <SidebarMenu>
          <SidebarMenuItem>
            <ThemeMenu inSidebar />
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton asChild tooltip="Classic view">
              <a href="/creator">
                <Undo2 />
                <span>Classic view</span>
              </a>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton asChild tooltip="Sign out">
              <a href="/logout">
                <LogOut />
                <span>Sign out</span>
              </a>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <CollapseButton />
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  )
}

function MobileNav({ count, status }: Count) {
  const [open, setOpen] = useState(false)
  const main = NAV
  return (
    <>
      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-40 border-t bg-background pb-[env(safe-area-inset-bottom)] md:hidden"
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
                {() => (
                  <>
                    <Icon className="size-5" aria-hidden="true" />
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
            <SheetDescription>Appearance and account.</SheetDescription>
          </SheetHeader>
          <div className="grid gap-1 px-4">
            <a href="/creator" className="flex h-11 items-center gap-3 rounded-md px-3 font-medium hover:bg-accent">
              <Undo2 className="size-[18px] opacity-70" aria-hidden="true" />
              Classic view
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
  const [open, setOpen] = useState(readOpen)
  const { count, status } = useReviewQueue()

  const onOpenChange = (next: boolean) => {
    setOpen(next)
    try {
      localStorage.setItem('fw-sidebar', next ? 'open' : 'collapsed')
    } catch {
      /* ignore */
    }
  }

  return (
    <>
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-foreground focus:px-3 focus:py-2 focus:text-background"
      >
        Skip to content
      </a>
      <SidebarProvider open={open} onOpenChange={onOpenChange} className="min-h-dvh">
        <AppSidebar count={count} status={status} />
        <div className="flex min-w-0 flex-1 flex-col pb-[calc(56px+env(safe-area-inset-bottom))] md:pb-0">
          <Outlet />
        </div>
      </SidebarProvider>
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
    <header className="sticky top-0 z-30 border-b bg-background">
      <div className="mx-auto flex min-h-14 w-full max-w-6xl items-center gap-3 px-4 py-2.5 sm:px-6 lg:px-8">
        <Mark className="md:hidden" />
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-title font-semibold tracking-tight">{title}</h1>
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
