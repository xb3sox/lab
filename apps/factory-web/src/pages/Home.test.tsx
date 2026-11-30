import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { AutomationPause } from './Home'

it('pauses immediately and resumes only after confirmation', async () => {
  const status = vi.spyOn(api, 'automationPause').mockResolvedValue({ paused: false })
  const change = vi.spyOn(api, 'setAutomationPause').mockImplementation(async (paused) => ({ paused }))
  try {
    render(<AutomationPause />)
    await userEvent.click(await screen.findByRole('button', { name: 'Pause AI' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Resume AI' }))
    await userEvent.click(screen.getByRole('button', { name: 'Keep paused' }))
    expect(change.mock.calls).toEqual([[true]])

    await userEvent.click(screen.getByRole('button', { name: 'Resume AI' }))
    await userEvent.click(screen.getByRole('button', { name: 'Resume automation' }))
    await waitFor(() => expect(change.mock.calls).toEqual([[true], [false]]))
    expect(await screen.findByRole('button', { name: 'Pause AI' })).toBeEnabled()
  } finally {
    status.mockRestore()
    change.mockRestore()
  }
})
