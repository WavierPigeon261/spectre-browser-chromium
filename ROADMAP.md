# Spectre Browser roadmap

Living list of what's done, what's decided, and what's next. Update it whenever a plan changes.
Each full CI build takes about 1.5–2 days, so code changes are **batched** into as few builds as possible.

Status keys: ✅ done · 🔨 in progress · 📋 decided, not started · 💡 idea, not decided

---

## Done

- ✅ **First successful build** (Chromium 156.0.8078.47, run 50352115965, Dec 2026). Installer + portable zip work.
- ✅ **Branding patch**: product name "Spectre Browser", installer description.
- ✅ **New Tab wordmark**: "Spectre" in Poppins Bold on `chrome://new-tab-page` (font registered at document level).
- ✅ **Bundled extensions**: uBlock Origin + Chromium Web Store helper (helper hidden from `chrome://extensions`, both auto-acknowledged).
- ✅ **Chrome Web Store installs** work via the helper (URL-only check in `IsOffstoreInstallAllowed`). Tested by the user.
- ✅ **CI patch preflight** (`devutils/preflight_patches.py`, `preflight` job before `build-1`).
- ✅ **CLAUDE.md** repo reference.
- ✅ **Welcome page design approved**: `assets/first-run/spectre-welcome.html` (white/blue, logo with circling shapes,
  "Continue to the browser" + "Settings"). Not wired into the browser yet.

---

## Next batch build (#2): everything below goes into ONE build

Test each patch with the preflight before the build. Extension work is tested first with "Load unpacked".

### Browser identity
- 📋 **Own install + profile folders.** `kProductPathName` in `chrome/install_static/chromium_install_modes.h`
  is `L"Chromium"`, so Spectre installs into `%LOCALAPPDATA%\Chromium` and shares the profile with any other Chromium.
  Change to `Spectre Browser`. (Old builds already installed over the user's old Chromium; see Known issues.)
- 📋 **Rename "Chromium" in the UI.** Extend the build.py text replace to `chrome/app/chromium_strings.grd`
  (719 mentions). Keep "The Chromium Authors" copyright, license/credits text, chromium.org links, "Chromium OS".
  Check translations (changed English text loses its translations).
- 📋 **Main app icon.** build.py only replaces `chrome_launcher.ico`; the taskbar/app icon is still Chromium's.
  Replace the main icon resources too.
- 📋 **Release file names**: `ungoogled-chromium_…` → `spectre-browser_…` (package.py).

### First-run page
- 📋 **Wire in the approved welcome page.** Upstream patch `first-run-page.patch` serves the page from an HTML
  string in `chrome/browser/ui/webui/ungoogled_first_run.h` (inline scripts allowed via `script-src 'unsafe-inline'`).
  Add a Spectre patch replacing that HTML. Use a custom raw-string delimiter (`R"SPECTRE(...)SPECTRE"`).
- 💡 Rename the URL `chrome://ungoogled-first-run` → e.g. `chrome://spectre-welcome` (optional, bigger patch).

### New Tab page
- 📋 **"+" opens the Spectre page.** The default search engine isn't Google, so new tabs open
  `chrome://new-tab-page-third-party` (no logo). Patch `chrome/browser/search/search.cc` to always use
  `chrome://new-tab-page`.
- 📋 **Clean up the page**: placeholder "Search Google or type a URL" → "Search or type a URL"; remove mic (voice
  search) and camera (Lens) icons; "Customise Chromium" → "Customise Spectre"; remove the "Customise Chromium" promo.

### Search
- 📋 **DuckDuckGo default, Spectre Search in the list.** Upstream `replace-google-search-engine-with-nosearch.patch`
  turns the Google entry into "No Search". Patch the default engine to DuckDuckGo and add Spectre Search
  (`https://spectresearch.vercel.app/search?q={searchTerms}`, keyword e.g. `spectre`).

### Spectre Shields (replaces bundled uBlock Origin)
- ✅ **Fork uBlock Origin** (GPL-3.0) at 1.75.0 → `WavierPigeon261/spectre-shields`, branch `spectre`
  (local clone `Desktop\develpment\spectre-shields`). Engine untouched; see its `SPECTRE.md`.
  - ✅ New Brave-Shields-style popup on uBlock's existing `popupPanel` messages: per-site Shields up/down (reloads
    the tab), blocked count, persistent per-site switches, element picker, logger, settings, "Detailed view".
  - ✅ Renamed "Spectre Shields"; Phishing URL Blocklist on by default (10 lists on).
  - ✅ Tested headless in portable Spectre on edition.cnn.com: 28–33 blocked, Shields down → 0 blocked, scripts
    switch reaches the engine. Test script: drives `--headless=new` + `--remote-debugging-port`.
  - This also covers the **Safe Browsing replacement** (item 2 below).
  - 📋 Still uBlock's: toolbar icons (`img/icon_*.png`), dashboard/About pages (keep the credit). Popup text is
    English-only. With "Advanced controls" open the panel is 738px, so the 600px popup scrolls.
