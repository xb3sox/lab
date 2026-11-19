import { Toaster } from "@/components/ui/sonner"
import { ThemeToggle } from "@/components/theme-toggle"
import { StatsCards } from "@/features/metrics/stats-cards"
import { TrafficChart } from "@/features/metrics/traffic-chart"
import { MonitorsTable } from "@/features/monitors/monitors-table"

export function App() {
  return (
    <div className="mx-auto flex min-h-svh w-full max-w-5xl flex-col gap-6 p-6">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Lab</h1>
          <p className="text-sm text-muted-foreground">
            Service health at a glance · sample data.
          </p>
        </div>
        <ThemeToggle />
      </header>

      <StatsCards />
      <TrafficChart />
      <MonitorsTable />

      <Toaster position="bottom-right" />
    </div>
  )
}

export default App
