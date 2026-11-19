import { useState, type FormEvent } from "react"
import { PlusIcon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import type { Monitor } from "@/data/lab"

export function AddMonitorDialog({
  onAdd,
  names,
}: {
  onAdd: (monitor: Monitor) => void
  names: string[]
}) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState("")
  const [error, setError] = useState("")

  function changeOpen(next: boolean) {
    setOpen(next)
    if (!next) {
      setName("")
      setError("")
    }
  }

  function addMonitor(event: FormEvent) {
    event.preventDefault()
    const value = name.trim()
    if (!value) {
      setError("Name is required.")
      return
    }
    if (value.includes(".")) {
      setError("Use a hostname without dots.")
      return
    }
    if (names.includes(value)) {
      setError("Already monitored.")
      return
    }
    onAdd({ name: value, url: `${value}.lab.internal`, status: "up" })
    toast.success(`Monitor "${value}" added.`)
    changeOpen(false)
  }

  return (
    <>
      <Button size="sm" onClick={() => changeOpen(true)}>
        <PlusIcon data-icon="inline-start" />
        Add
      </Button>
      <Dialog open={open} onOpenChange={changeOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add monitor</DialogTitle>
            <DialogDescription>
              Name it, save. It joins the list as up.
            </DialogDescription>
          </DialogHeader>
          <form id="add-monitor" onSubmit={addMonitor}>
            <FieldGroup>
              <Field data-invalid={!!error}>
                <FieldLabel htmlFor="monitor-name">Name</FieldLabel>
                <Input
                  id="monitor-name"
                  value={name}
                  aria-invalid={!!error}
                  aria-describedby={
                    error ? "monitor-name-error" : "monitor-name-hint"
                  }
                  placeholder="pi-hole"
                  onChange={(event) => {
                    setName(event.target.value)
                    setError("")
                  }}
                />
                {error ? (
                  <FieldError id="monitor-name-error">{error}</FieldError>
                ) : (
                  <FieldDescription id="monitor-name-hint">
                    A hostname, no dots.
                  </FieldDescription>
                )}
              </Field>
            </FieldGroup>
          </form>
          <DialogFooter>
            <Button variant="outline" onClick={() => changeOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" form="add-monitor">
              Save
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
