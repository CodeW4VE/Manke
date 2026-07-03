import asyncio
import io
import re
from enum import auto, Enum
from queue import Queue, Empty
from typing import NamedTuple, Any, List

import discord
from discord import Message, Webhook, app_commands
from discord.ext import commands
from discord.ext.commands import Context
import aiohttp

from chatbridge.common import logger
from chatbridge.core.network.protocol import ChatPayload
from chatbridge.impl.discord import stored
from chatbridge.impl.discord.config import DiscordConfig
from chatbridge.impl.discord.createDiscordAvatar import get_avatar_url
from chatbridge.impl.discord import online_rcon
from chatbridge.impl.discord.helps import CommandHelpMessageAll, CommandHelpMessage, StatsCommandHelpMessage
from chatbridge.impl.tis import bot_util


# Source images for the join/leave emojis. A custom emoji only renders in the
# guild it lives in, so the bot re-creates these in its own guild on startup.
ENTER_EMOJI_SRC = 'https://cdn.discordapp.com/emojis/1026913042539233310.png'
LEAVE_EMOJI_SRC = 'https://cdn.discordapp.com/emojis/1026913044313407518.png'


# --- MineWave emote bridge (auto-added) ---
import re as _re_emote, json as _json_emote, os as _os_emote
_emote_by_id = {}
_emote_by_name = {}
_emote_by_char = {}
try:
	_emote_path = _os_emote.path.join(_os_emote.getcwd(), 'emote_map.json')
	_emote_raw = _json_emote.load(open(_emote_path, encoding='utf-8'))
	for _en, _ev in _emote_raw.items():
		_mention = '<{}:{}:{}>'.format('a' if _ev.get('animated') else '', _en, _ev['id'])
		_emote_by_id[str(_ev['id'])] = _ev['char']
		_emote_by_name[_en.lower()] = _mention
		_emote_by_char[_ev['char']] = _mention
except Exception:
	pass
_DISCORD_EMOTE_RE = _re_emote.compile(r'<a?:(\w+):(\d+)>')
_SHORTCODE_RE = _re_emote.compile(r':([A-Za-z0-9_]+):')
def _discord_emotes_to_mc(text):
	try:
		return _DISCORD_EMOTE_RE.sub(lambda m: _emote_by_id.get(m.group(2), m.group(0)), text)
	except Exception:
		return text
def _mc_emotes_to_discord(text):
	try:
		text = _SHORTCODE_RE.sub(lambda m: _emote_by_name.get(m.group(1).lower(), m.group(0)), text)
		if _emote_by_char:
			text = ''.join(_emote_by_char.get(c, c) for c in text)
		return text
	except Exception:
		return text
# --- end emote bridge ---


# --- Manke stats collector (SQLite analytics) ---
import sqlite3 as _mk_sql, time as _mk_time, os as _mk_os, re as _mk_re
_MK_DB_PATH = _mk_os.path.join(_mk_os.getcwd(), 'manke_stats.db')
_mk_conn = None
_MK_CUSTOM_EMOJI_RE = _mk_re.compile(r'<a?:(\w+):(\d+)>')

def _manke_db():
	global _mk_conn
	if _mk_conn is None:
		conn = _mk_sql.connect(_MK_DB_PATH, check_same_thread=False)
		conn.execute('PRAGMA journal_mode=WAL')
		conn.executescript(
			'CREATE TABLE IF NOT EXISTS messages('
			'  msg_id INTEGER PRIMARY KEY, user_id INTEGER, channel_id INTEGER,'
			'  ts INTEGER, words INTEGER);'
			'CREATE INDEX IF NOT EXISTS ix_msg_ts ON messages(ts);'
			'CREATE INDEX IF NOT EXISTS ix_msg_user ON messages(user_id);'
			'CREATE TABLE IF NOT EXISTS voice_sessions('
			'  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,'
			'  channel_id INTEGER, join_ts INTEGER, leave_ts INTEGER);'
			'CREATE INDEX IF NOT EXISTS ix_voice_user ON voice_sessions(user_id);'
			'CREATE TABLE IF NOT EXISTS emoji_uses('
			'  id INTEGER PRIMARY KEY AUTOINCREMENT, emoji TEXT, user_id INTEGER,'
			'  ts INTEGER, source TEXT);'
			'CREATE INDEX IF NOT EXISTS ix_emoji ON emoji_uses(emoji);'
			'CREATE INDEX IF NOT EXISTS ix_emoji_ts ON emoji_uses(ts);'
			'CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);')
		conn.commit()
		_mk_conn = conn
	return _mk_conn

def _manke_count_message(msg_id, user_id, channel_id, ts, content):
	# Idempotent (msg_id PK): count a message once and its custom emojis.
	# Returns True if newly counted (so backfill re-runs don't double count).
	try:
		conn = _manke_db()
		words = len((content or '').split())
		cur = conn.execute(
			'INSERT OR IGNORE INTO messages(msg_id,user_id,channel_id,ts,words) VALUES(?,?,?,?,?)',
			(msg_id, user_id, channel_id, ts, words))
		if cur.rowcount:
			for m in _MK_CUSTOM_EMOJI_RE.finditer(content or ''):
				conn.execute('INSERT INTO emoji_uses(emoji,user_id,ts,source) VALUES(?,?,?,?)',
					(':{}:'.format(m.group(1)), user_id, ts, 'message'))
			conn.commit()
			return True
		return False
	except Exception:
		return False

def _manke_record_emoji(emoji, user_id, ts, source):
	try:
		conn = _manke_db()
		conn.execute('INSERT INTO emoji_uses(emoji,user_id,ts,source) VALUES(?,?,?,?)',
			(emoji, user_id, ts, source))
		conn.commit()
	except Exception:
		pass

def _manke_close_voice(user_id, leave_ts):
	# Close any open (leave_ts IS NULL) session for this user.
	try:
		conn = _manke_db()
		conn.execute('UPDATE voice_sessions SET leave_ts=? WHERE user_id=? AND leave_ts IS NULL',
			(leave_ts, user_id))
		conn.commit()
	except Exception:
		pass

def _manke_open_voice(user_id, channel_id, join_ts):
	try:
		conn = _manke_db()
		conn.execute('UPDATE voice_sessions SET leave_ts=? WHERE user_id=? AND leave_ts IS NULL',
			(join_ts, user_id))
		conn.execute('INSERT INTO voice_sessions(user_id,channel_id,join_ts,leave_ts) VALUES(?,?,?,NULL)',
			(user_id, channel_id, join_ts))
		conn.commit()
	except Exception:
		pass
# --- end Manke stats ---


# --- Manke card formatting helpers (module-level, reused by /me and /serverstats) ---
def _mk_kfmt(n):
	n = int(n)
	return ('{:.2f}'.format(n / 1000).rstrip('0').rstrip('.') + 'k') if n >= 1000 else str(n)
def _mk_hfmt(s):
	h = (s or 0) / 3600.0
	return '0' if h < 0.01 else '{:.2f}'.format(h).rstrip('0').rstrip('.')
def _mk_norm(a):
	mx = max(a) if a else 0
	return [(x / mx if mx else 0.0) for x in a]


# --- Manke stats card renderer (Pillow dashboard, Statbot-style) ---
_MK_FONT_DIR = _mk_os.path.join(_mk_os.getcwd(), 'fonts')
_mk_font_cache = {}
def _mk_font(name, size):
	key = (name, size)
	f = _mk_font_cache.get(key)
	if f is None:
		from PIL import ImageFont
		f = ImageFont.truetype(_mk_os.path.join(_MK_FONT_DIR, name), size)
		_mk_font_cache[key] = f
	return f

