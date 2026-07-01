"""Cross-server online query for the Discord bot, via direct RCON.

The bot's container sits on the `pterodactyl_nw` docker network, so each MC
server is reachable by its container name (the Pterodactyl UUID), which is
stable across restarts. We RCON `list` to every server and render the players
(and optionally bots) into a compact grid image with small heads.

Edit online_servers.json (created next to the bot on first run) to change the
server list.
"""
import io
import json
import os
import re
import socket
import struct

# RCON password comes from the environment; never hard-code it.
_RCON_PW = os.environ.get("MW_RCON_PASSWORD", "changeme")

# Example server list. On first run this is written to online_servers.json
# (git-ignored); edit that file with your own container names/ports.
DEFAULT_SERVERS = [
    {"key": "SMP",     "host": "smp-container",     "port": 25561, "password": _RCON_PW},
    {"key": "CMP",     "host": "cmp-container",     "port": 25559, "password": _RCON_PW},
    {"key": "CMP2",    "host": "cmp2-container",    "port": 25559, "password": _RCON_PW},
    {"key": "MIRROR",  "host": "mirror-container",  "port": 25560, "password": _RCON_PW},
    {"key": "PLUGINS", "host": "plugins-container", "port": 25575, "password": _RCON_PW},
]
CONFIG_FILE = "online_servers.json"

FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def load_servers():
    try:
        if os.path.isfile(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf8") as f:
                return json.load(f)
    except Exception:
        pass
    try:
        with open(CONFIG_FILE, "w", encoding="utf8") as f:
            json.dump(DEFAULT_SERVERS, f, indent=2)
    except Exception:
        pass
    return DEFAULT_SERVERS


# ---- minimal source-RCON client (no external dependency) ----
def _pkt(rid, ptype, body):
    data = struct.pack("<ii", rid, ptype) + body.encode("utf8") + b"\x00\x00"
    return struct.pack("<i", len(data)) + data


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise IOError("socket closed")
        buf += chunk
    return buf


def _recv_pkt(sock):
    length = struct.unpack("<i", _recv_exact(sock, 4))[0]
    payload = _recv_exact(sock, length)
    return payload[8:-2].decode("utf8", "replace")


def rcon(host, port, password, command, timeout=4):
    sock = socket.create_connection((host, port), timeout)
    try:
        sock.sendall(_pkt(1, 3, password))
        _recv_pkt(sock)  # auth response
        sock.sendall(_pkt(2, 2, command))
        return _recv_pkt(sock)
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _parse_players(resp):
    # "There are 3 of a max of 80 players online: a, b, c"
    m = re.search(r"players online:?\s*(.*)$", resp.strip())
    if not m:
        return []
    tail = m.group(1).strip()
    if not tail:
        return []
    return [p.strip() for p in tail.split(",") if p.strip()]


def is_bot(name):
    low = name.lower()
    return low.startswith("bot_") or low.endswith("_bot")


def query_all():
    """Blocking. Returns list of (key, players, bots, online_bool). Run in an executor."""
    result = []
    for s in load_servers():
        try:
            resp = rcon(s["host"], s["port"], s["password"], "list")
            names = _parse_players(resp)
            players = [n for n in names if not is_bot(n)]
            bots = [n for n in names if is_bot(n)]
            result.append((s["key"], players, bots, True))
        except Exception:
            result.append((s["key"], [], [], False))
    return result


# ---- head images ----
_HEAD_CACHE = {}


def _get_head(name, size):
    key = (name.lower(), size)
    if key in _HEAD_CACHE:
        return _HEAD_CACHE[key]
    from PIL import Image
    import requests
    try:
        r = requests.get("https://mc-heads.net/avatar/{}/{}".format(name, size * 2), timeout=5)
        img = Image.open(io.BytesIO(r.content)).convert("RGBA").resize((size, size))
    except Exception:
        img = Image.new("RGBA", (size, size), (80, 80, 80, 255))
    _HEAD_CACHE[key] = img
    return img


# ---- compact grid image (small heads next to names) ----
def render_image(data, include_bots=False, scale=2):
    """Blocking (fetches heads). Returns PNG bytes. Run in an executor.

    Rendered at `scale`x (supersampling) so it stays sharp after Discord
    downscales the embed preview. Layout is narrow + 2 columns with large
    text/heads so it is also readable on mobile (where Discord shrinks wide
    images to fit the screen).
    """
    from PIL import Image, ImageDraw, ImageFont

    S = scale
    f_title = ImageFont.truetype(FONT_BOLD, 23 * S)
    f_sub = ImageFont.truetype(FONT_REG, 14 * S)
    f_hdr = ImageFont.truetype(FONT_BOLD, 17 * S)
    f_name = ImageFont.truetype(FONT_REG, 15 * S)

    BG = (30, 31, 34, 255)
    FG = (223, 224, 226, 255)
    SUB = (148, 155, 164, 255)
    GREEN = (87, 242, 135, 255)
    RED = (237, 66, 69, 255)
    GREY = (120, 124, 130, 255)

    PAD = 16 * S
    COLS = 3
    COLW = 205 * S
    W = PAD * 2 + COLW * COLS
    HEAD = 26 * S
    ROWH = 38 * S
    HDRH = 32 * S
    TOP = PAD + 54 * S
    MAX_ENTRIES = 90  # safety cap

    sections = []  # (header, dot_color, [(name, is_bot)])
    total_players = 0
    shown = 0
    for key, players, bots, up in data:
        entries = [(n, False) for n in players]
        if include_bots:
            entries += [(n, True) for n in bots]
        entries = entries[: max(0, MAX_ENTRIES - shown)]
        shown += len(entries)
        total_players += len(players)
        if up:
            count = len(players) + (len(bots) if include_bots else 0)
            sections.append(("{}  ({})".format(key, count), GREEN if entries else GREY, entries))
        else:
            sections.append(("{}  offline".format(key), RED, []))

    # measure height
    y = TOP
    for hdr, color, entries in sections:
        y += HDRH
        rows = max(1, (len(entries) + COLS - 1) // COLS)
        y += rows * ROWH + 8 * S
    H = y + PAD

    img = Image.new("RGBA", (W, H), BG)
    d = ImageDraw.Draw(img)
    subtitle = "{} player(s) online".format(total_players)
    if include_bots:
        subtitle += "   bots shown"
    d.text((PAD, PAD), "Online · MineWave Network", font=f_title, fill=FG)
    d.text((PAD, PAD + 32 * S), subtitle, font=f_sub, fill=SUB)

    y = TOP
    for hdr, color, entries in sections:
        d.ellipse((PAD, y + 6 * S, PAD + 16 * S, y + 22 * S), fill=color)
        d.text((PAD + 26 * S, y), hdr, font=f_hdr, fill=FG)
        y += HDRH
        if not entries:
            d.text((PAD + 26 * S, y + 4 * S), "—", font=f_name, fill=SUB)
            y += ROWH + 8 * S
            continue
        for i, (name, isbot) in enumerate(entries):
            col = i % COLS
            row = i // COLS
            x = PAD + col * COLW
            yy = y + row * ROWH
            head = _get_head(name, HEAD)
            img.paste(head, (x, yy), head)
            d.text((x + HEAD + 8 * S, yy + 5 * S), name, font=f_name, fill=(SUB if isbot else FG))
        rows = (len(entries) + COLS - 1) // COLS
        y += rows * ROWH + 8 * S

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def render_text(data, include_bots=False):
    """Returns a discord.Embed with the online list (no image)."""
    import discord
    total = sum(len(p) for _, p, b, up in data if up)
    desc = "**{}** player(s) online".format(total)
    if include_bots:
        desc += "   ·   *bots shown*"
    e = discord.Embed(title="Online · MineWave Network", description=desc, color=0x57F287)
    for key, players, bots, up in data:
        if not up:
            e.add_field(name="\U0001F534 {}".format(key), value="*offline*", inline=True)
            continue
        names = list(players)
        if include_bots:
            names += ["`{}`".format(b) for b in bots]  # bots in monospace
        dot = "\U0001F7E2" if names else "⚪"  # green / white circle
        count = len(players) + (len(bots) if include_bots else 0)
        value = "\n".join(names) if names else "—"
        if len(value) > 1000:
            value = value[:1000] + "\n…"
        e.add_field(name="{} {} ({})".format(dot, key, count), value=value, inline=True)
    return e
