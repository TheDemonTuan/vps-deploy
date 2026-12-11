---
name: browser
description: The owner's signed-in browser on this Orca server's screen, driven with agent-browser. Use for any web task that needs a login (YouTube Studio uploads, TikTok, Google, GitHub web, dashboards), that the owner should watch or take over, or any other browser work: open, read, click, fill, upload files, screenshots.
allowed-tools: Bash(agent-browser:*)
---

# The screen browser

Google Chrome runs on this server's screen (DISPLAY :1) with a profile that keeps the owner's sign-ins and
cookies across restarts. The owner watches and takes over at https://orca-screen.thedemontuan.dev
(Cloudflare Access; works in a phone browser too). `agent-browser` is already attached to it
(`AGENT_BROWSER_CDP=9222`): every command acts in that browser, where he can see it.

1. Read `agent-browser skills get core` once per task; its snapshot → `@eN` ref → act loop applies.
   Skip its install, `--profile`, `--headed` and `state` steps: the browser and its sign-ins already exist.
2. Open your own tab (`agent-browser tab new <url>`) and close it when done; leave the owner's tabs alone.
3. A login, 2FA, passkey or captcha page: stop and ask the owner to finish it on the screen, then
   carry on. Never type his passwords or try to get past a captcha.
4. Files to upload come from this server (`agent-browser upload @eN /path/file.mp4`); downloads land
   in `~/Downloads`.
5. Publishing anything (videos, posts, listings) needs the owner's explicit request; the project's
   own skill for it (mc-packs: `youtube-upload`) decides the steps and copy.

`orca` browser commands (`orca tab create`, `orca snapshot`) drive Orca's own browser instead, which
on this server either shows on a paired Orca desktop or runs headless with nobody watching: use them
only when the owner asks for an Orca browser tab.