def _manke_render_me_card(data):
	"""Render a Statbot-style /me dashboard card. Returns PNG bytes."""
	from PIL import Image, ImageDraw, ImageFilter
	import io as _io
	S = 3
	W, H = 1280, 650
	def F(n, s):
		return _mk_font(n, int(s * S))
	f_name  = F('NotoSans-Bold.ttf', 44);    f_user = F('NotoSans-Regular.ttf', 25)
	f_sub   = F('NotoSans-SemiBold.ttf', 23); f_ptitle = F('NotoSans-Bold.ttf', 23)
	f_pilllbl = F('NotoSans-SemiBold.ttf', 16); f_pillval = F('NotoSans-SemiBold.ttf', 23)
	f_big   = F('NotoSans-Bold.ttf', 33);    f_unit = F('NotoSans-Regular.ttf', 21)
	f_day   = F('NotoSans-Bold.ttf', 22);    f_row = F('NotoSans-SemiBold.ttf', 23)
	f_foot  = F('NotoSans-SemiBold.ttf', 19); f_legend = F('NotoSans-SemiBold.ttf', 18)
	BG_TOP=(28,29,34); BG_BOT=(18,19,23); PANEL=(37,39,43); PANEL2=(33,35,39)
	SUBBOX=(28,30,34); DAYBOX=(48,51,56); INK=(243,244,246); MUTE=(149,153,160)
	FAINT=(110,114,121); GREEN=(67,209,122); PINK=(232,76,136); ACCENT=(124,138,255)
	canvas = Image.new('RGBA', (W*S, H*S), (0,0,0,0))
	d = ImageDraw.Draw(canvas)
	def rrect(x,y,w,h,r,fill,dd=None,corners=None):
		(dd or d).rounded_rectangle([x*S,y*S,(x+w)*S,(y+h)*S], radius=r*S, fill=fill, corners=corners)
	def rect(x,y,w,h,fill): d.rectangle([x*S,y*S,(x+w)*S,(y+h)*S], fill=fill)
	def ell(x,y,w,h,fill=None,outline=None,width=1): d.ellipse([x*S,y*S,(x+w)*S,(y+h)*S], fill=fill, outline=outline, width=int(width*S))
	def line(pts,fill,width): d.line([(p[0]*S,p[1]*S) for p in pts], fill=fill, width=int(width*S), joint='curve')
	def poly(pts,fill): d.polygon([(p[0]*S,p[1]*S) for p in pts], fill=fill)
	def arc(x,y,w,h,a0,a1,fill,width): d.arc([x*S,y*S,(x+w)*S,(y+h)*S], a0, a1, fill=fill, width=int(width*S))
	def txt(x,y,s,font,fill,anchor='la'): d.text((x*S,y*S), s, font=font, fill=fill, anchor=anchor)
	def tw(s,font): return d.textlength(s, font=font)/S
	def ic_trophy(cx,cy,col=MUTE):
		poly([(cx-11,cy-12),(cx+11,cy-12),(cx+6,cy+2),(cx-6,cy+2)],col); ell(cx-11,cy-15,22,7,fill=col)
		arc(cx-19,cy-12,12,16,40,200,col,2.4); arc(cx+7,cy-12,12,16,-20,140,col,2.4)
		rect(cx-2,cy+2,4,8,col); rrect(cx-8,cy+9,16,5,2,col)
	def ic_hash(cx,cy,col=MUTE):
		line([(cx-8,cy-9),(cx-11,cy+9)],col,2.4); line([(cx+11,cy-9),(cx+8,cy+9)],col,2.4)
		line([(cx-12,cy-4),(cx+12,cy-4)],col,2.4); line([(cx-13,cy+4),(cx+11,cy+4)],col,2.4)
	def ic_speaker(cx,cy,col=MUTE):
		rrect(cx-11,cy-5,6,10,1,col); poly([(cx-6,cy-5),(cx+1,cy-11),(cx+1,cy+11),(cx-6,cy+5)],col)
		arc(cx-1,cy-9,14,18,-55,55,col,2.2); arc(cx+2,cy-5,9,10,-55,55,col,2.2)
	def ic_gamepad(cx,cy,col=MUTE):
		rrect(cx-13,cy-6,26,13,6,col); ell(cx-9,cy-2,5,5,fill=BG_BOT); ell(cx+5,cy-2,5,5,fill=BG_BOT)
	def ic_chart(cx,cy,col=MUTE):
		line([(cx-12,cy-9),(cx-12,cy+9),(cx+12,cy+9)],col,2.2)
		line([(cx-8,cy+3),(cx-2,cy-4),(cx+3,cy),(cx+11,cy-9)],col,2.6)
	_ICONS = {'trophy':ic_trophy,'hash':ic_hash,'speaker':ic_speaker,'gamepad':ic_gamepad,'chart':ic_chart}
	# background gradient + rounded
	grad = Image.new('RGB', (1, H*S))
	for yy in range(H*S):
		t = yy/(H*S); grad.putpixel((0,yy), tuple(int(BG_TOP[i]+(BG_BOT[i]-BG_TOP[i])*t) for i in range(3)))
	grad = grad.resize((W*S, H*S))
	m0 = Image.new('L', (W*S, H*S), 0); ImageDraw.Draw(m0).rounded_rectangle([0,0,W*S,H*S], radius=28*S, fill=255)
	canvas.paste(grad, (0,0), m0)
	# panel shadows
	PX,PY,PGAP = 32,128,20; PW=(W-2*PX-2*PGAP)//3; PH=250; RY=PY+PH+20; RH=212; LW=600; CX=PX+LW+20; CW=W-PX-CX
	panels=[(PX,PY,PW,PH),(PX+PW+PGAP,PY,PW,PH),(PX+2*(PW+PGAP),PY,PW,PH),(PX,RY,LW,RH),(CX,RY,CW,RH)]
	sh = Image.new('RGBA',(W*S,H*S),(0,0,0,0)); shd = ImageDraw.Draw(sh)
	for (x,y,w,h) in panels: rrect(x,y+3,w,h,18,(0,0,0,120),dd=shd)
	sh = sh.filter(ImageFilter.GaussianBlur(7*S)); canvas = Image.alpha_composite(canvas, sh); d = ImageDraw.Draw(canvas)
	# header
	ax,ay,asz = 34,24,96
	am = Image.new('L',(asz*S,asz*S),0); ImageDraw.Draw(am).ellipse([0,0,asz*S,asz*S],fill=255)
	avbytes = data.get('avatar')
	if avbytes:
		try:
			av = Image.open(_io.BytesIO(avbytes)).convert('RGBA').resize((asz*S,asz*S))
		except Exception:
			av = None
	else:
		av = None
	if av is None:
		av = Image.new('RGBA',(asz*S,asz*S),ACCENT)
		ImageDraw.Draw(av).text((asz*S/2,asz*S/2-4*S), data.get('initial','?'), font=F('NotoSans-Bold.ttf',54), fill=INK, anchor='mm')
	ell(ax-2,ay-2,asz+4,asz+4,outline=(60,63,69),width=3); canvas.paste(av,(ax*S,ay*S),am); d=ImageDraw.Draw(canvas)
	hx = ax+asz+24
	txt(hx,ay+4,data['name'],f_name,INK)
	txt(hx+tw(data['name'],f_name)+14, ay+26, data.get('username',''), f_user, MUTE)
	rrect(hx,ay+62,26,26,8,ACCENT); txt(hx+13,ay+75,'MW',F('NotoSans-Bold.ttf',13),INK,anchor='mm')
	txt(hx+38,ay+62,data.get('sub','MineWave'),f_sub,(206,208,212))
	def pill(x,label,value):
		rrect(x,22,234,28,8,PANEL2); txt(x+15,27,label,f_pilllbl,MUTE)
		rrect(x,56,234,40,8,PANEL2); txt(x+15,64,value,f_pillval,INK)
	_pills = data.get('pills') or [('Created On',data.get('created','—')),('Joined On',data.get('joined','—'))]
	_px = W-32-234
	for (lb,vl) in reversed(_pills):
		pill(_px,lb,vl); _px -= (234+18)
	# row 1
	def ptitle(x,y,w,title,iconkey):
		txt(x+22,y+17,title,f_ptitle,INK); _ICONS[iconkey](x+w-26,y+30)
	p1 = data.get('panel1') or {'title':'Server Ranks','icon':'trophy','rows':data.get('ranks',[('','—'),('','—')])}
	_smallval = p1.get('smallval')
	_vfont = f_row if _smallval else f_big
	x=PX; rrect(x,PY,PW,PH,18,PANEL); ptitle(x,PY,PW,p1['title'],p1.get('icon','trophy'))
	def rankbox(bx,by,bw,label,val):
		rrect(bx,by,bw,80,13,SUBBOX); txt(bx+22,by+27,label,f_row,INK)
		txt(bx+bw-22,by+(27 if _smallval else 24),val,_vfont,INK,anchor='ra')
	rankbox(x+18,PY+60,PW-36,p1['rows'][0][0],p1['rows'][0][1])
	rankbox(x+18,PY+150,PW-36,p1['rows'][1][0],p1['rows'][1][1])
	def statrow(bx,by,bw,day,val,unit):
		rrect(bx,by,bw,56,12,SUBBOX); rrect(bx,by,72,56,12,DAYBOX,corners=(True,False,False,True))
		txt(bx+36,by+28,day,f_day,INK,anchor='mm'); txt(bx+92,by+14,val,f_big,INK)
		txt(bx+92+tw(val,f_big)+12,by+24,unit,f_unit,MUTE)
	x=PX+PW+PGAP; rrect(x,PY,PW,PH,18,PANEL); ptitle(x,PY,PW,'Messages','hash')
	for i,(day,val,unit) in enumerate(data['messages']): statrow(x+18,PY+58+i*64,PW-36,day,val,unit)
	x=PX+2*(PW+PGAP); rrect(x,PY,PW,PH,18,PANEL); ptitle(x,PY,PW,'Voice Activity','speaker')
	for i,(day,val,unit) in enumerate(data['voice']): statrow(x+18,PY+58+i*64,PW-36,day,val,unit)
	# row 2 left
	rrect(PX,RY,LW,RH,18,PANEL); txt(PX+22,RY+16,'Top Channels & Applications',f_ptitle,INK); ic_chart(PX+LW-26,RY+29)
	def chanrow(by,iconkey,name,val,accent=False):
		bx=PX+20; rrect(bx,by,46,46,11,DAYBOX); _ICONS[iconkey](bx+23,by+23)
		rrect(bx+56,by,300,46,11,SUBBOX)
		if name: txt(bx+74,by+23,name,f_row,ACCENT if accent else INK,anchor='lm')
		if val: txt(bx+372,by+23,val,f_row,INK,anchor='lm')
	for i,row in enumerate(data['rows']):
		chanrow(RY+58+i*54, row['icon'], row.get('name'), row.get('val'), row.get('accent',False))
	# row 2 right - charts
	rrect(CX,RY,CW,RH,18,PANEL); txt(CX+22,RY+16,'Charts',f_ptitle,INK)
	ell(CX+CW-250,RY+22,15,15,fill=GREEN); txt(CX+CW-228,RY+18,'Message',f_legend,INK)
	ell(CX+CW-118,RY+22,15,15,fill=PINK); txt(CX+CW-96,RY+18,'Voice',f_legend,INK)
	gx0,gy0,gx1,gy1 = CX+22,RY+62,CX+CW-22,RY+RH-22
	def curve(vals,color,fillcol):
		if not vals or len(vals)<2: return
		n=len(vals); pts=[(gx0+(gx1-gx0)*i/(n-1), gy1-(gy1-gy0)*max(0.0,min(1.0,v))) for i,v in enumerate(vals)]
		poly([(gx0,gy1)]+pts+[(gx1,gy1)], fillcol); line(pts,color,3)
	curve(data.get('chart_msg'),GREEN,(67,209,122,40)); curve(data.get('chart_voice'),PINK,(232,76,136,40))
	# footer
	txt(PX+6,H-36,'Server Lookback: '+data.get('lookback','Last 30 days'),f_foot,MUTE)
	base='Server Lookback: '+data.get('lookback','Last 30 days')
	txt(PX+6+tw(base,f_foot)+16,H-36,'•  Timezone: UTC',f_foot,FAINT)
	txt(W-34,H-36,'Manke stats',f_foot,FAINT,anchor='ra')
	out = canvas.resize((W,H), Image.LANCZOS)
	buf = _io.BytesIO(); out.save(buf,'PNG'); buf.seek(0)
	return buf.getvalue()
# --- end card renderer ---


# --- MineWave stats help (auto-added) ---
WAVE_STATS_HELP = (
	"**MineWave stats** (data from the SMP)\n"
	"Anyone can run these here. Format: `!!stats <category> <thing>`\n"
	"```\n"
	"!!stats killed villager        kills of a mob\n"
	"!!stats mined stone            blocks mined\n"
	"!!stats used diamond_pickaxe   item uses\n"
	"!!stats crafted bread          items crafted\n"
	"!!stats picked_up diamond      items picked up\n"
	"!!stats custom jump            custom stats (jumps, deaths...)\n"
	"!!stats timeplayed             time played, in hours (ours)\n"
	"!!stats help                   this message\n"
	"```\n"
	"Add `-bot` to include bots, `-all` to show the full list.\n"
	"Categories: killed, killed_by, mined, used, crafted, broken, picked_up, dropped, custom."
)
# --- end stats help ---


# --- Diggy total (RCON to the smp + daily snapshots for deltas) ---
import socket as _dg_socket
import struct as _dg_struct
import re as _dg_re
import datetime as _dg_dt
_DG_HOST = _os_emote.environ.get('MW_DIGGY_HOST', 'smp-container')  # MC container for Diggy RCON
_DG_PORT = int(_os_emote.environ.get('MW_DIGGY_RCON_PORT', '25561'))
_DG_PW = _os_emote.environ.get('MW_RCON_PASSWORD', 'changeme')  # never hard-code
_DG_HISTORY = '/home/container/diggy_history.json'
# (key, scoreboard objective, emoji) ordered by size
_DG_TOOLS = [
	('pickaxe', 'dig-pickaxe', '⛏️'),
	('shovel', 'dig-shovel', '\U0001f9f9'),
	('axe', 'dig-axe', '\U0001fa93'),
	('hoe', 'dig-hoe', '\U0001f33e'),
	('shears', 'dig-shears', '✂️'),
]

