<p align="center">
  <img src="assets/banner.png" alt="Manke — Powered by monkeys for monkeys" width="100%">
</p>

<h1 align="center">
  <img src="assets/manke.png" width="90" align="center" alt="Manke"><br>
  Manke
</h1>

<p align="center"><b>MineWave's own Discord bot.</b> <i>Powered by monkeys, for monkeys.</i> 🐒🤖</p>

<p align="center">
  <a href="https://github.com/CodeW4VE"><img src="https://img.shields.io/badge/CodeW4VE-Manke-3BA7FF"></a>
  <img src="https://img.shields.io/badge/python-3.11-blue">
  <img src="https://img.shields.io/badge/discord.py-2.x-5865F2">
</p>

---

Manke is the single self-hosted bot that runs the **MineWave** Minecraft network's
Discord, built to **replace every third-party bot** (MEE6, YAGPDB, Statbot, …) with
one thing we own. It started as a fork of TIS **ChatBridge** (Discord ↔ Minecraft
chat) and grew a full feature set on top.

It's a **modular monorepo**: everything runs together as one bot, but each feature is
self-contained so you can lift just the piece you want. See
[`docs/MODULES.md`](docs/MODULES.md) for the per-feature breakdown.

## Features

| Module | What it does |
|---|---|
| 🌉 **Bridge** | Discord ↔ Minecraft chat across all servers, with custom-emote translation and **reply context** (a Discord reply shows *who/what* it answers, inside MC). |
| 📊 **Stats** | Statbot-style analytics, self-hosted: a SQLite collector (messages / voice / emoji) plus slash commands `/me`, `/serverstats`, `/topchat`, `/topvoice`, `/emojis`, rendered as **Pillow dashboard cards**. |
| 🧹 **Emoji cleanup** | `/emojis` ranks *every* server emoji (including never-used ones) so you can see what to prune when you hit the 50-slot cap. |
| 🎭 **Roles** | Auto-role on join, and a live "streaming" role driven by presence. |
| 📜 **Logs** | Member joins/leaves, bans/kicks, message edits/deletes and channel changes to a log channel. |
| 🟢 **Online** | `/online` — who's on across the whole network, via direct RCON, as a compact image. |
| ⛏️ **Diggy** | `/total` — network-wide blocks-mined and time-played leaderboards. |
| 🌍 **World Eater** | Button → modal → private schematic flow for the MineWave World Eater project. |

## Setup

Requires **Python 3.11+**.

```bash
pip install -r chatbridge/impl/discord/requirements.txt
python3 ChatBridge.pyz discord_bot   # or run the package directly
```

1. **Config** — on first run a `ChatBridge_discord.json` is written next to the bot
   (see [`ChatBridge_discord.example.json`](ChatBridge_discord.example.json)). Fill in
   your bot token, webhook, and channel IDs. This file holds secrets and is
   **git-ignored** — never commit it.
2. **Secrets via environment** (never hard-coded):
   - `MW_RCON_PASSWORD` — RCON password for the Minecraft servers (`/online`, `/total`).
   - `MW_DIGGY_HOST` / `MW_DIGGY_RCON_PORT` — the MC container/host for Diggy stats.
   See [`.env.example`](.env.example).
3. **Server list** — `online_servers.json` (git-ignored) sets the RCON targets for
   `/online`; a placeholder list is created on first run.
4. **Stats cards** — the dashboard renderer needs the fonts in `fonts/` (Noto Sans
   Regular/Bold/SemiBold/Medium). Drop them there; Pillow is already a dependency.

> **Heads up:** Manke is *our* bot, so channel/role/guild IDs and the MCDR/RCON wiring
> are MineWave-specific. It's published as a real, working reference — adapt the IDs and
> the server plumbing to your own setup rather than expecting plug-and-play.

## Credits

Built on [TIS-ChatBridge](https://github.com/TISUnion/ChatBridge). Part of the
[CodeW4VE](https://github.com/CodeW4VE) ecosystem — *Ware 4 Vanilla Experience*.
</content>
