import { useState } from "react"
import { Bar, BarChart, CartesianGrid, XAxis } from "recharts"
import { MoonIcon, PlusIcon, SunIcon } from "lucide-react"
import { toast } from "sonner"

import { useTheme } from "@/components/theme-provider"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Toaster } from "@/components/ui/sonner"

const traffic = [
  { day: "Mon", requests: 412 },
  { day: "Tue", requests: 638 },
  { day: "Wed", requests: 574 },
  { day: "Thu", requests: 801 },
  { day: "Fri", requests: 742 },
  { day: "Sat", requests: 318 },
  { day: "Sun", requests: 265 },
]

const chartConfig = {
  requests: { label: "Requests", color: "var(--chart-1)" },
} satisfies ChartConfig

const monitors = [
  { name: "caddy", url: "lab.internal", status: "up" },
  { name: "n8n", url: "n8n.lab.internal", status: "up" },
  { name: "garage", url: "garage.lab.internal", status: "degraded" },
]

export function App() {
  const { theme, setTheme } = useTheme()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState("")
  const [error, setError] = useState("")

  function addMonitor(event: React.FormEvent) {
    event.preventDefault()
    if (!name.trim()) {
      setError("Name is required.")
      return
    }
    setError("")
    setName("")
    setOpen(false)
    toast.success(`Monitor "${name.trim()}" queued.`)
  }

  return (
    <div className="mx-auto flex min-h-svh w-full max-w-5xl flex-col gap-6 p-6">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Lab</h1>
          <p className="text-sm text-muted-foreground">Service health at a glance.</p>
        </div>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Toggle theme"
          onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
        >
          {theme === "dark" ? <SunIcon /> : <MoonIcon />}
        </Button>
      </header>

      <div className="grid gap-4 sm:grid-cols-3">
        {[
          { label: "Containers", value: "23", note: "all healthy" },
          { label: "Sites", value: "13", note: "13 vhosts live" },
          { label: "Critical CVEs", value: "145", note: "107 fixable" },
        ].map((stat) => (
          <Card key={stat.label}>
            <CardHeader>
              <CardDescription>{stat.label}</CardDescription>
              <CardTitle className="text-3xl tabular-nums">{stat.value}</CardTitle>
              <CardAction>
                <Badge variant="secondary">{stat.note}</Badge>
              </CardAction>
            </CardHeader>
          </Card>
        ))}
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Requests</CardTitle>
          <CardDescription>Last 7 days, all vhosts.</CardDescription>
        </CardHeader>
        <CardContent>
          <ChartContainer config={chartConfig} className="h-52 w-full">
            <BarChart data={traffic}>
              <CartesianGrid vertical={false} />
              <XAxis dataKey="day" tickLine={false} axisLine={false} tickMargin={8} />
              <ChartTooltip content={<ChartTooltipContent />} />
              <Bar dataKey="requests" fill="var(--color-requests)" radius={4} />
            </BarChart>
          </ChartContainer>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Monitors</CardTitle>
          <CardAction>
            <Button size="sm" onClick={() => setOpen(true)}>
              <PlusIcon data-icon="inline-start" />
              Add
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>URL</TableHead>
                <TableHead className="text-right">Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {monitors.map((monitor) => (
                <TableRow key={monitor.name}>
                  <TableCell className="font-medium">{monitor.name}</TableCell>
                  <TableCell className="text-muted-foreground">{monitor.url}</TableCell>
                  <TableCell className="text-right">
                    <Badge variant={monitor.status === "up" ? "secondary" : "destructive"}>
                      {monitor.status}
                    </Badge>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add monitor</DialogTitle>
            <DialogDescription>Name it, check the URL, save.</DialogDescription>
          </DialogHeader>
          <form id="add-monitor" onSubmit={addMonitor}>
            <FieldGroup>
              <Field data-invalid={!!error}>
                <FieldLabel htmlFor="monitor-name">Name</FieldLabel>
                <Input
                  id="monitor-name"
                  value={name}
                  aria-invalid={!!error}
                  placeholder="pi-hole"
                  onChange={(event) => setName(event.target.value)}
                />
                {error ? (
                  <FieldError>{error}</FieldError>
                ) : (
                  <FieldDescription>Lowercase, no spaces.</FieldDescription>
                )}
              </Field>
            </FieldGroup>
          </form>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" form="add-monitor">
              Save
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Toaster position="bottom-right" />
    </div>
  )
}

export default App