def _dg_pkt(req_id, ptype, body):
	data = _dg_struct.pack('<ii', req_id, ptype) + body.encode('utf8') + b'\x00\x00'
	return _dg_struct.pack('<i', len(data)) + data

def _dg_recv(sock):
	ln = _dg_struct.unpack('<i', sock.recv(4))[0]
	buf = b''
	while len(buf) < ln:
		buf += sock.recv(ln - len(buf))
	return buf[8:-2].decode('utf8', 'replace')

def _dg_rcon(cmds):
	sock = _dg_socket.create_connection((_DG_HOST, _DG_PORT), 8)
	try:
		sock.sendall(_dg_pkt(1, 3, _DG_PW))
		_dg_recv(sock)
		out = []
		for c in cmds:
			sock.sendall(_dg_pkt(2, 2, c))
			out.append(_dg_recv(sock))
		return out
	finally:
		sock.close()

def _dg_parse(resp):
	m = _dg_re.search(r'has (-?\d+)', resp)
	return int(m.group(1)) if m else None

def diggy_totals():
	"""Blocking RCON read of the Diggy totals. Returns (grand_total, {tool: n})."""
	cmds = ['scoreboard players get Total dig-all']
	cmds += ['scoreboard players get Total ' + obj for _k, obj, _e in _DG_TOOLS]
	resp = _dg_rcon(cmds)
	total = _dg_parse(resp[0])
	tools = {}
	for i, (k, _obj, _e) in enumerate(_DG_TOOLS):
		tools[k] = _dg_parse(resp[i + 1])
	return total, tools

def diggy_deltas(total):
	"""Compute since-week/month/year deltas from the daily snapshot history."""
	try:
		with open(_DG_HISTORY, encoding='utf-8') as f:
			hist = _json_we.load(f)
	except Exception:
		return None
	if not hist:
		return None
	dates = sorted(hist.keys())
	today = _dg_dt.date.today()
	def base_before(days):
		target = (today - _dg_dt.timedelta(days=days)).isoformat()
		older = [d for d in dates if d <= target]
		if not older:
			return None
		return hist[older[-1]].get('total')
	out = {'first': dates[0]}
	for label, days in (('week', 7), ('month', 30), ('year', 365)):
		base = base_before(days)
		out[label] = (total - base) if (base is not None and total is not None) else None
	return out

_DG_DIGGERS = '/home/container/digger_history.json'
_PLAY_BOARD = '/home/container/playtime_board.json'

def dg_num(v):
	try:
		v = int(v)
	except Exception:
		return str(v)
	if abs(v) >= 1000000:
		return '{:.1f}M'.format(v / 1000000.0)
	if abs(v) >= 1000:
		return '{:.1f}k'.format(v / 1000.0)
	return str(v)

def diggy_top_diggers():
	"""All-time top digger + top mover per week/month/year from the snapshots."""
	try:
		with open(_DG_DIGGERS, encoding='utf-8') as f:
			hist = _json_we.load(f)
	except Exception:
		return None
	if not hist:
		return None
	dates = sorted(hist.keys())
	latest = hist[dates[-1]] or {}
	res = {}
	if latest:
		nm, v = max(latest.items(), key=lambda x: x[1])
		res['alltime'] = (nm, v)
	today = _dg_dt.date.today()
	def board_before(days):
		target = (today - _dg_dt.timedelta(days=days)).isoformat()
		older = [d for d in dates if d <= target]
		return hist[older[-1]] if older else None
	for label, days in (('week', 7), ('month', 30), ('year', 365)):
		base = board_before(days)
		if base is None or not latest:
			res[label] = None
			continue
		deltas = {nm: latest.get(nm, 0) - base.get(nm, 0) for nm in latest}
		deltas = {k: v for k, v in deltas.items() if v > 0}
		res[label] = (max(deltas, key=deltas.get), max(deltas.values())) if deltas else None
	return res

def playtime_board_data():
	try:
		with open(_PLAY_BOARD, encoding='utf-8') as f:
			return _json_we.load(f)
	except Exception:
		return None

def diggy_all_diggers():
	"""Full ranked list of every digger from the latest snapshot: [(name, dig), ...]."""
	try:
		with open(_DG_DIGGERS, encoding='utf-8') as f:
			hist = _json_we.load(f)
	except Exception:
		return None
	if not hist:
		return None
	latest = hist[sorted(hist.keys())[-1]] or {}
	return sorted(latest.items(), key=lambda x: -x[1])
# --- end Diggy ---


# --- MineWave World Eater (auto-added) ---
import os as _os_we
import json as _json_we
import time as _time_we

WE_CHANNEL_ID = 1520858279037894656
WE_DIR = '/home/container/we_tiler'
WE_PY = _os_we.path.join(WE_DIR, 'we_venv', 'bin', 'python')
WE_SCRIPT = _os_we.path.join(WE_DIR, 'we_tiler.py')
WE_STATS = _os_we.path.join(WE_DIR, 'we_stats.json')
_WE_SEM = asyncio.Semaphore(1)  # una generacion a la vez


