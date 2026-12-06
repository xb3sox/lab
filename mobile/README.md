# Mobile automation (Android)

One tool: [Maestro](https://docs.maestro.dev) flows (YAML) driven over `adb`. Host-side only: no container, no port.

| Command | Does |
|---|---|
| `lab.ps1 mobile up [-Avd Pixel_8_API35]` | boot a headless emulator (skipped if a phone/emulator is already attached) |
| `lab.ps1 mobile devices` | list attached devices |
| `lab.ps1 mobile test [<flow>] [-Tags smoke]` | run `mobile/flows/<flow>.yaml` (default: all); JUnit + screenshots → `D:\lab-data\reports\mobile\<stamp>\` |
| `lab.ps1 mobile studio` | Maestro Studio: record taps into a flow in the browser |
| `lab.ps1 mobile down` | stop the emulator |

- New flow: copy `flows/settings-smoke.yaml`, set `appId` (`adb shell pm list packages`), add steps. Commit it.
- Real phone: enable USB debugging, plug in (or Wireless debugging: `adb pair` / `adb connect`), then `lab.ps1 mobile test`.
- An APK under test: `adb install <file>.apk` first. Only install APKs you trust.
- Never automate social apps (Instagram, X, LinkedIn): their terms forbid it and accounts get banned.
