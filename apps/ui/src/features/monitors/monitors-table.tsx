import { useState } from "react"

import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardAction,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { monitors as seedMonitors, type Monitor } from "@/data/lab"
import { AddMonitorDialog } from "@/features/monitors/add-monitor-dialog"

export function MonitorsTable() {
  const [monitors, setMonitors] = useState<Monitor[]>(seedMonitors)

  return (
    <Card>
      <CardHeader>
        <CardTitle>Monitors</CardTitle>
        <CardAction>
          <AddMonitorDialog
            names={monitors.map((monitor) => monitor.name)}
            onAdd={(monitor) => setMonitors((all) => [...all, monitor])}
          />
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
                <TableCell className="text-muted-foreground">
                  {monitor.url}
                </TableCell>
                <TableCell className="text-right">
                  <Badge
                    variant={
                      monitor.status === "up" ? "secondary" : "destructive"
                    }
                  >
                    {monitor.status}
                  </Badge>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  )
}
