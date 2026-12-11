---
name: browser
description: The owner's signed-in browser on this Orca server's screen, driven with agent-browser. Use for any web task that needs a login (YouTube Studio uploads, TikTok, Google Drive, GitHub web, dashboards), that the owner should watch or take over, any other browser work (open, read, click, fill, upload files, screenshots), and wherever a skill or AGENTS.md names a "relay tab", "relay Chrome" or omp's `browser.open(...)`.
allowed-tools: Bash(agent-browser:*)
---

# The screen browser

Google Chrome runs on this server's screen (DISPLAY :1) with a profile that keeps the owner's sign-ins and
cookies across restarts. The owner watches and takes over at https://orca-screen.thedemontuan.dev
(Cloudflare Access; works in a phone browser too). `agent-browser` is already attached to it
(`AGENT_BROWSER_CDP=9222`): every command acts in that browser, where he can see it.

1. Read `agent-browser skills get core` once per task; its snapshot → `@eN` ref → act loop applies.
   Skip its install, `--profile`, `--headed` and `state` steps: the browser and its sign-ins already exist.
2. Open your own tab (`agent-browser tab new <url>`) and close it when done (`agent-browser tab close`);
   leave the owner's tabs alone. `agent-browser close` only detaches; the browser stays up.
3. A login, 2FA, passkey or captcha page: stop and ask the owner to finish it on the screen, then
   carry on. Never type his passwords or try to get past a captcha.
4. Files to upload come from this server (`agent-browser upload @eN /path/file.mp4`); downloads land
   in `~/Downloads`.
5. Publishing anything (videos, posts, listings) needs the owner's explicit request; the project's
   own skill for it (mc-packs: `youtube-upload`) decides the steps and copy.

## Skills written for omp

Project skills written for omp (mc-packs' `youtube-upload`, for one) name a "relay tab" or "relay
Chrome", `browser.open({app: 'relay', ...})`, `tab.*` helpers or Puppeteer's `page`: all of that is
this browser. Do the same steps, with the same selectors, through agent-browser:

| omp / Puppeteer | agent-browser |
|---|---|
| `browser.open({url})`, `tab.goto(url)` | `tab new <url>`, `open <url>` |
| `tab.observe()`, `ariaSnapshot()` | `snapshot -i` |
| `tab.click(sel)`, `fill`, `uploadFile(sel, path)` | `click`, `fill`, `upload` (a CSS selector or `@eN`) |
| `page.keyboard.sendCharacter(text)`, `press('Shift+Enter')` | `keyboard inserttext <text>`, `press Shift+Enter` |
| `tab.evaluate(fn)` | `eval '<js>'` |
| curl with the relay tab's Google cookies | `cookies get --json`, then a `Cookie:` header for the same host |

`orca` browser commands (`orca tab create`, `orca snapshot`) drive Orca's own browser instead, which
on this server either shows on a paired Orca desktop or runs headless with nobody watching: use them
only when the owner asks for an Orca browser tab.
