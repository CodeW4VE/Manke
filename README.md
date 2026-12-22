<p align="center"><img src="assets/banner.png" alt="Manke"></p>

# Manke

The Discord bot of the [MineWave](https://discord.gg/keyy8As) Minecraft network: chat bridge, statistics, roles, logs and leaderboards in one self-hosted program. It started as a fork of [TIS ChatBridge](https://github.com/TISUnion/ChatBridge).

Each feature is a separate module, described in [docs/MODULES.md](docs/MODULES.md).

## Features

| Module | What it does |
|---|---|
| **Bridge** | Discord ↔ Minecraft chat across all servers, with custom-emote translation and **reply context** (a Discord reply shows *who/what* it answers, inside MC). |
| **Stats** | Statbot-style analytics, self-hosted: a SQLite collector (messages / voice / emoji) plus slash commands `/me`, `/serverstats`, `/topchat`, `/topvoice`, `/emojis`, rendered as **Pillow dashboard cards**. |
| **Emoji cleanup** | `/emojis` ranks every server emoji (including never-used ones) so you can see what to prune when you hit the 50-slot cap. |
| **Roles** | Auto-role on join, and a live "streaming" role driven by presence. |
| **Logs** | Member joins/leaves, bans/kicks, message edits/deletes and channel changes to a log channel. |
| **Online** | `/online`: who's on across the whole network, via direct RCON, as a compact image. |
| **Diggy** | `/total`: network-wide blocks-mined and time-played leaderboards. |
| **World Eater** | Button → modal → private schematic flow for the MineWave World Eater project. |

## Setup

Requires **Python 3.11+**.

```bash
pip install -r chatbridge/impl/discord/requirements.txt
python3 ChatBridge.pyz discord_bot   # or run the package directly
```

1. **Config**: on first run a `ChatBridge_discord.json` is written next to the bot.
   Fill in your bot token, webhook, and channel IDs. This file holds secrets and is
   **git-ignored**: never commit it.
2. **Secrets via environment** (never hard-coded):
   - `MW_RCON_PASSWORD`: RCON password for the Minecraft servers (`/online`, `/total`).
   - `MW_DIGGY_HOST` / `MW_DIGGY_RCON_PORT`: the MC container/host for Diggy stats.
   See [`.env.example`](.env.example).
3. **Server list**: `online_servers.json` (git-ignored) sets the RCON targets for
   `/online`; a placeholder list is created on first run.
4. **Stats cards**: the dashboard renderer needs the fonts in `fonts/` (Noto Sans
   Regular/Bold/SemiBold/Medium). Drop them there; Pillow is already a dependency.

> **Note:** Manke is built for one community: channel/role/guild IDs and the MCDR/RCON wiring
> are MineWave-specific. It is published as a working reference, and
> needs changes to run somewhere else.

## Credits

Built on [TIS-ChatBridge](https://github.com/TISUnion/ChatBridge). Part of the
[CodeW4VE](https://github.com/CodeW4VE).
