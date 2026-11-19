import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardAction,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { stats } from "@/data/lab"

export function StatsCards() {
  return (
    <div className="grid gap-4 sm:grid-cols-3" data-testid="stats">
      {stats.map((stat) => (
        <Card key={stat.label}>
          <CardHeader>
            <CardDescription>{stat.label}</CardDescription>
            <CardTitle className="text-3xl tabular-nums">
              {stat.value}
            </CardTitle>
            <CardAction>
              <Badge variant="secondary">{stat.note}</Badge>
            </CardAction>
          </CardHeader>
        </Card>
      ))}
    </div>
  )
}