async def _we_run(width, length):
	"""Llama al CLI we_tiler.py en subproceso. Devuelve (returncode, stdout, stderr)."""
	args = [WE_PY, WE_SCRIPT, str(width)]
	if length is not None:
		args.append(str(length))
	async with _WE_SEM:
		proc = await asyncio.create_subprocess_exec(
			*args, cwd=WE_DIR,
			stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
		out, err = await proc.communicate()
	return proc.returncode, out.decode('utf-8', 'replace').strip(), err.decode('utf-8', 'replace').strip()


def _we_record(user, suffix):
	"""Cuenta una generacion exitosa en we_stats.json (no rompe si falla)."""
	try:
		try:
			with open(WE_STATS, 'r', encoding='utf-8') as f:
				d = _json_we.load(f)
		except Exception:
			d = {}
		d['total'] = d.get('total', 0) + 1
		bu = d.setdefault('by_user', {})
		e = bu.setdefault(str(user.id), {'name': str(user), 'count': 0})
		e['name'] = str(user)
		e['count'] = e.get('count', 0) + 1
		bs = d.setdefault('by_size', {})
		bs[suffix] = bs.get(suffix, 0) + 1
		d['last'] = {'user': str(user), 'size': suffix, 'ts': int(_time_we.time())}
		tmp = WE_STATS + '.tmp'
		with open(tmp, 'w', encoding='utf-8') as f:
			_json_we.dump(d, f)
		_os_we.replace(tmp, WE_STATS)
	except Exception:
		pass


class WeModal(discord.ui.Modal, title='Generate your World Eater'):
	size = discord.ui.TextInput(label='Size (width)', placeholder='e.g. 272', required=True, max_length=5)
	length = discord.ui.TextInput(label='Length (optional, empty = square)', required=False, max_length=5)

	async def on_submit(self, interaction: discord.Interaction):
		await interaction.response.defer(ephemeral=True, thinking=True)
		try:
			w = int(str(self.size.value).strip())
			lraw = str(self.length.value).strip()
			l = int(lraw) if lraw else None
		except ValueError:
			await interaction.followup.send('Sizes must be whole numbers.', ephemeral=True)
			return
		try:
			rc, out, err = await _we_run(w, l)
		except Exception as e:
			await interaction.followup.send('Failed to launch the generator: {}'.format(e), ephemeral=True)
			return
		if rc != 0:
			if rc == 2:
				msg = 'Too small. {}'.format(err)
			elif rc == 3:
				msg = 'Too large. {}'.format(err)
			else:
				msg = err or 'unknown error'
			await interaction.followup.send("Couldn't generate it: {}".format(msg), ephemeral=True)
			return
		suffix = str(w) if (l is None or l == w) else '{}x{}'.format(w, l)
		try:
			await interaction.followup.send(
				content="Here's your World Eater **{}**. Happy perimeter!".format(suffix),
				file=discord.File(out), ephemeral=True)
			_we_record(interaction.user, suffix)
		except Exception as e:
			await interaction.followup.send("It generated but I couldn't upload the file: {}".format(e), ephemeral=True)


class WeView(discord.ui.View):
	def __init__(self):
		super().__init__(timeout=None)  # persistente

	@discord.ui.button(label='Generate your World Eater', style=discord.ButtonStyle.success,
	                   custom_id='mw_we_generate')
	async def generate(self, interaction: discord.Interaction, button: discord.ui.Button):
		await interaction.response.send_modal(WeModal())
# --- end MineWave World Eater ---


class MessageDataType(Enum):
	CHAT = auto()
	EMBED = auto()
	TEXT = auto()


# --- MineWave FAQ (auto-added) ---
import json as _json_faq, os as _os_faq

FAQ_PATH = _os_faq.path.join(_os_faq.getcwd(), 'faq.json')
_faq_cache = {'mtime': -1, 'data': {}}


def _faq_load():
	"""Carga faq.json con cache por mtime: los admins editan el archivo por SSH
	y se refleja al instante, sin reiniciar el bot."""
	try:
		mtime = _os_faq.stat(FAQ_PATH).st_mtime
		if mtime != _faq_cache['mtime']:
			with open(FAQ_PATH, encoding='utf-8') as f:
				_faq_cache['data'] = _json_faq.load(f)
			_faq_cache['mtime'] = mtime
	except Exception:
		pass
	return _faq_cache['data']


# --- end FAQ ---


class MessageData(NamedTuple):
	channel: int
	data: Any
	type: MessageDataType


class DiscordBot(commands.Bot):
	def __init__(self, command_prefix, **options):
		options['help_command'] = None
		super().__init__(command_prefix, **options)
		self.messages = Queue()
		self._head_emojis = {}      # emoji name -> markup string (application emojis)
		self._emojis_loaded = False
		self._enter_emoji = '\U0001F7E2'  # green circle fallback
		self._leave_emoji = '\U0001F534'  # red circle fallback
		self.logger = logger.ChatBridgeLogger('Bot', file_handler=stored.client.logger.file_handler)
		try:
			from google_trans_new import google_translator
			self.translator = google_translator()
		except Exception as e:
			self.logger.error('Failed to import google translator: {} {}'.format(type(e), e))
			self.translator = None

	@property
	def config(self) -> DiscordConfig:
		return stored.config

	def start_running(self):
		self.logger.info('Starting the bot')
		self.run(self.config.bot_token)

	async def listeningMessage(self):
		self.logger.info('Message listening looping...')
		try:
			channel_chat = self.get_channel(self.config.channel_for_chat)
			while True:
				try:
					message_data = self.messages.get(block=False)  # type: MessageData
				except Empty:
					await asyncio.sleep(0.05)
					continue
				data = message_data.data
				if message_data.type == MessageDataType.CHAT:  # chat message
					assert isinstance(data, tuple)
					sender: str = data[0]
					payload: ChatPayload = data[1]
					# if self.translator is not None:
					# 	try:
					# 		translation = self.translator.translate(data.message, lang_tgt='en')
					# 		dest = 'en'
					# 		if translation.src != dest:
					# 			message += '   | [{} -> {}] {}'.format(translation.src, dest, translation.text)
					# 	except:
					# 		self.logger.error('Translate fail')
					mcName = payload.author

					if mcName == "":
						message_words = payload.message.split()
						# join/leave -> show as the player (webhook), e.g. *(left SMP)*
						if len(message_words) >= 3 and message_words[1] in ("joined", "left"):
							mcName = message_words[0]
							payload.message = "*({} {})*".format(message_words[1], message_words[2].upper())
						else:
							# server messages, send normally
							await channel_chat.send(payload.formatted_str())
							continue

					if not mcName in stored.avatar_cache:
						print('MC name "' + mcName + '" not saved, uploading new image')
						# Run the (blocking) skin download + imgbb upload in a thread so it
						# does NOT freeze the event loop (which would make slash commands
						# like /online time out with "did not respond").
						stored.avatar_cache[mcName] = await asyncio.get_event_loop().run_in_executor(
							None, get_avatar_url, mcName, stored.config.imgbb_key)

					customUsername = mcName + " [" + sender + "]"

					async with aiohttp.ClientSession() as session:
							webhook = Webhook.from_url(stored.config.webhook_url, session=session)
							await webhook.send(
								content=_mc_emotes_to_discord(payload.message), 
								username=customUsername,
								avatar_url=stored.avatar_cache[mcName]
							)

					#await channel_chat.send(self.format_message_text('[{}] {}'.format(sender, payload.formatted_str())))
				elif message_data.type == MessageDataType.EMBED:  # embed
					assert isinstance(data, discord.Embed)
					self.logger.debug('Sending embed')
					await self.get_channel(message_data.channel).send(embed=data)
				elif message_data.type == MessageDataType.TEXT:
					await self.get_channel(message_data.channel).send(self.format_message_text(str(data)))
				else:
					self.logger.debug('Unknown messageData type {}'.format(message_data.data))
		except:
			self.logger.exception('Error looping discord bot')
			await self.close()

	async def ensure_head_emojis(self):
		# Load the application emojis we've already created (they persist on
		# Discord across restarts) so we don't recreate them.
		if self._emojis_loaded:
			return
		try:
			for e in await self.fetch_application_emojis():
				self._head_emojis[e.name] = str(e)
		except Exception:
			self.logger.exception('failed to load application emojis')
		self._emojis_loaded = True

	async def head_emoji(self, player):
		# Returns the markup for a per-player head emoji, creating it once if
		# needed. Returns '' on any failure so the list still shows the name.
		name = 'mwh_' + re.sub(r'[^a-z0-9_]', '', player.lower())[:27]
		if len(name) < 2:
			name += 'xx'
		if name in self._head_emojis:
			return self._head_emojis[name]
		try:
			async with aiohttp.ClientSession() as session:
				async with session.get('https://mc-heads.net/avatar/{}/64.png'.format(player)) as resp:
					data = await resp.read()
			emoji = await self.create_application_emoji(name=name, image=data)
			self._head_emojis[name] = str(emoji)
			return str(emoji)
		except Exception:
			# name might already exist -> reload once and use it if present
			try:
				for e in await self.fetch_application_emojis():
					self._head_emojis[e.name] = str(e)
				if name in self._head_emojis:
					return self._head_emojis[name]
			except Exception:
				pass
			return ''

	async def _ensure_movement_emojis(self):
		# A custom emoji only renders in its own guild, so (re)create the join/leave
		# emojis in this bot's guild from the source images. Falls back to unicode.
		channel = self.get_channel(self.config.channel_for_chat)
		guild = channel.guild if channel is not None else None
		if guild is None:
			return
		existing = {e.name: e for e in guild.emojis}

		async def ensure(name, url, fallback):
			if name in existing:
				return str(existing[name])
			try:
				async with aiohttp.ClientSession() as session:
					async with session.get(url) as resp:
						data = await resp.read()
				emoji = await guild.create_custom_emoji(name=name, image=data)
				return str(emoji)
			except Exception:
				self.logger.exception('failed to create emoji {}'.format(name))
				return fallback

		self._enter_emoji = await ensure('mw_enter', ENTER_EMOJI_SRC, self._enter_emoji)
		self._leave_emoji = await ensure('mw_leave', LEAVE_EMOJI_SRC, self._leave_emoji)
		self.logger.info('Movement emojis -> enter={} leave={}'.format(self._enter_emoji, self._leave_emoji))

	# Auto-role: give every (non-bot) new member the @User role on join.
	# Needs the Server Members intent (enabled in create_bot + Dev Portal) and
	# the bot's role above @User in the role hierarchy.
	AUTO_ROLE_ID = 615335347471122452  # @User

	async def on_member_join(self, member: discord.Member):
		if member.bot:
			return
		role = member.guild.get_role(self.AUTO_ROLE_ID)
		if role is None:
			self.logger.error('on_member_join: auto-role {} not found in guild'.format(self.AUTO_ROLE_ID))
			return
		try:
			await member.add_roles(role, reason='Auto-role on join')
			self.logger.info('Auto-role {} given to {}'.format(role.name, member))
		except discord.Forbidden:
			self.logger.error('on_member_join: missing permission/hierarchy to give {} to {} (is MineWaveBOT above @User?)'.format(role.name, member))
		except Exception as e:
			self.logger.error('on_member_join failed for {}: {}'.format(member, e))

	# --- Server logs + streaming role (auto-added) ---
	LOG_CHANNEL_ID = 615268587816615942  # #logs
	STREAM_ROLE_ID = 751882515228131468  # @STREAMEANDO!

	async def _send_log(self, embed):
		try:
			ch = self.get_channel(self.LOG_CHANNEL_ID)
			if ch is not None:
				await ch.send(embed=embed)
		except Exception as e:
			self.logger.error('_send_log failed: {}'.format(e))

	async def on_member_remove(self, member: discord.Member):
		embed = discord.Embed(description='\U0001F4E4 **{}** se fue del server'.format(member),
							  color=0xE67E22, timestamp=discord.utils.utcnow())
		try:
			embed.set_author(name=str(member), icon_url=member.display_avatar.url)
		except Exception:
			pass
		await self._send_log(embed)

	async def on_message_delete(self, message: Message):
		if message.guild is None or message.author.bot:
			return
		content = message.content or '(sin texto o no cacheado)'
		if len(content) > 1024:
			content = content[:1021] + '...'
		embed = discord.Embed(title='\U0001F5D1️ Mensaje borrado', color=0xED4245,
							  timestamp=discord.utils.utcnow())
		embed.add_field(name='Autor', value='{} ({})'.format(message.author.mention, message.author), inline=True)
		embed.add_field(name='Canal', value=message.channel.mention, inline=True)
		embed.add_field(name='Contenido', value=content, inline=False)
		if message.attachments:
			embed.add_field(name='Adjuntos', value='\n'.join(a.url for a in message.attachments)[:1024], inline=False)
		await self._send_log(embed)

	async def on_message_edit(self, before: Message, after: Message):
		if after.guild is None or after.author.bot:
			return
		if before.content == after.content:
			return
		embed = discord.Embed(title='✏️ Mensaje editado', color=0xF1C40F,
							  timestamp=discord.utils.utcnow())
		embed.add_field(name='Autor', value='{} ({})'.format(after.author.mention, after.author), inline=True)
		embed.add_field(name='Canal', value='{} · [ir al mensaje]({})'.format(after.channel.mention, after.jump_url), inline=True)
		embed.add_field(name='Antes', value=(before.content or '(vacio)')[:1024], inline=False)
		embed.add_field(name='Despues', value=(after.content or '(vacio)')[:1024], inline=False)
		await self._send_log(embed)

	async def on_audit_log_entry_create(self, entry):
		try:
			a = entry.action
			if a == discord.AuditLogAction.kick:
				title, color = '\U0001F462 Expulsado (kick)', 0xE67E22
			elif a == discord.AuditLogAction.ban:
				title, color = '\U0001F528 Baneado', 0xE74C3C
			elif a == discord.AuditLogAction.unban:
				title, color = '♻️ Desbaneado', 0x2ECC71
			else:
				return
			embed = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
			embed.add_field(name='Usuario', value=str(entry.target), inline=True)
			embed.add_field(name='Por', value=str(entry.user), inline=True)
			if entry.reason:
				embed.add_field(name='Motivo', value=entry.reason[:1024], inline=False)
			await self._send_log(embed)
		except Exception as e:
			self.logger.error('on_audit_log_entry_create failed: {}'.format(e))

	async def on_guild_channel_create(self, channel):
		embed = discord.Embed(description='\U0001F4C1 Canal creado: `{}`'.format(channel.name),
							  color=0x3498DB, timestamp=discord.utils.utcnow())
		await self._send_log(embed)

	async def on_guild_channel_delete(self, channel):
		embed = discord.Embed(description='\U0001F5C2️ Canal borrado: `{}`'.format(channel.name),
							  color=0x3498DB, timestamp=discord.utils.utcnow())
		await self._send_log(embed)

	async def on_guild_channel_update(self, before, after):
		changes = []
		if before.name != after.name:
			changes.append('Nombre: `{}` → `{}`'.format(before.name, after.name))
		if getattr(before, 'topic', None) != getattr(after, 'topic', None):
			changes.append('Topico cambiado')
		if getattr(before, 'overwrites', None) != getattr(after, 'overwrites', None):
			changes.append('Permisos cambiados')
		if not changes:
			return
		desc = getattr(after, 'mention', after.name) + '\n' + '\n'.join(changes)
		embed = discord.Embed(title='\U0001F527 Canal modificado', description=desc,
							  color=0x3498DB, timestamp=discord.utils.utcnow())
		await self._send_log(embed)

	async def on_presence_update(self, before: discord.Member, after: discord.Member):
		role = after.guild.get_role(self.STREAM_ROLE_ID)
		if role is None:
			return
		streaming = any(getattr(act, 'type', None) == discord.ActivityType.streaming for act in after.activities)
		has = role in after.roles
		try:
			if streaming and not has:
				await after.add_roles(role, reason='Empezo a streamear')
				self.logger.info('Stream role given to {}'.format(after))
			elif not streaming and has:
				await after.remove_roles(role, reason='Dejo de streamear')
				self.logger.info('Stream role removed from {}'.format(after))
		except discord.Forbidden:
			self.logger.error('presence: cannot manage stream role for {} (hierarchy?)'.format(after))
		except Exception as e:
			self.logger.error('on_presence_update failed: {}'.format(e))
	# --- end server logs + streaming role ---

	async def on_ready(self):
		self.logger.info(f'Logged in as {self.user}')
		# Persistent World Eater button: register the view once so it keeps
		# working across bot restarts (custom_id 'mw_we_generate').
		if not getattr(self, '_we_view_added', False):
			try:
				self.add_view(WeView())
				self._we_view_added = True
				self.logger.info('World Eater view registered')
			except Exception as e:
				self.logger.error('World Eater view register failed: {}'.format(e))
		# Join/leave emojis disabled for now (guild emoji slots are full).
		# await self._ensure_movement_emojis()
		# Register the /online slash command. Sync per-guild (instant) for the
		# guild that owns the chat channel; fall back to a global sync.
		try:
			channel = self.get_channel(self.config.channel_for_chat)
			if channel is not None and channel.guild is not None:
				self.tree.copy_global_to(guild=channel.guild)
				await self.tree.sync(guild=channel.guild)
				self.logger.info('Slash commands synced to guild {}'.format(channel.guild.id))
			else:
				await self.tree.sync()
				self.logger.info('Slash commands synced globally')
		except Exception as e:
			self.logger.error('Slash command sync failed: {}'.format(e))
		# Manke stats: drop voice sessions left open by a previous crash/restart
		# (zero-duration, so downtime isn't counted), then open fresh ones for
		# whoever is already connected right now.
		try:
			conn = _manke_db()
			conn.execute('UPDATE voice_sessions SET leave_ts=join_ts WHERE leave_ts IS NULL')
			conn.commit()
			now = int(_mk_time.time())
			for guild in self.guilds:
				afk_id = guild.afk_channel.id if guild.afk_channel is not None else None
				for vc in guild.voice_channels:
					if vc.id == afk_id:
						continue
					for member in vc.members:
						if not member.bot:
							_manke_open_voice(member.id, vc.id, now)
			self.logger.info('Manke stats: voice sessions seeded')
		except Exception as e:
			self.logger.error('Manke stats voice seed failed: {}'.format(e))
		await self.listeningMessage()

	async def on_voice_state_update(self, member, before, after):
		# Manke stats: accumulate voice time (join -> leave), skipping the AFK channel.
		if member.bot:
			return
		before_ch = before.channel.id if before.channel else None
		after_ch = after.channel.id if after.channel else None
		if before_ch == after_ch:
			return  # mute/deaf/stream toggle, not an actual move
		now = int(_mk_time.time())
		afk_id = None
		if member.guild is not None and member.guild.afk_channel is not None:
			afk_id = member.guild.afk_channel.id
		if before_ch is not None:
			_manke_close_voice(member.id, now)
		if after_ch is not None and after_ch != afk_id:
			_manke_open_voice(member.id, after_ch, now)

	async def on_raw_reaction_add(self, payload):
		# Manke stats: count emoji reactions (custom -> :name:, unicode -> the char)
		try:
			if payload.member is not None and payload.member.bot:
				return
			if self.user is not None and payload.user_id == self.user.id:
				return
			emoji = payload.emoji
			name = ':{}:'.format(emoji.name) if getattr(emoji, 'id', None) else str(emoji)
			_manke_record_emoji(name, payload.user_id, int(_mk_time.time()), 'reaction')
		except Exception:
			pass

	async def _reply_context(self, message: Message) -> str:
		# If this Discord message is a reply, build a short prefix so MC players
		# can see who/what is being replied to: '↪ Author: «snippet…» '
		ref = getattr(message, 'reference', None)
		if ref is None:
			return ''
		orig = ref.resolved
		if orig is None and getattr(ref, 'message_id', None) is not None:
			try:
				orig = await message.channel.fetch_message(ref.message_id)
			except Exception:
				return ''
		if orig is None or isinstance(orig, discord.DeletedReferencedMessage):
			return ''
		try:
			ref_author = orig.author.display_name
		except Exception:
			ref_author = getattr(getattr(orig, 'author', None), 'name', '?')
		snippet = ' '.join(_discord_emotes_to_mc(orig.content or '').split())
		if not snippet:
			if getattr(orig, 'attachments', None):
				snippet = '[archivo]'
			elif getattr(orig, 'embeds', None):
				snippet = '[embed]'
			else:
				snippet = '...'
		if len(snippet) > 30:
			snippet = snippet[:30].rstrip() + '…'
		return '↪ {}: «{}» '.format(ref_author, snippet)

	async def on_message(self, message: Message):
		# Manke stats: count every human guild message (any channel), before filters
		if message.guild is not None and not message.author.bot:
			_manke_count_message(message.id, message.author.id, message.channel.id,
				int(message.created_at.timestamp()), message.content)
		#ignores all bot messages
		if message.author.bot:
			return
		if message.channel.id in self.config.channels_for_command or message.channel.id == self.config.channel_for_chat:
			msg_debug = f'{message.channel}: {message.author}: {message.author.name}: {message.content}'
			args = message.content.split(' ')
			# Command
			if args[0].startswith(self.config.command_prefix) and message.channel.id in self.config.channels_for_command:
				self.logger.info('Command: {}'.format(msg_debug))
				await super().on_message(message)
				if args[0] != '!!qq':
					return
			# Chat
			if message.channel.id == self.config.channel_for_chat:
				self.logger.info('Chat: {}'.format(msg_debug))
				reply_prefix = await self._reply_context(message)
				stored.client.broadcast_chat(reply_prefix + _discord_emotes_to_mc(message.content), author=message.author.name)

	def add_message(self, data, channel_id, t):
		self.messages.put(MessageData(data=data, channel=channel_id, type=t))

	def add_embed(self, title: str, message_title: str, message: str, channel_id: int):
		embed = discord.Embed(color=discord.Colour.blue())
		embed.set_author(name=title, icon_url=self.config.embed_icon_url)
		embed.add_field(name=message_title, value=message)
		self.add_message(embed, channel_id, MessageDataType.EMBED)

	# Icons per stat category for the dashboard title
	_STAT_ICONS = {
		'mined': '⛏️', 'used': '\U0001fa93', 'killed': '⚔️',
		'killed_by': '\U0001f480', 'crafted': '\U0001f6e0️', 'broken': '\U0001f4a5',
		'picked_up': '\U0001f4e6', 'dropped': '\U0001f5d1️', 'custom': '\U0001f4ca',
	}

	@classmethod
	def _pretty_stat_name(cls, stats_name: str, is_playtime: bool) -> str:
		if is_playtime:
			return '⏱️ Time played (hours)'
		s = str(stats_name)
		category, _, target = s.partition('.')
		icon = cls._STAT_ICONS.get(category, '\U0001f4ca')
		cat_disp = category.replace('_', ' ').capitalize()
		target_disp = target.replace('minecraft:', '').replace('_', ' ').strip()
		return '{} {} · {}'.format(icon, cat_disp, target_disp) if target_disp else '{} {}'.format(icon, cat_disp)

	def add_stats_result(self, stats_name: str, rank_lines: List[str], total: int, channel_id: int):
		# play_time (1.17+) and the legacy play_one_minute are counted in game
		# ticks (20/sec); show them as hours for !!stats timeplayed / custom play_time.
		_sn = str(stats_name)
		is_playtime = _sn.endswith('play_time') or _sn.endswith('play_one_minute')
		def fmt_value(raw):
			if is_playtime:
				try:
					return '{:.1f}h'.format(int(raw) / 72000)
				except Exception:
					return str(raw)
			return bot_util.process_number(raw)
		title = self._pretty_stat_name(stats_name, is_playtime)
		if is_playtime:
			try:
				total_str = '{:.1f}h'.format(int(total) / 72000)
			except Exception:
				total_str = str(total)
		else:
			total_str = bot_util.process_number(total)
		medals = {1: '\U0001f947', 2: '\U0001f948', 3: '\U0001f949'}
		# Build executive-style leaderboard lines: medal/rank, bold name, mono value
		entries = []
		for line in rank_lines:
			parts = line.split(' ')
			if len(parts) < 3:
				continue
			try:
				ri = int(parts[0].lstrip('#'))
			except Exception:
				ri = None
			prefix = medals.get(ri, '`#{}`'.format(parts[0].lstrip('#')))
			entry = '{} **{}**  `{}`'.format(prefix, self.format_message_text(parts[1]), fmt_value(parts[2]))
			if not is_playtime:
				# Abbreviated value (k/M): tack the exact count behind a spoiler
				try:
					iv = int(parts[2])
					if abs(iv) >= 1000:
						entry += ' ||`{:,}`||'.format(iv)
				except Exception:
					pass
			entries.append(entry)
		# Chunk into embeds. Discord accepts 4096 chars of description but the
		# client only RENDERS ~2048, so page well below that.
		chunk, length = [], 0
		for idx, ln in enumerate(entries):
			last = idx == len(entries) - 1
			if chunk and length + len(ln) + 1 > 1900:
				self._send_stats_embed(title, chunk, None, channel_id)
				chunk, length = [], 0
			chunk.append(ln)
			length += len(ln) + 1
			if last:
				self._send_stats_embed(title, chunk, total_str, channel_id)
		if not entries:
			self._send_stats_embed(title, ['*No data.*'], total_str, channel_id)

	def _send_stats_embed(self, title, lines, total_str, channel_id):
		embed = discord.Embed(color=0x3BA7FF, title=title, description='\n'.join(lines))
		embed.set_author(name='MineWave Stats', icon_url=self.config.embed_icon_url)
		if total_str is not None:
			embed.set_footer(text='Total: {}'.format(total_str))
		self.add_message(embed, channel_id, MessageDataType.EMBED)

	@staticmethod
	def format_message_text(msg):
		ret = msg
		for c in ['\\', '`', '*', '_', '<', '>', '@']:
			ret = ret.replace(c, '\\' + c)
		return ret


def create_bot() -> DiscordBot:
	config = stored.config

	intents = discord.Intents.default()
	intents.message_content = True
	intents.members = True  # privileged: needed for on_member_join auto-role (enable in Dev Portal too)
	intents.presences = True  # privileged: needed for on_presence_update streaming role (enable in Dev Portal too)
	bot = DiscordBot(config.command_prefix, intents=intents)

	# noinspection PyShadowingBuiltins
	@bot.command()
	async def help(ctx):
		if ctx.message.channel.id == bot.config.channel_for_chat:
			text = CommandHelpMessageAll
		else:
			text = CommandHelpMessage
		await ctx.send(text)

	@bot.command()
	async def ping(ctx: Context):
		await ctx.send('pong!!')

	@bot.command(name='we_publish')
	@commands.has_permissions(administrator=True)
	async def we_publish(ctx: Context):
		ch = bot.get_channel(WE_CHANNEL_ID) or ctx.channel
		embed = discord.Embed(
			title='MineWave World Eater',
			description=(
				'A modular World Eater at any size you want.\n'
				'Press the button, type the size and I generate your '
				'**private schematic** on the spot.\n\n'
				'Square or rectangular · min **55** · max **8192**'),
			color=0x3BA7FF)
		embed.set_footer(text='by TVTvirus')
		await ch.send(embed=embed, view=WeView())
		await ctx.send('Publicado en <#{}>'.format(WE_CHANNEL_ID))

	@bot.command(name='we_stats')
	@commands.check_any(commands.has_role(742172787988496504), commands.has_permissions(administrator=True))
	async def we_stats(ctx: Context):
		try:
			with open(WE_STATS, 'r', encoding='utf-8') as f:
				d = _json_we.load(f)
		except Exception:
			await ctx.send('No World Eater generations recorded yet.')
			return
		by_user = d.get('by_user', {})
		by_size = d.get('by_size', {})
		top_users = sorted(by_user.values(), key=lambda e: e.get('count', 0), reverse=True)[:5]
		top_sizes = sorted(by_size.items(), key=lambda kv: kv[1], reverse=True)[:5]
		embed = discord.Embed(title='World Eater · generation stats', color=0x3BA7FF)
		embed.add_field(name='Total generated', value=str(d.get('total', 0)), inline=True)
		embed.add_field(name='Unique people', value=str(len(by_user)), inline=True)
		if top_users:
			embed.add_field(name='Top users', inline=False,
				value='\n'.join('{} — {}'.format(e.get('name', '?'), e.get('count', 0)) for e in top_users))
		if top_sizes:
			embed.add_field(name='Top sizes', inline=False,
				value='\n'.join('{} — {}'.format(s, c) for s, c in top_sizes))
		last = d.get('last')
		if last:
			embed.set_footer(text='Last: {} ({})'.format(last.get('size'), last.get('user')))
		await ctx.send(embed=embed)

	async def send_chatbridge_command(target_client: str, command: str, ctx: Context):
		if stored.client.is_online():
			bot.logger.info('Sending command "{}" to client {}'.format(command, target_client))
			stored.client.send_command(target_client, command, params={'from_channel': ctx.message.channel.id})
		else:
			await ctx.send('ChatBridge client is offline')

	async def _build_online(include_bots: bool):
		# RCON is blocking -> run in a thread; heads are shown inline as custom
		# (application) emojis so it stays a clean embed (no image, no profile).
		loop = asyncio.get_event_loop()
		data = await loop.run_in_executor(None, online_rcon.query_all)
		await bot.ensure_head_emojis()
		total = sum(len(p) for _, p, b, up in data if up)
		desc = '**{}** player(s) online'.format(total)
		if include_bots:
			desc += '   ·   *bots shown*'
		embed = discord.Embed(title='Online · MineWave Network', description=desc, color=0x57F287)
		last = len(data) - 1
		for idx, (key, players, bots, up) in enumerate(data):
			label = key.upper()
			if not up:
				name = '\U0001F534 {}'.format(label)
				value = '*offline*'
			else:
				items = []
				for p in players:
					em = await bot.head_emoji(p)
					items.append('{} {}'.format(em, p).strip())
				if include_bots:
					for b in bots:
						items.append('`{}`'.format(b))
				dot = '\U0001F7E2' if items else '⚪'
				count = len(players) + (len(bots) if include_bots else 0)
				# header row, then players side by side, 3 per line
				rows = ['   '.join(items[i:i + 3]) for i in range(0, len(items), 3)]
				value = '\n'.join(rows) if rows else '—'
				if len(value) > 1000:
					value = value[:1000] + '\n…'
				name = '{} {} ({})'.format(dot, label, count)
			# thin gap (one blank line) before the next server, not a whole field
			if idx != last:
				value += '\n\u200b'
			embed.add_field(name=name, value=value, inline=False)
		return embed

	@bot.command()
	async def online(ctx: Context, *args):
		include_bots = len(args) > 0 and args[0].lower() in ('bots', 'bot', '-bots', 'all')
		try:
			await ctx.send(embed=await _build_online(include_bots))
		except Exception as e:
			bot.logger.exception('online command failed')
			await ctx.send('Error fetching the online list: {}'.format(e))

	@bot.tree.command(name='online', description='Show who is online across the MineWave network')
	@app_commands.describe(bots='Also show bots (default: off)')
	async def online_slash(interaction: discord.Interaction, bots: bool = False):
		await interaction.response.defer()
		try:
			await interaction.followup.send(embed=await _build_online(bots))
		except Exception as e:
			bot.logger.exception('/online failed')
			await interaction.followup.send('Error fetching the online list: {}'.format(e))

	def _build_diggy_embed(total, tools):
		def n(v):
			return '{:,}'.format(v) if isinstance(v, int) else '?'
		embed = discord.Embed(
			color=0x3BA7FF,
			title='⛏️ Diggy Diggy All',
			description='**{}** blocks mined on MineWave, all time.'.format(n(total)),
		)
		embed.set_author(name='MineWave Stats', icon_url=bot.config.embed_icon_url)
		# Per-tool breakdown (skip empty), with a share bar
		lines = []
		for key, _obj, emoji in _DG_TOOLS:
			v = tools.get(key)
			if not v:
				continue
			share = (v / total) if total else 0
			bar = '█' * max(1, int(round(share * 12)))
			lines.append('{} `{:>12}`  {} {:.0f}%'.format(emoji, n(v), bar, share * 100))
		if lines:
			embed.add_field(name='By tool', value='\n'.join(lines), inline=False)
		# Deltas from snapshots
		d = diggy_deltas(total)
		if d:
			parts = []
			for label in ('week', 'month', 'year'):
				val = d.get(label)
				parts.append('**This {}:** {}'.format(label, ('+' + n(val)) if val is not None else 'n/a yet'))
			embed.add_field(name='Progress', value='\n'.join(parts), inline=False)
			embed.set_footer(text='Tracking deltas since {}'.format(d.get('first')))
		else:
			embed.set_footer(text='Daily tracking just started; weekly/monthly deltas coming soon.')
		# Top diggers: all-time leader + top mover per period
		dg = diggy_top_diggers()
		if dg:
			parts = []
			if dg.get('alltime'):
				nm, v = dg['alltime']
				parts.append('🏆 **All-time:** {} ({})'.format(self_md(nm), dg_num(v)))
			for label, emoji in (('week', '🗓️'), ('month', '📅'), ('year', '📆')):
				e = dg.get(label)
				if e:
					parts.append('{} **{}:** {} (+{})'.format(emoji, label.capitalize(), self_md(e[0]), dg_num(e[1])))
				else:
					parts.append('{} **{}:** n/a yet'.format(emoji, label.capitalize()))
			if parts:
				embed.add_field(name='Top digger', value='\n'.join(parts), inline=False)
		return embed

	def self_md(name):
		return DiscordBot.format_message_text(str(name))

	def _rank_lines(entries, value_fmt, exact=False):
		medals = {1: '🥇', 2: '🥈', 3: '🥉'}
		out = []
		for i, (nm, v) in enumerate(entries, 1):
			line = '{} **{}**  `{}`'.format(medals.get(i, '`#{}`'.format(i)), self_md(nm), value_fmt(v))
			if exact:
				# Abbreviated value (k/M): tack the exact count behind a spoiler
				try:
					iv = int(v)
					if abs(iv) >= 1000:
						line += ' ||`{:,}`||'.format(iv)
				except Exception:
					pass
			out.append(line)
		return out

	def _paged_embeds(title, lines, footer):
		# Split a long ranking into multiple embeds. Discord accepts 4096 chars of
		# description but the client only RENDERS ~2048, so page well below that.
		pages, chunk, length = [], [], 0
		for ln in lines:
			if chunk and length + len(ln) + 1 > 1900:
				pages.append(list(chunk)); chunk, length = [], 0
			chunk.append(ln); length += len(ln) + 1
		if chunk:
			pages.append(chunk)
		if not pages:
			pages = [['*No data.*']]
		embeds = []
		for idx, page in enumerate(pages):
			t = title if idx == 0 else '{} (cont. {}/{})'.format(title, idx + 1, len(pages))
			e = discord.Embed(color=0x3BA7FF, title=t, description='\n'.join(page))
			e.set_author(name='MineWave Stats', icon_url=bot.config.embed_icon_url)
			if footer:
				e.set_footer(text=footer)
			embeds.append(e)
		return embeds

	async def _send_pages(interaction, embeds):
		for i, e in enumerate(embeds[:16]):  # cap to keep it sane
			if i == 0:
				await interaction.followup.send(embed=e)
			else:
				await interaction.followup.send(embed=e)

	@bot.tree.command(name='total', description='MineWave network totals')
	@app_commands.describe(metric='What to total up', server='Server (for Time played)', full='Show everyone, not just the top')
	@app_commands.choices(
		metric=[
			app_commands.Choice(name='Diggy (blocks mined)', value='diggy'),
			app_commands.Choice(name='Time played', value='time'),
		],
		server=[
			app_commands.Choice(name='SMP', value='smp'),
			app_commands.Choice(name='CMP', value='cmp'),
			app_commands.Choice(name='CMP2', value='cmp2'),
			app_commands.Choice(name='Combined (smp+cmp+cmp2)', value='combined'),
		],
	)
	async def total_slash(interaction: discord.Interaction, metric: app_commands.Choice[str],
			server: app_commands.Choice[str] = None, full: bool = False):
		await interaction.response.defer()
		if metric.value == 'diggy':
			if full:
				diggers = diggy_all_diggers()
				if not diggers:
					await interaction.followup.send('No digger data yet.')
					return
				lines = _rank_lines(diggers, dg_num, exact=True)
				await _send_pages(interaction, _paged_embeds('⛏️ All diggers ({})'.format(len(diggers)), lines, None))
				return
			try:
				loop = asyncio.get_event_loop()
				total, tools = await loop.run_in_executor(None, diggy_totals)
			except Exception as e:
				bot.logger.exception('/total diggy failed')
				await interaction.followup.send('Could not reach the server to read Diggy totals: {}'.format(e))
				return
			await interaction.followup.send(embed=_build_diggy_embed(total, tools))
		elif metric.value == 'time':
			data = playtime_board_data()
			boards = (data or {}).get('boards') or {}
			sv = server.value if server else 'smp'
			board = boards.get(sv)
			if not board:
				await interaction.followup.send('Time leaderboard for `{}` is not ready yet (snapshot pending).'.format(sv))
				return
			label = {'smp': 'SMP', 'cmp': 'CMP', 'cmp2': 'CMP2', 'combined': 'all servers'}.get(sv, sv)
			entries = [(b[0], b[1]) for b in board]
			lines = _rank_lines(entries if full else entries[:15], lambda t: '{:.0f}h'.format(t / 72000.0))
			title = '⏱️ Time played · {}{}'.format(label, ' (everyone)' if full else '')
			footer = 'Updated {} · {} players'.format((data or {}).get('updated', '?'), len(board))
			await _send_pages(interaction, _paged_embeds(title, lines, footer))

	@bot.command()
	async def stats(ctx: Context, *args):
		args = list(args)
		# !!stats help -> our own usage guide
		if len(args) == 1 and args[0].lower() == 'help':
			await ctx.send(WAVE_STATS_HELP)
			return
		# !!stats timeplayed -> custom play_one_minute, rendered in hours (our command)
		if len(args) >= 1 and args[0].lower() in ('timeplayed', 'playtime'):
			# play_time is the 1.17+ name for the old play_one_minute (Time Played)
			rest = [a for a in args[1:]]
			command = '!!stats rank custom play_time' + ((' ' + ' '.join(rest)) if rest else '')
			await send_chatbridge_command(bot.config.client_to_query_stats, command, ctx)
			return
		if len(args) >= 1 and args[0] == 'rank':
			args.pop(0)
		command = '!!stats rank ' + ' '.join(args)
		if len(args) == 0 or len(args) - int(command.find('-bot') != -1) - int(command.find('-all') != -1) != 2:
			await ctx.send(WAVE_STATS_HELP)
		else:
			await send_chatbridge_command(bot.config.client_to_query_stats, command, ctx)

	# /stats: same as !!stats but as a slash command. The result embed is posted
	# to the channel by the existing add_stats_result flow (from_channel), so we
	# just fire the query and ack the interaction ephemerally.
	@bot.tree.command(name='stats', description='MineWave stats from the SMP')
	@app_commands.describe(category='Stat category', thing='e.g. dirt, diamond_pickaxe (not needed for Time played)')
	@app_commands.choices(category=[
		app_commands.Choice(name='Time played (hours)', value='timeplayed'),
		app_commands.Choice(name='Mined (blocks)', value='mined'),
		app_commands.Choice(name='Used (items)', value='used'),
		app_commands.Choice(name='Killed (mobs)', value='killed'),
		app_commands.Choice(name='Killed by', value='killed_by'),
		app_commands.Choice(name='Crafted', value='crafted'),
		app_commands.Choice(name='Picked up', value='picked_up'),
		app_commands.Choice(name='Dropped', value='dropped'),
		app_commands.Choice(name='Broken (tools)', value='broken'),
		app_commands.Choice(name='Custom', value='custom'),
	])
	async def stats_slash(interaction: discord.Interaction, category: app_commands.Choice[str], thing: str = ''):
		cat = category.value
		if cat == 'timeplayed':
			command = '!!stats rank custom play_time'
		else:
			thing = (thing or '').strip().lower().replace(' ', '_')
			if not thing:
				await interaction.response.send_message('Tell me what to count, e.g. `dirt` or `diamond_pickaxe`.', ephemeral=True)
				return
			command = '!!stats rank {} {}'.format(cat, thing)
		if not stored.client.is_online():
			await interaction.response.send_message('Stats backend is offline right now, try again in a bit.', ephemeral=True)
			return
		stored.client.send_command(bot.config.client_to_query_stats, command, params={'from_channel': interaction.channel_id})
		await interaction.response.send_message('📊 Pulling `{}`, it will show up here in a moment.'.format(command.replace('!!stats rank ', '')), ephemeral=True)

	# /faq: single command. You type "/faq", tap the question field and the
	# autocomplete shows the list of questions; pick one and it replies in plain
	# text. Re-reads faq.json each call, so admins edit the file and it's live.
	async def _faq_autocomplete(interaction: discord.Interaction, current: str):
		cur = (current or '').lower()
		out = []
		for slug, ent in _faq_load().items():
			q = ent.get('q', slug)
			if cur in q.lower() or cur in slug.lower():
				out.append(app_commands.Choice(name=q[:100], value=slug))
			if len(out) >= 25:
				break
		return out

	@bot.tree.command(name='faq', description='MineWave frequently asked questions')
	@app_commands.describe(question='Pick a question')
	@app_commands.autocomplete(question=_faq_autocomplete)
	async def faq_slash(interaction: discord.Interaction, question: str):
		data = _faq_load()
		ent = data.get(question)
		if ent is None:
			ql = (question or '').lower().strip()
			for slug, e in data.items():
				if ql == slug or ql == e.get('q', '').lower() or (ql and ql in e.get('q', '').lower()):
					ent = e
					break
		if ent is None:
			await interaction.response.send_message('Pick a question from the list.', ephemeral=True)
			return
		await interaction.response.send_message(ent.get('a', '') or '(empty)')

	# ===== Manke stats slash commands (dashboard) =====
	_MK_COLOR = 0x3BA7FF
	_MK_LOGO = 'https://avatars.githubusercontent.com/u/97759130?v=4'
	_MK_MEDALS = {1: '\U0001f947', 2: '\U0001f948', 3: '\U0001f949'}
	_MK_PERIOD_DAYS = {'week': 7, 'month': 30, 'year': 365, 'all': 0}
	_MK_PERIOD_CHOICES = [
		app_commands.Choice(name='This week', value='week'),
		app_commands.Choice(name='This month', value='month'),
		app_commands.Choice(name='This year', value='year'),
		app_commands.Choice(name='All time', value='all'),
	]

	def _mk_cutoff(period_value):
		days = _MK_PERIOD_DAYS.get(period_value, 30)
		return 0 if days == 0 else int(_mk_time.time()) - days * 86400

	def _mk_period_label(period_value):
		return {'week': 'this week', 'month': 'this month', 'year': 'this year',
			'all': 'all time'}.get(period_value, 'this month')

	def _mk_embed(title):
		e = discord.Embed(color=_MK_COLOR)
		e.set_author(name=title, icon_url=_MK_LOGO)
		return e

	def _mk_name(guild, uid):
		m = guild.get_member(uid) if guild is not None else None
		if m is not None:
			return m.display_name
		u = bot.get_user(uid)
		return u.name if u is not None else 'user {}'.format(uid)

	def _mk_dur(secs):
		secs = int(secs or 0)
		h, rem = divmod(secs, 3600)
		m = rem // 60
		if h:
			return '{}h {}m'.format(h, m)
		if m:
			return '{}m'.format(m)
		return '{}s'.format(secs)

	def _mk_emoji_disp(e):
		if e and e.startswith(':') and e.endswith(':'):
			return _emote_by_name.get(e.strip(':').lower(), e)
		return e

	def _mk_rank_embed(title, rows, value_fmt, guild):
		e = _mk_embed(title)
		if not rows:
			e.description = '*No data yet.*'
			return e
		lines = []
		for i, (uid, val) in enumerate(rows, 1):
			prefix = _MK_MEDALS.get(i, '`#{}`'.format(i))
			lines.append('{} **{}**  `{}`'.format(prefix, _mk_name(guild, uid), value_fmt(val)))
		e.description = '\n'.join(lines)
		return e

	@bot.tree.command(name='topchat', description='Who talks the most on Discord')
	@app_commands.describe(period='Time range (default: this month)')
	@app_commands.choices(period=_MK_PERIOD_CHOICES)
	async def topchat_slash(interaction: discord.Interaction, period: app_commands.Choice[str] = None):
		await interaction.response.defer()
		pv = period.value if period else 'month'
		rows = _manke_db().execute(
			'SELECT user_id, count(*) c FROM messages WHERE ts>=? GROUP BY user_id ORDER BY c DESC LIMIT 15',
			(_mk_cutoff(pv),)).fetchall()
		e = _mk_rank_embed('\U0001f4ac Top chatters · {}'.format(_mk_period_label(pv)), rows,
			lambda v: '{:,} msgs'.format(v), interaction.guild)
		await interaction.followup.send(embed=e)

	@bot.tree.command(name='topvoice', description='Who spends the most time in voice')
	@app_commands.describe(period='Time range (default: this month)')
	@app_commands.choices(period=_MK_PERIOD_CHOICES)
	async def topvoice_slash(interaction: discord.Interaction, period: app_commands.Choice[str] = None):
		await interaction.response.defer()
		pv = period.value if period else 'month'
		now = int(_mk_time.time())
		rows = _manke_db().execute(
			'SELECT user_id, sum(coalesce(leave_ts,?)-join_ts) s FROM voice_sessions '
			'WHERE join_ts>=? GROUP BY user_id ORDER BY s DESC LIMIT 15',
			(now, _mk_cutoff(pv))).fetchall()
		e = _mk_rank_embed('\U0001f50a Top voice · {}'.format(_mk_period_label(pv)), rows,
			_mk_dur, interaction.guild)
		await interaction.followup.send(embed=e)

	@bot.tree.command(name='emojis', description='Full server emoji usage ranking (spot the ones to clean up)')
	@app_commands.describe(order='Least used first (cleanup) or most used first', period='Time range (default: all time)')
	@app_commands.choices(
		order=[app_commands.Choice(name='Least used (cleanup)', value='least'),
			app_commands.Choice(name='Most used', value='most')],
		period=_MK_PERIOD_CHOICES)
	async def emojis_slash(interaction: discord.Interaction,
			order: app_commands.Choice[str] = None, period: app_commands.Choice[str] = None):
		await interaction.response.defer()
		ov = order.value if order else 'least'
		pv = period.value if period else 'all'
		guild = interaction.guild
		counts = dict(_manke_db().execute(
			'SELECT emoji, count(*) FROM emoji_uses WHERE ts>=? GROUP BY emoji', (_mk_cutoff(pv),)).fetchall())
		items = [(em, counts.get(':{}:'.format(em.name), 0)) for em in guild.emojis]
		if not items:
			await interaction.followup.send('This server has no custom emojis.')
			return
		items.sort(key=lambda t: (t[1], t[0].name.lower()), reverse=(ov == 'most'))
		unused = sum(1 for _, c in items if c == 0)
		lines = []
		for i, (em, c) in enumerate(items, 1):
			tag = '  ⚠️ never used' if c == 0 else ''
			lines.append('`{:>2}` {} `×{}`  `:{}:`{}'.format(i, str(em), c, em.name, tag))
		title = ('\U0001f9f9 Emoji cleanup' if ov == 'least' else '\U0001f600 Emoji usage') + ' · {}'.format(_mk_period_label(pv))
		limit = getattr(guild, 'emoji_limit', 50)
		# paginate (Discord embed description cap + readability)
		chunks, cur, ln = [], [], 0
		for l in lines:
			if ln + len(l) + 1 > 3600 or len(cur) >= 25:
				chunks.append(cur); cur, ln = [], 0
			cur.append(l); ln += len(l) + 1
		if cur:
			chunks.append(cur)
		for idx, ch in enumerate(chunks):
			e = _mk_embed(title + ('' if idx == 0 else ' (cont.)'))
			e.description = '\n'.join(ch)
			if idx == 0:
				e.set_footer(text='{} custom emojis · {} never used · {}/{} slots used'.format(
					len(items), unused, len(items), limit))
			await interaction.followup.send(embed=e)

	@bot.tree.command(name='me', description='Your Discord activity stats (or another member)')
	@app_commands.describe(member='Whose stats to show (default: you)')
	async def me_slash(interaction: discord.Interaction, member: discord.Member = None):
		await interaction.response.defer()
		target = member or interaction.user
		uid = target.id
		conn = _manke_db()
		now = int(_mk_time.time())
		d1, d7, d30 = now - 86400, now - 7 * 86400, now - 30 * 86400
		def _mc(cut):
			return conn.execute('SELECT count(*) FROM messages WHERE user_id=? AND ts>=?', (uid, cut)).fetchone()[0]
		m1, m7, m30 = _mc(d1), _mc(d7), _mc(d30)
		def _vs(cut):
			return conn.execute('SELECT sum(coalesce(leave_ts,?)-join_ts) FROM voice_sessions '
				'WHERE user_id=? AND join_ts>=?', (now, uid, cut)).fetchone()[0] or 0
		v1, v7, v30 = _vs(d1), _vs(d7), _vs(d30)
		# ranks over the 30-day lookback
		mr = conn.execute('SELECT user_id FROM messages WHERE ts>=? GROUP BY user_id ORDER BY count(*) DESC', (d30,)).fetchall()
		vr = conn.execute('SELECT user_id FROM voice_sessions WHERE join_ts>=? GROUP BY user_id '
			'ORDER BY sum(coalesce(leave_ts,?)-join_ts) DESC', (d30, now)).fetchall()
		r_msg = next((i for i, (u,) in enumerate(mr, 1) if u == uid), None)
		r_voice = next((i for i, (u,) in enumerate(vr, 1) if u == uid), None)
		# top text channels + voice channel (30d)
		tch = conn.execute('SELECT channel_id, count(*) c FROM messages WHERE user_id=? AND ts>=? '
			'GROUP BY channel_id ORDER BY c DESC LIMIT 2', (uid, d30)).fetchall()
		tvc = conn.execute('SELECT channel_id, sum(coalesce(leave_ts,?)-join_ts) s FROM voice_sessions '
			'WHERE user_id=? AND join_ts>=? GROUP BY channel_id ORDER BY s DESC LIMIT 1', (now, uid, d30)).fetchone()
		# per-day series for the charts (bucket 0 = today ... 29 = 30d ago)
		def _daily(sql, args):
			got = dict(conn.execute(sql, args).fetchall())
			return [got.get(i, 0) for i in range(30)][::-1]
		msg_days = _daily('SELECT CAST((?-ts)/86400 AS INTEGER) dd, count(*) FROM messages '
			'WHERE user_id=? AND ts>=? GROUP BY dd', (now, uid, d30))
		voi_days = _daily('SELECT CAST((?-join_ts)/86400 AS INTEGER) dd, sum(coalesce(leave_ts,?)-join_ts) FROM voice_sessions '
			'WHERE user_id=? AND join_ts>=? GROUP BY dd', (now, now, uid, d30))
		def _norm(a):
			mx = max(a) if a else 0
			return [(x / mx if mx else 0.0) for x in a]
		def _kfmt(n):
			n = int(n)
			return ('{:.2f}'.format(n / 1000).rstrip('0').rstrip('.') + 'k') if n >= 1000 else str(n)
		def _hfmt(s):
			h = s / 3600.0
			return '0' if h < 0.01 else '{:.2f}'.format(h).rstrip('0').rstrip('.')
		def _chname(cid):
			ch = bot.get_channel(cid)
			return ch.name if ch is not None else str(cid)
		rows = [{'icon': 'hash', 'name': _chname(cid), 'val': '{} messages'.format(_kfmt(c)), 'accent': True}
			for cid, c in tch]
		if tvc is not None and tvc[1]:
			rows.append({'icon': 'speaker', 'name': _chname(tvc[0]), 'val': '{} hours'.format(_hfmt(tvc[1]))})
		rows.append({'icon': 'gamepad', 'name': None, 'val': None})
		rows = rows[:3]
		try:
			avatar = await target.display_avatar.replace(size=128).read()
		except Exception:
			avatar = None
		def _dfmt(dt):
			try:
				return dt.strftime('%d %b %Y')
			except Exception:
				return '—'
		data = {
			'name': target.display_name, 'username': str(target.name), 'sub': 'MineWave',
			'avatar': avatar, 'initial': (target.display_name[:1] or '?').upper(),
			'created': _dfmt(target.created_at), 'joined': _dfmt(getattr(target, 'joined_at', None)),
			'ranks': [('Message', '#{}'.format(r_msg) if r_msg else '—'),
				('Voice', '#{}'.format(r_voice) if r_voice else '—')],
			'messages': [('1d', _kfmt(m1), 'messages'), ('7d', _kfmt(m7), 'messages'), ('1mo', _kfmt(m30), 'messages')],
			'voice': [('1d', _hfmt(v1), 'hours'), ('7d', _hfmt(v7), 'hours'), ('1mo', _hfmt(v30), 'hours')],
			'rows': rows, 'chart_msg': _norm(msg_days), 'chart_voice': _norm(voi_days),
			'lookback': 'Last 30 days',
		}
		try:
			png = await asyncio.get_event_loop().run_in_executor(None, _manke_render_me_card, data)
			await interaction.followup.send(file=discord.File(io.BytesIO(png), filename='me.png'))
		except Exception as ex:
			bot.logger.exception('/me card render failed')
			await interaction.followup.send('Could not render the card: {}'.format(ex))

	@bot.tree.command(name='serverstats', description='MineWave Discord activity dashboard')
	async def serverstats_slash(interaction: discord.Interaction):
		await interaction.response.defer()
		conn = _manke_db()
		guild = interaction.guild
		now = int(_mk_time.time())
		d1, d7, d30 = now - 86400, now - 7 * 86400, now - 30 * 86400
		def _mc(cut):
			return conn.execute('SELECT count(*) FROM messages WHERE ts>=?', (cut,)).fetchone()[0]
		m1, m7, m30 = _mc(d1), _mc(d7), _mc(d30)
		def _vs(cut):
			return conn.execute('SELECT sum(coalesce(leave_ts,?)-join_ts) FROM voice_sessions WHERE join_ts>=?',
				(now, cut)).fetchone()[0] or 0
		v1, v7, v30 = _vs(d1), _vs(d7), _vs(d30)
		top_user = conn.execute('SELECT user_id FROM messages WHERE ts>=? GROUP BY user_id ORDER BY count(*) DESC LIMIT 1', (d30,)).fetchone()
		top_vuser = conn.execute('SELECT user_id FROM voice_sessions WHERE join_ts>=? GROUP BY user_id ORDER BY sum(coalesce(leave_ts,?)-join_ts) DESC LIMIT 1', (d30, now)).fetchone()
		top_chan = conn.execute('SELECT channel_id, count(*) c FROM messages WHERE ts>=? GROUP BY channel_id ORDER BY c DESC LIMIT 1', (d30,)).fetchone()
		top_vchan = conn.execute('SELECT channel_id, sum(coalesce(leave_ts,?)-join_ts) s FROM voice_sessions WHERE join_ts>=? GROUP BY channel_id ORDER BY s DESC LIMIT 1', (now, d30)).fetchone()
		def _daily(sql):
			got = dict(conn.execute(sql, (now, d30) if 'join_ts' not in sql else (now, now, d30)).fetchall())
			return [got.get(i, 0) for i in range(30)][::-1]
		msg_days = _daily('SELECT CAST((?-ts)/86400 AS INTEGER) dd, count(*) FROM messages WHERE ts>=? GROUP BY dd')
		voi_days = _daily('SELECT CAST((?-join_ts)/86400 AS INTEGER) dd, sum(coalesce(leave_ts,?)-join_ts) FROM voice_sessions WHERE join_ts>=? GROUP BY dd')
		def _chname(cid):
			ch = bot.get_channel(cid)
			return ch.name if ch is not None else str(cid)
		rows = []
		if top_chan is not None:
			rows.append({'icon': 'hash', 'name': _chname(top_chan[0]), 'val': '{} messages'.format(_mk_kfmt(top_chan[1])), 'accent': True})
		if top_vchan is not None and top_vchan[1]:
			rows.append({'icon': 'speaker', 'name': _chname(top_vchan[0]), 'val': '{} hours'.format(_mk_hfmt(top_vchan[1]))})
		rows.append({'icon': 'gamepad', 'name': None, 'val': None})
		rows = rows[:3]
		icon = None
		try:
			if guild.icon is not None:
				icon = await guild.icon.replace(size=128).read()
		except Exception:
			icon = None
		def _dfmt(dt):
			try:
				return dt.strftime('%d %b %Y')
			except Exception:
				return '—'
		def _nm(row):
			return _mk_name(guild, row[0]) if row is not None else '—'
		data = {
			'name': guild.name, 'username': '{:,} members'.format(guild.member_count or 0), 'sub': '',
			'avatar': icon, 'initial': (guild.name[:1] or 'M').upper(),
			'pills': [('Created On', _dfmt(guild.created_at)), ('Members', '{:,}'.format(guild.member_count or 0))],
			'panel1': {'title': 'Top Members', 'icon': 'trophy', 'smallval': True,
				'rows': [('Chat', _nm(top_user)), ('Voice', _nm(top_vuser))]},
			'messages': [('1d', _mk_kfmt(m1), 'messages'), ('7d', _mk_kfmt(m7), 'messages'), ('1mo', _mk_kfmt(m30), 'messages')],
			'voice': [('1d', _mk_hfmt(v1), 'hours'), ('7d', _mk_hfmt(v7), 'hours'), ('1mo', _mk_hfmt(v30), 'hours')],
			'rows': rows, 'chart_msg': _mk_norm(msg_days), 'chart_voice': _mk_norm(voi_days),
			'lookback': 'Last 30 days',
		}
		try:
			png = await asyncio.get_event_loop().run_in_executor(None, _manke_render_me_card, data)
			await interaction.followup.send(file=discord.File(io.BytesIO(png), filename='serverstats.png'))
		except Exception as ex:
			bot.logger.exception('/serverstats card render failed')
			await interaction.followup.send('Could not render the card: {}'.format(ex))

	@bot.tree.command(name='statsbackfill', description='(admin) Backfill message history into Manke stats')
	@app_commands.describe(limit='Max messages per channel (0 = all history)')
	async def statsbackfill_slash(interaction: discord.Interaction, limit: int = 0):
		perms = getattr(interaction.user, 'guild_permissions', None)
		if perms is None or not perms.administrator:
			await interaction.response.send_message('Admins only.', ephemeral=True)
			return
		await interaction.response.send_message(
			'⏳ Backfill started, I will post a summary here when done.', ephemeral=True)
		channel = interaction.channel
		guild = interaction.guild
		cap = None if not limit or limit <= 0 else limit
		async def _run():
			added = scanned = 0
			for ch in guild.text_channels:
				try:
					async for m in ch.history(limit=cap, oldest_first=True):
						scanned += 1
						if m.author.bot or m.guild is None:
							continue
						if _manke_count_message(m.id, m.author.id, m.channel.id,
								int(m.created_at.timestamp()), m.content):
							added += 1
				except discord.Forbidden:
					continue
				except Exception as ex:
					bot.logger.error('backfill {}: {}'.format(getattr(ch, 'name', '?'), ex))
			try:
				await channel.send(
					'✅ Manke backfill done: {:,} new messages indexed ({:,} scanned).'.format(added, scanned))
			except Exception:
				pass
		asyncio.create_task(_run())
	# ===== end Manke stats slash commands =====

	return bot
