import { expect, test } from "@playwright/test"

test("dashboard renders, theme toggles, add-monitor form and table work", async ({
  page,
}) => {
  await page.goto("/")

  // Heading and three stat cards
  await expect(
    page.getByRole("heading", { name: "Lab", level: 1 })
  ).toBeVisible()
  await expect(page).toHaveTitle("Lab · Service health")
  const statGrid = page.getByTestId("stats")
  await expect(statGrid.locator('[data-slot="card"]')).toHaveCount(3)
  await expect(page.getByText("Containers", { exact: true })).toBeVisible()
  await expect(page.getByText("Sites", { exact: true })).toBeVisible()
  await expect(page.getByText("Critical CVEs", { exact: true })).toBeVisible()

  // Theme toggle: first click adds `dark`, second removes it
  const html = page.locator("html")
  const toggle = page.getByRole("button", { name: "Toggle theme" })
  await expect(html).not.toHaveClass(/dark/)
  await toggle.click()
  await expect(html).toHaveClass(/dark/)
  await toggle.click()
  await expect(html).not.toHaveClass(/dark/)

  // Add dialog: empty submit validates, valid submit closes and toasts
  await page.getByRole("button", { name: "Add" }).click()
  const dialog = page.getByRole("dialog")
  await expect(dialog).toBeVisible()
  await dialog.getByRole("button", { name: "Save" }).click()
  await expect(dialog.getByRole("alert")).toHaveText("Name is required.")
  await dialog.getByPlaceholder("pi-hole").fill("pi-hole")
  await dialog.getByRole("button", { name: "Save" }).click()
  await expect(dialog).toBeHidden()
  await expect(page.locator("[data-sonner-toast]")).toContainText("pi-hole")

  // Monitors table starts with three rows and gains the added monitor
  await expect(page.locator("table tbody tr")).toHaveCount(4)
  await expect(
    page.getByRole("cell", { name: "pi-hole", exact: true })
  ).toBeVisible()
})

test("system dark: first click goes light", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" })
  await page.goto("/")
  const html = page.locator("html")
  await expect(html).toHaveClass(/dark/)
  await page.getByRole("button", { name: "Toggle theme" }).click()
  await expect(html).toHaveClass(/light/)
})

test("dialog resets, links its hint/error, and rejects bad names", async ({
  page,
}) => {
  await page.goto("/")
  const open = async () => {
    await page.getByRole("button", { name: "Add" }).click()
    return page.getByRole("dialog")
  }

  let dialog = await open()
  const input = dialog.getByPlaceholder("pi-hole")
  await expect(input).toHaveAttribute("aria-describedby", "monitor-name-hint")
  await dialog.getByRole("button", { name: "Save" }).click()
  await expect(dialog.getByRole("alert")).toHaveText("Name is required.")
  await expect(input).toHaveAttribute("aria-describedby", "monitor-name-error")

  await input.fill("x")
  await expect(dialog.getByRole("alert")).toHaveCount(0)
  await input.fill("foo.bar")
  await dialog.getByRole("button", { name: "Save" }).click()
  await expect(dialog.getByRole("alert")).toHaveText(
    "Use a hostname without dots."
  )
  await input.fill("caddy")
  await dialog.getByRole("button", { name: "Save" }).click()
  await expect(dialog.getByRole("alert")).toHaveText("Already monitored.")

  await dialog.getByRole("button", { name: "Cancel" }).click()
  dialog = await open()
  await expect(dialog.getByPlaceholder("pi-hole")).toHaveValue("")
  await expect(dialog.getByRole("alert")).toHaveCount(0)
})
