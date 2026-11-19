export type TrafficPoint = {
  day: string
  requests: number
}

export type MonitorStatus = "up" | "degraded"

export type Monitor = {
  name: string
  url: string
  status: MonitorStatus
}

export type Stat = {
  label: string
  value: string
  note: string
}

export const traffic: TrafficPoint[] = [
  { day: "Mon", requests: 412 },
  { day: "Tue", requests: 638 },
  { day: "Wed", requests: 574 },
  { day: "Thu", requests: 801 },
  { day: "Fri", requests: 742 },
  { day: "Sat", requests: 318 },
  { day: "Sun", requests: 265 },
]

export const monitors: Monitor[] = [
  { name: "caddy", url: "lab.internal", status: "up" },
  { name: "n8n", url: "n8n.lab.internal", status: "up" },
  { name: "garage", url: "garage.lab.internal", status: "degraded" },
]

export const stats: Stat[] = [
  { label: "Containers", value: "23", note: "22 up, 1 degraded" },
  { label: "Sites", value: "13", note: "all live" },
  { label: "Critical CVEs", value: "145", note: "107 fixable" },
]
