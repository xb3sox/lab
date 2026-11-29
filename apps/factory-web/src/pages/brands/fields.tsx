import { useId, useState, type ReactNode } from 'react'
import { Check, Plus, X } from 'lucide-react'
import { networkLabel } from '@/lib/format'
import type { Mix, MixKey, Network } from '@/lib/types'
import { NETWORKS, PUBLISHABLE } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Slider } from '@/components/ui/slider'
import { MIX_KEYS, mixTotal, rebalance } from './brandForm'

/** Label + control + help + inline error, wired with aria-describedby. */
export function Field({
  id,
  label,
  help,
  error,
  children,
  className,
}: {
  id: string
  label: ReactNode
  help?: ReactNode
  error?: string
  children: (aria: { id: string; 'aria-describedby'?: string; 'aria-invalid'?: true }) => ReactNode
  className?: string
}) {
  const helpId = help ? `${id}-help` : undefined
  const errId = error ? `${id}-err` : undefined
  const describedBy = [errId, helpId].filter(Boolean).join(' ') || undefined
  return (
    <div className={cn('grid gap-1.5', className)}>
      <Label htmlFor={id}>{label}</Label>
      {children({ id, 'aria-describedby': describedBy, 'aria-invalid': error ? true : undefined })}
      {error && (
        <p id={errId} className="text-meta font-medium text-destructive">
          {error}
        </p>
      )}
      {help && (
        <p id={helpId} className="text-xs text-muted-foreground">
          {help}
        </p>
      )}
    </div>
  )
}

export function TagInput({
  id,
  value,
  onChange,
  max = 5,
  maxLength = 60,
  placeholder,
  describedBy,
  invalid,
}: {
  id: string
  value: string[]
  onChange: (v: string[]) => void
  max?: number
  maxLength?: number
  placeholder?: string
  describedBy?: string
  invalid?: boolean
}) {
  const [draft, setDraft] = useState('')
  const full = value.length >= max
  function add(raw: string) {
    const t = raw.trim().slice(0, maxLength)
    if (!t || full || value.some((v) => v.toLowerCase() === t.toLowerCase())) return
    onChange([...value, t])
    setDraft('')
  }
  return (
    <div
      className={cn(
        'flex min-h-10 flex-wrap items-center gap-1.5 rounded-md border border-input bg-transparent p-1.5 shadow-xs focus-within:ring-[3px] focus-within:ring-ring/50 dark:bg-input/30',
        invalid && 'border-destructive',
      )}
    >
      <ul className="contents" aria-label="Topics">
        {value.map((t) => (
          <li key={t} className="inline-flex h-7 items-center gap-1 rounded-md bg-secondary pr-0.5 pl-2 text-meta font-medium">
            {t}
            <button
              type="button"
              onClick={() => onChange(value.filter((v) => v !== t))}
              className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-background hover:text-foreground"
              aria-label={`Remove ${t}`}
            >
              <X className="size-3.5" aria-hidden="true" />
            </button>
          </li>
        ))}
      </ul>
      <input
        id={id}
        value={draft}
        disabled={full}
        maxLength={maxLength}
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ',') {
            e.preventDefault()
            add(draft)
          } else if (e.key === 'Backspace' && !draft && value.length) {
            onChange(value.slice(0, -1))
          }
        }}
        onBlur={() => add(draft)}
        placeholder={full ? `${max} of ${max} added` : placeholder}
        className="h-7 min-w-32 flex-1 bg-transparent px-1.5 text-sm outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed"
      />
    </div>
  )
}

export function NetworkChips({
  value,
  onChange,
  labelledBy,
  describedBy,
  invalid,
}: {
  value: Network[]
  onChange: (v: Network[]) => void
  labelledBy: string
  describedBy?: string
  invalid?: boolean
}) {
  return (
    <div
      role="group"
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      data-invalid={invalid || undefined}
      className="flex flex-wrap gap-2"
    >
      {NETWORKS.filter((n) => PUBLISHABLE.includes(n) || value.includes(n)).map((n) => {
        const on = value.includes(n)
        return (
          <button
            key={n}
            type="button"
            aria-pressed={on}
            onClick={() => onChange(on ? value.filter((v) => v !== n) : [...value, n])}
            className={cn(
              'inline-flex h-10 items-center gap-1.5 rounded-full border px-3.5 text-sm font-medium transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring',
              on ? 'border-primary bg-primary text-primary-foreground' : 'bg-background hover:bg-accent',
            )}
          >
            {on && <Check className="size-3.5" aria-hidden="true" />}
            {networkLabel(n)}
          </button>
        )
      })}
    </div>
  )
}

const MIX_LABEL: Record<MixKey, { label: string; hint: string }> = {
  design: { label: 'Designs', hint: 'image posts with your brand look' },
  reel: { label: 'Reels', hint: 'short videos' },
  text: { label: 'Text posts', hint: 'words only' },
}

/** Three linked sliders: moving one moves the others so the total is always 100%. */
export function MixSliders({ value, onChange, error }: { value: Mix; onChange: (m: Mix) => void; error?: string }) {
  const base = useId()
  const total = mixTotal(value)
  return (
    <fieldset className="grid gap-4">
      <legend className="mb-1 text-sm font-medium">Content mix</legend>
      {MIX_KEYS.map((k) => (
        <div key={k} className="grid gap-2">
          <div className="flex items-baseline justify-between">
            <span id={`${base}-${k}`} className="text-meta font-medium">
              {MIX_LABEL[k].label} <span className="font-normal text-muted-foreground">· {MIX_LABEL[k].hint}</span>
            </span>
            <output className="text-meta font-semibold tabular-nums" aria-live="polite">
              {value[k]}%
            </output>
          </div>
          <Slider
            value={[value[k]]}
            min={0}
            max={100}
            step={5}
            onValueChange={([v]) => onChange(rebalance(value, k, v))}
            thumbLabel={`${MIX_LABEL[k].label} share`}
          />
        </div>
      ))}
      <div className="flex h-2 overflow-hidden rounded-full bg-muted" aria-hidden="true">
        <div className="bg-primary" style={{ width: `${value.design}%` }} />
        <div className="bg-primary/55" style={{ width: `${value.reel}%` }} />
        <div className="bg-primary/25" style={{ width: `${value.text}%` }} />
      </div>
      <p className={cn('text-xs', error || total !== 100 ? 'font-medium text-destructive' : 'text-muted-foreground')} role={error ? 'alert' : undefined}>
        {error ?? `Total ${total}% · moving one slider adjusts the others.`}
      </p>
    </fieldset>
  )
}

export function DateList({ id, value, onChange, describedBy }: { id: string; value: string[]; onChange: (v: string[]) => void; describedBy?: string }) {
  const [draft, setDraft] = useState('')
  const add = () => {
    if (draft && !value.includes(draft)) onChange([...value, draft].sort())
    setDraft('')
  }
  return (
    <div className="grid gap-2">
      <div className="flex gap-2">
        <Input
          id={id}
          type="date"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              add()
            }
          }}
          aria-describedby={describedBy}
          className="max-w-48"
        />
        <Button type="button" variant="outline" onClick={add} disabled={!draft}>
          <Plus /> Add day
        </Button>
      </div>
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Days to skip">
          {value.map((d) => (
            <li key={d} className="inline-flex h-7 items-center gap-1 rounded-md bg-secondary pr-0.5 pl-2 text-meta font-medium tabular-nums">
              {d}
              <button
                type="button"
                onClick={() => onChange(value.filter((x) => x !== d))}
                className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-background hover:text-foreground"
                aria-label={`Remove ${d}`}
              >
                <X className="size-3.5" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
