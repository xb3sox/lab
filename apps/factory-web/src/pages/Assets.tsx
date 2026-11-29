import { useState } from 'react'
import { Link, Navigate } from 'react-router'
import { Boxes, Film, Palette } from 'lucide-react'
import { api } from '@/lib/api'
import { useResource } from '@/lib/hooks'
import type { AssetRow } from '@/lib/types'
import { BrandBadge, EmptyState, ErrorState } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'

type Status = AssetRow['status']
const LABEL: Record<Status, string> = { approved: 'Ready to use', pending: 'Waiting', rejected: 'Rejected' }
const EMPTY: Record<Status, string> = {
  approved: 'No designs ready to use yet',
  pending: 'Nothing waiting for review',
  rejected: 'Nothing rejected',
}
const VIDEO = /\.(mp4|webm|mov)$/i

function describe(prompt: string): string {
  const m = /^\[design:(\w+)\]\s*(.*)$/.exec(prompt)
  if (!m) return prompt
  return `${m[1] === 'photo' ? 'Photo' : 'Bold'} design: ${m[2].replace(/\*/g, '').replace(' | ', ' — ')}`
}

function AssetTable({ status }: { status: Status }) {
  const { data, error, loading, reload } = useResource(() => api.assets(status))
  if (error && !data) return <ErrorState message={error.message} onRetry={reload} />
  if (loading && !data) return <Skeleton className="h-80 rounded-xl" />
  if (!data?.length) {
    return (
      <EmptyState
        icon={Boxes}
        title={EMPTY[status]}
        action={
          <Button variant="outline" asChild>
            <Link to="/design">
              <Palette /> Make a design
            </Link>
          </Button>
        }
      >
        Designs and generated images show up here.
      </EmptyState>
    )
  }
  return (
    <Card className="gap-0 overflow-hidden py-0">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-20 pl-4">Preview</TableHead>
            <TableHead>Brand</TableHead>
            <TableHead className="hidden md:table-cell">What it is</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {data.map((a) => (
            <TableRow key={a.id}>
              <TableCell className="pl-4">
                <a href={a.url} target="_blank" rel="noreferrer" className="block size-12 overflow-hidden rounded-md bg-muted ring-1 ring-border" aria-label={`Open image ${a.id}`}>
                  {VIDEO.test(a.file) ? (
                    <span className="grid size-full place-items-center text-muted-foreground"><Film className="size-4" aria-hidden="true" /></span>
                  ) : (
                    <img src={a.url} alt="" loading="lazy" className="size-full object-cover" />
                  )}
                </a>
              </TableCell>
              <TableCell><BrandBadge name={a.brand} /></TableCell>
              <TableCell className="hidden max-w-md truncate text-muted-foreground md:table-cell" title={a.prompt}>
                {describe(a.prompt)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  )
}

/** "Past designs" view inside Create: every image and design, by review status. */
export function PastDesigns() {
  const [status, setStatus] = useState<Status>('approved')
  return (
    <>
      <Tabs value={status} onValueChange={(v) => setStatus(v as Status)} className="mb-5">
        <TabsList variant="line" aria-label="Show">
          {(['approved', 'pending', 'rejected'] as Status[]).map((s) => (
            <TabsTrigger key={s} value={s}>{LABEL[s]}</TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      <AssetTable key={status} status={status} />
    </>
  )
}

/** Old address: Assets now lives in Create → Past designs. */
export default function AssetsPage() {
  return <Navigate to="/design?view=past" replace />
}
