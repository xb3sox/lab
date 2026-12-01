import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError, api, parseErrorBody } from '@/lib/api'
import type { Brand } from '@/lib/types'
import { emptyForm, fromBrand, mixTotal, rebalance, routeServerErrors, toPayload, validate } from './brandForm'
import { BrandEditor } from './BrandEditor'
import { MixSliders } from './fields'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

const BRAND: Brand = {
  id: 1, name: 'Acme', tone: 'warm',
  kit: { accent: '#ff5a36', tag: 'New' },
  plan: { pillars: ['tips'], networks: ['instagram'], buffer_channels: { instagram: 'abc_1' }, per_day: 2,
    mix: { design: 50, reel: 30, text: 20 }, max_queue: 10, autopilot: true, dry_run: false, blackout: [] },
}

describe('mix', () => {
  it('rebalance always sums to 100 and keeps the moved value', () => {
    let m = { design: 70, reel: 20, text: 10 }
    for (const [k, v] of [['design', 33], ['reel', 100], ['text', 0], ['design', 55], ['reel', 7]] as const) {
      m = rebalance(m, k, v)
      expect(mixTotal(m)).toBe(100)
      expect(m[k]).toBe(v)
      expect(Object.values(m).every((x) => x >= 0 && Number.isInteger(x))).toBe(true)
    }
  })

  it('splits evenly when the others are both zero', () => {
    expect(rebalance({ design: 100, reel: 0, text: 0 }, 'design', 40)).toEqual({ design: 40, reel: 30, text: 30 })
  })

  it('slider UI shows the total', () => {
    render(<MixSliders value={{ design: 70, reel: 20, text: 10 }} onChange={() => {}} />)
    expect(screen.getByText(/total 100%/i)).toBeInTheDocument()
    expect(screen.getAllByRole('slider')).toHaveLength(3)
    expect(screen.getByRole('slider', { name: /designs share/i })).toHaveAttribute('aria-valuenow', '70')
  })

  it('slider keyboard moves keep the total at 100', async () => {
    const onChange = vi.fn()
    render(<MixSliders value={{ design: 70, reel: 20, text: 10 }} onChange={onChange} />)
    screen.getByRole('slider', { name: /reels share/i }).focus()
    await userEvent.keyboard('{ArrowRight}')
    const next = onChange.mock.calls.at(-1)![0]
    expect(next.reel).toBe(25)
    expect(mixTotal(next)).toBe(100)
  })
})

describe('validate', () => {
  it('passes a good form and maps it to the API body', () => {
    const f = fromBrand(BRAND)
    expect(validate(f)).toEqual({})
    const body = toPayload(f)
    expect(body.plan.buffer_channels).toEqual({ instagram: 'abc_1' })
    expect(body.kit).toEqual({ accent: '#ff5a36', tag: 'New', cta: null, footer: null, logo_asset_id: null })
  })

  it('catches what the server would refuse, in plain words', () => {
    const f = {
      ...emptyForm(), accent: 'lime', mix: { design: 50, reel: 20, text: 10 }, per_day: 9,
      blackout: ['2026-02-30'], networks: ['x' as never, 'linkedin' as const], channels: { linkedin: 'bad id!' },
    }
    const e = validate(f)
    expect(e.name).toMatch(/name/i)
    expect(e['kit.accent']).toMatch(/hex/i)
    expect(e['plan.mix']).toBe('The mix must add up to 100% (now 80%).')
    expect(e['plan.per_day']).toMatch(/0 to 5/)
    expect(e['plan.blackout']).toMatch(/not a real date/)
    expect(e['plan.buffer_channels.linkedin']).toMatch(/letters, digits/i)
  })

  it('drops channels for networks that are not selected', () => {
    const f = { ...fromBrand(BRAND), networks: [] }
    expect(toPayload(f).plan.buffer_channels).toEqual({})
  })

  it('turns pydantic 422 bodies into field messages', () => {
    const err = parseErrorBody({
      detail: [{ loc: ['body', 'plan', 'mix'], msg: 'Value error, mix must add up to 100', type: 'value_error' }],
    }, 422)
    expect(err.message).toBe('mix must add up to 100')
    expect(err.fields).toEqual({ 'plan.mix': 'mix must add up to 100' })
    expect(routeServerErrors({ plan: "Value: channel set for 'x'" })).toEqual({ 'plan.buffer_channels': "Value: channel set for 'x'" })
  })
})

