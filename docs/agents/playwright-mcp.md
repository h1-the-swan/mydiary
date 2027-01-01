# Playwright MCP

To see a UI change rendered, drive the running app with the Playwright MCP tools (`mcp__playwright__*`) — don't write a standalone Playwright script against the backend venv, the MCP tools already cover navigate/resize/scroll/screenshot with no script to maintain. Resize to 1440×900 and 390×844, and scroll the page before capturing: `v-img` lazy-loads via IntersectionObserver, so an unscrolled full-page screenshot shows blank gaps where photos should be. Pass `browser_take_screenshot` a `filename` under `.playwright-mcp/` (e.g. `.playwright-mcp/foo.png`) — a bare relative name saves to the repo root instead of that gitignored output directory.

The server resolves a relative `filename` against the root of the session that started it, whichever stack you point the browser at. When you drive a worktree's stack from a session opened in the primary checkout, pass an absolute path under that worktree's `.playwright-mcp/` if you want the files to land there.

After a frontend container is rebuilt, load the page once and wait a few seconds before judging anything. Vite prepares its dependencies on the first load, and until that finishes the console fills with "disallowed MIME type" and "error loading dynamically imported module" errors. Navigate again, then check the page and the console.

## Setup

The Playwright MCP server must run **Firefox** in an **isolated** context (`--browser firefox --isolated`), not the `@playwright/mcp` default of Chromium. This is set in `.mcp.json` at the repo root, which is gitignored (local machine setup, not shared). If that file is missing or a session is defaulting to Chromium, add this entry under its `mcpServers` key and make sure `"playwright"` is listed in `.claude/settings.local.json`'s `enabledMcpjsonServers`:

```json
"playwright": {
  "command": "npx",
  "args": ["@playwright/mcp@0.0.85", "--browser", "firefox", "--isolated"]
}
```

Pin an exact version. With `@latest`, npx picks up each new release, and a release can expect a Firefox build that isn't installed yet, so the first browser call fails to launch.

### Changing the pinned version

Each `@playwright/mcp` release depends on one `playwright` version, which expects its own Firefox build in `~/.cache/ms-playwright/`. After changing the pin, install that build before starting a session. Run it outside the repo, where npx doesn't mistake it for a project install (add `--dry-run` to see which build it resolves without downloading):

```sh
cd ~
v=$(npm view @playwright/mcp@<new version> dependencies.playwright)
npx -y "playwright@$v" install firefox
```