- 📋 **Build + sign in CI** from the fork (`make chromium`), pack a CRX with our own key (GitHub secret, never lose it:
  the key fixes the extension ID). Replace the downloaded uBlock in `assets/extensions/downloads.ini` / build.py.
- 📋 **Hide it**: install from `Extensions\required\` (component location), like the Web Store helper.
  Hidden from `chrome://extensions`, can't be removed; the popup links to the dashboard for advanced settings.
- 📋 **Address-bar icon** (like Brave's lion): C++ patch adding a page-action icon at the right end of the omnibox
  that opens the Shields popup. Research Chromium 156's page-action framework first. Hide the toolbar button.
- Known limits: no Brave-grade fingerprinting protection; third-party cookie toggle would use Chromium content
  settings; Manifest V2 relies on ungoogled's `extensions-manifestv2.patch`.
- Superseded: Copilot's `brave-extension` fork (`Desktop\develpment\brave-extension`, uncommitted) is UI-only and
  blocks nothing (its `shieldsApi` shim stubs `onBlocked`). Keep for visual reference only. Don't push its `key.pem`.

---

## Restoring lost features (user picked 1, 2, 3, 4, 7)

| # | Feature | Plan | Status |
|---|---|---|---|
| 1 | Browser updates | Bundled **Spectre Updater** extension: daily check of GitHub Releases, notify, download installer, verify SHA-256, open it (one click, not silent). Needs release checksums from `publish-release.yml`. Off switch. Bake the version in at build time. | 📋 |
| 2 | Safe Browsing | Not Google's (needs a Google API key + sends URL data to Google). Covered by Spectre Shields' malware/phishing lists. | 🔨 via Shields |
| 3 | Default search | DuckDuckGo default + Spectre Search (see Search above). | 📋 |
| 4 | Extension updates | The Web Store helper already auto-updates hourly (`auto_update: true`). The red "1" badge is probably a pending update. **Test first**, fix only what's broken. | 📋 test |
| 7 | Web push notifications | Restore Google's push service (revert parts of `disable-gcm.patch`, exempt its hosts from domain substitution) **opt-in, off by default**. Risky; separate later build. | 💡 needs user OK |

Not restoring: Google Translate, voice search, Lens, sync/browser sign-in (website sign-in to Google works).
Spellcheck: dictionaries normally come from Google; add a how-to or another source. 💡

---

## Distribution and trust
- 💡 **Code signing.** The installer is unsigned: Smart App Control blocks it (seen in Windows Sandbox) and SmartScreen
  warns. Look into free signing for open source (e.g. SignPath Foundation; eligibility unverified).
- 💡 **Network audit.** Run portable Spectre with `--log-net-log`, idle ~10 min + one Web Store visit, list every
  hostname contacted. Needed before making "no Google" claims. Welcome page wording should stay accurate.

## Build speed
- 💡 Free runner = 2 cores (`ninja -j 2`), ~10 stages × ~4.5 h. Options: larger paid runner, self-hosted runner,
  sccache with external storage (helps same-version rebuilds only).
- 📋 Bump `actions/cache@v4` (Node 20 deprecation warning in preflight).

## Other ideas
- 💡 **Private AI sidebar**: on-device model via WebGPU (WebLLM) in a bundled side-panel extension, optional
  Ollama connection. Free and private; small models are less capable. Separate project.
- 💡 Spectre Search: OpenSearch description + suggestions endpoint so browsers can add it as an engine
  (in the `spectre-search` repo).

---

## Known issues in the current build
- Shares `%LOCALAPPDATA%\Chromium` (install + profile) with other Chromium builds; fixed by own folders above.
- "+" opens the plain third-party New Tab page; "Search No Search" in the address bar.
- Main app icon is still Chromium's; many UI strings still say "Chromium".
- Testing without touching the old profile: portable zip + `--user-data-dir=C:\spectre-profile`.
