# Modules

Manke runs as one bot, but each feature is a self-contained block you can lift out.
Everything lives in [`chatbridge/impl/discord/bot.py`](../chatbridge/impl/discord/bot.py)
unless noted, marked with `# --- ... ---` banners.

| Feature | Where | Key pieces |
|---|---|---|
| **Bridge + emotes** | `bot.py` (`on_message`, `_discord_emotes_to_mc`, `_mc_emotes_to_discord`) + `chatbridge/core` | Chat both ways across servers; `<:name:id>` ↔ glyph translation. |
| **Reply context** | `bot.py` `_reply_context()` | A Discord reply becomes `↪ Author: «snippet…»` in-game. |
| **Stats collector** | `bot.py` `# --- Manke stats ---` | `on_message` / `on_voice_state_update` / `on_raw_reaction_add` → SQLite (`messages`, `voice_sessions`, `emoji_uses`). Idempotent backfill via `/statsbackfill`. |
| **Stats cards** | `bot.py` `# --- Manke stats card renderer ---` | Pillow dashboard (supersampled, hand-drawn icons, area charts). One renderer, used by `/me` and `/serverstats`. Needs `fonts/`. |
| **Stats commands** | `bot.py` slash block | `/me`, `/serverstats`, `/topchat`, `/topvoice`, `/emojis`, `/statsbackfill`. |
| **Roles** | `bot.py` `on_member_join` (auto-role), `on_presence_update` (streaming role) | Set `AUTO_ROLE_ID`, `STREAM_ROLE_ID`. |
| **Logs** | `bot.py` `on_member_remove` / `on_audit_log_entry_create` / `on_message_delete` / `on_message_edit` / channel handlers | Set `LOG_CHANNEL_ID`. |
| **Online** | `chatbridge/impl/discord/online_rcon.py` | Direct RCON `list` to every server → grid image. Config via `online_servers.json` + `MW_RCON_PASSWORD`. |
| **Diggy** | `bot.py` `# diggy` block | Network totals over RCON; `MW_DIGGY_HOST` / `MW_RCON_PASSWORD`. |
| **World Eater** | `bot.py` `WeView` / `_we_record` | Button → modal → private schematic; `WE_CHANNEL_ID`. |

## Configuration knobs

- **Secrets:** `MW_RCON_PASSWORD`, `MW_DIGGY_HOST` (env) + `bot_token` / `webhook_url` /
  `aes_key` / `imgbb_key` in `ChatBridge_discord.json`.
- **MineWave-specific IDs** (change for your server): `AUTO_ROLE_ID`, `STREAM_ROLE_ID`,
  `LOG_CHANNEL_ID`, `WE_CHANNEL_ID`, plus `channels_for_command` / `channel_for_chat`
  in the config json. These are channel/role IDs, not secrets — they just point at
  MineWave's server.