describe('BrandEditor', () => {
  it('refreshes Postiz accounts and saves one publishing account per network', async () => {
    const postiz = vi.spyOn(api, 'postizChannels').mockResolvedValueOnce([])
      .mockResolvedValue([{ id: 'postiz_li', service: 'linkedin', name: 'Postiz LinkedIn' }])
    const listing = vi.spyOn(api, 'bufferChannels').mockResolvedValue([
      { id: 'abc_1', service: 'instagram', name: 'Acme Instagram' },
      { id: 'acme_li', service: 'linkedin', name: 'Acme LinkedIn' },
      { id: 'acme_x', service: 'twitter', name: 'Acme X' },
      { id: 'other_x', service: 'twitter', name: 'Alternate X' },
    ])
    const save = vi.spyOn(api, 'saveBrand').mockResolvedValue({ id: 1, name: 'Acme' })
    const brand: Brand = { ...BRAND, plan: { ...BRAND.plan!, networks: ['instagram', 'linkedin', 'twitter'],
      buffer_channels: { instagram: 'abc_1', linkedin: 'acme_li', twitter: 'acme_x' } } }
    render(<BrandEditor open onOpenChange={() => {}} brand={brand} existingNames={[]} onSaved={() => {}} />)
    await userEvent.click(screen.getByRole('tab', { name: 'Channels' }))
    await waitFor(() => expect(screen.getAllByText('✓ Connected')).toHaveLength(3))
    expect(await screen.findByText('No Postiz accounts connected.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /connect in postiz/i }))
      .toHaveAttribute('href', 'https://postiz.lab.internal')
    await userEvent.click(screen.getByRole('button', { name: /refresh postiz accounts/i }))
    expect(await screen.findByRole('option', { name: 'Postiz · Postiz LinkedIn' })).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByRole('combobox', { name: /^LinkedIn publishing account$/i }), 'postiz:postiz_li')
    await userEvent.selectOptions(screen.getByRole('combobox', { name: /^X publishing account$/i }), 'other_x')
    await userEvent.click(screen.getByRole('button', { name: /save brand/i }))
    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({
      plan: expect.objectContaining({
        buffer_channels: { instagram: 'abc_1', twitter: 'other_x' },
        postiz_channels: { linkedin: 'postiz_li' },
      }),
    })))
    listing.mockRestore()
    postiz.mockRestore()
    save.mockRestore()
  })

  it('blocks save and jumps to the tab with the problem', async () => {
    const save = vi.spyOn(api, 'saveBrand')
    render(<BrandEditor open onOpenChange={() => {}} brand={null} existingNames={[]} onSaved={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /save brand/i }))
    expect(save).not.toHaveBeenCalled()
    expect(await screen.findByText('Give the brand a name.')).toBeInTheDocument()
    expect(screen.getByLabelText('Brand name')).toHaveAttribute('aria-invalid', 'true')
  })

  it('shows the API validation message inline on the right tab', async () => {
    vi.spyOn(api, 'saveBrand').mockRejectedValue(
      new ApiError('mix must add up to 100', 422, { 'plan.mix': 'mix must add up to 100' }),
    )
    render(<BrandEditor open onOpenChange={() => {}} brand={BRAND} existingNames={['Acme']} onSaved={() => {}} />)
    expect(screen.getByLabelText('Brand name')).toHaveAttribute('readonly')
    await userEvent.click(screen.getByRole('button', { name: /save brand/i }))
    await waitFor(() => expect(screen.getByRole('tab', { name: /what to post/i })).toHaveAttribute('aria-selected', 'true'))
    expect(screen.getByRole('alert')).toHaveTextContent('mix must add up to 100')
    expect(screen.getByRole('tab', { name: /what to post/i })).toHaveTextContent(/has a problem/)
  })

  it('saves and closes', async () => {
    const save = vi.spyOn(api, 'saveBrand').mockResolvedValue({ id: 1, name: 'Acme' })
    const onOpenChange = vi.fn()
    const onSaved = vi.fn()
    render(<BrandEditor open onOpenChange={onOpenChange} brand={BRAND} existingNames={['Acme']} onSaved={onSaved} />)
    await userEvent.click(screen.getByRole('tab', { name: /what to post/i }))
    await userEvent.click(screen.getByRole('radio', { name: /test run/i }))
    await userEvent.click(screen.getByRole('button', { name: /save brand/i }))
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(save.mock.calls[0][0].plan.dry_run).toBe(true)
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})
