#!/usr/bin/env python3
"""
MilMo server.

Speaks MilMo's custom TCP protocol (Unity 2021.2.7f1, Steam build, app 896590).
Gets the client from the login screen into the tutorial level with a dressed character.

Wire format. Every frame is [opcode:int16][length][payload], all integers big-endian.
The length field width is per message type:
    0 -> no length field, payload is a fixed size known by the client
    2 -> int16 length
    4 -> int32 length
Strings are [int16 byte-count][utf-8]. The auth handshake rides on opcode 0 with an
int16 sub-opcode (0 challenge, 1 token response, 2 login ok, 6 steam ticket/token).
"""
import json
import os
import socket
import socketserver
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# Bind address for the listeners, and the address the client should connect back to.
# For a single machine the defaults are fine. To host for others, set MILMO_HOST to the
# server's public IP/domain and have players point gameserver.milmogame.com at it (see README).
BIND = os.environ.get("MILMO_BIND", "0.0.0.0")
HOST = os.environ.get("MILMO_HOST", "127.0.0.1")
GAME_PORT = 1139
WEB_PORT = 8086

# host#world#level#token. The client connects to the host and authenticates with the token.
TOKEN_STRING = f"{HOST}:{GAME_PORT}#Tutorial#Start#DEVTOKEN"

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "c2s_opcodes.json"), encoding="utf-8") as f:
    C2S = {int(k): v for k, v in json.load(f).items()}
C2S.setdefault(0, {"name": "Authentication", "lengthSize": 2, "fixedLen": 0})

SUB_CHALLENGE, SUB_RESPONSE, SUB_LOGIN_OK = 0, 1, 2
SUB_STEAM = 6

# Starting level. World/level are logical names; the client maps them to content folders by the
# last two characters (World00 -> W00, Level07 -> L07). World00:Level07 is the tutorial start.
START_WORLD, START_LEVEL, START_LANG, START_INSTANCE = "World00", "Level07", "en", "1"
# Spawn at the level's welcome area (from the L07 bundle). (0,0,0) is below the terrain.
SPAWN = (-63.21, 19.5, -34.88)


class W:
    def __init__(self): self.b = bytearray()
    def i8(self, v):  self.b += struct.pack(">b", v); return self
    def i16(self, v): self.b += struct.pack(">h", v); return self
    def i32(self, v): self.b += struct.pack(">i", v); return self
    def i64(self, v): self.b += struct.pack(">q", v); return self
    def f32(self, v): self.b += struct.pack(">f", v); return self
    def s(self, v):
        e = v.encode("utf-8"); self.b += struct.pack(">h", len(e)) + e; return self
    def raw(self, v):
        self.b += struct.pack(">h", len(v)) + v; return self
    def out(self): return bytes(self.b)


class R:
    def __init__(self, b): self.b = b; self.p = 0
    def take(self, n):
        v = self.b[self.p:self.p + n]; self.p += n; return v
    def i8(self):  return struct.unpack(">b", self.take(1))[0]
    def i16(self): return struct.unpack(">h", self.take(2))[0]
    def i32(self): return struct.unpack(">i", self.take(4))[0]
    def f32(self): return struct.unpack(">f", self.take(4))[0]
    def s(self):
        n = self.i16(); return self.take(n).decode("utf-8", "replace")


def frame(opcode, payload, length_size=2):
    h = struct.pack(">h", opcode)
    if length_size == 2:
        h += struct.pack(">h", len(payload))
    elif length_size == 4:
        h += struct.pack(">i", len(payload))
    return h + payload


# Character state, persisted so it survives restarts.
PLAYER_FILE = os.path.join(HERE, "player.json")
PLAYER = {"avatar": None}
if os.path.exists(PLAYER_FILE):
    try:
        with open(PLAYER_FILE, encoding="utf-8") as _pf:
            PLAYER["avatar"] = json.load(_pf)
    except Exception:
        pass


def save_player():
    try:
        with open(PLAYER_FILE, "w", encoding="utf-8") as f:
            json.dump(PLAYER["avatar"], f)
    except Exception as e:
        print(f"  could not save player: {e}")


def parse_avatar(payload):
    """Read the avatar the client sends when creating a character, keeping the raw equipped-item
    block so it can be echoed back unchanged (the item serialization is the same in both directions)."""
    r = R(payload)
    av = {
        "name": r.s(), "gender": r.i8(), "skinColor": r.s(), "hairColor": r.i32(),
        "eyeColor": r.s(), "mouth": r.s(), "eyes": r.s(), "eyeBrows": r.s(), "hair": r.s(),
        "height": r.f32(), "health": r.f32(), "maxHealth": r.f32(),
        "mood": r.s(), "title": r.s(),
    }
    r.i32(); r.i32(); r.i32()        # avatarLevel, gems, teleportStones
    items_start = r.p
    for _ in range(r.i16()):         # equipped items: typecode + template ref + modifiers
        r.i16()
        r.s(); r.s()
        for _ in range(r.i16()):
            r.s()
    av["equipped_raw"] = payload[items_start:r.p].hex()
    return av


def write_full_avatar(w, av):
    # health/maxHealth must be > 0; the client sends 0 at creation and expects the server to set them.
    (w.s(av["name"]).i8(av["gender"]).s(av["skinColor"]).i32(av["hairColor"])
      .s(av["eyeColor"]).s(av["mouth"]).s(av["eyes"]).s(av["eyeBrows"]).s(av["hair"])
      .f32(av.get("height", 0.5)).f32(100.0).f32(100.0)
      .s(av.get("mood", "")).s(av.get("title", ""))
      .i32(0)    # gems
      .i32(0)    # teleportStones
      .i32(0)    # exp
      .i32(1)    # avatarLevel
      .i8(0)     # available class levels
      .i32(0)    # level exp requirement
      .i32(100)) # next level exp requirement
    # 17 list fields. Only equipped items (#2) is populated; the rest are empty.
    w.i16(0)                          # inventory
    eq = av.get("equipped_raw")
    if eq:
        w.b += bytes.fromhex(eq)      # equipped items (clothes + hair)
    else:
        w.i16(0)
    for _ in range(15):
        w.i16(0)
    w.i64(0)                          # ms to next home delivery
    w.i8(0)                           # no home delivery box
    w.i16(0).i16(0).i16(0)           # selected classes, skills, home ban list


def msg_challenge():
    return frame(0, W().i16(SUB_CHALLENGE).out())

def msg_steam_token(text):
    return frame(0, W().i16(SUB_STEAM).raw(text.encode("utf-8")).out())

def msg_login_ok():
    return frame(0, W().i16(SUB_LOGIN_OK).out())

def msg_initial_settings(events=()):                        # ServerInitialSettings (420)
    p = W().i16(len(events))
    for e in events:
        p.s(e)
    return frame(420, p.out(), length_size=2)

def msg_local_player_info(avatar=None):                     # ServerLocalPlayerInfo (24)
    p = (W().s("1").i32(0).i8(0).i32(0).i8(0).i32(0)
         .s("").i8(0).s("").s(""))
    if avatar is None:
        p.i8(0)                       # no character -> client opens the editor
    else:
        p.i8(1)                       # character present -> client enters the world
        write_full_avatar(p, avatar)
    (p.i16(0).i16(0).i8(0).i32(0).i64(0).i64(0).i16(0).i16(0).i16(0).i8(0))
    return frame(24, p.out(), length_size=4)

def msg_avatar_created(token="DEVTOKEN"):                   # ServerAvatarCreated (26)
    return frame(26, W().s(token).out(), length_size=2)

def msg_check_avatar_name_response(name, response=1):       # ServerCheckAvatarNameResponse (179)
    return frame(179, W().s(name).i8(response).out(), length_size=2)   # 1=ok 2=invalid 3=taken

def msg_currency_info(cid, rate=1.0):                       # ServerCurrencyInfo (235)
    return frame(235, W().s(cid).f32(rate).out(), length_size=2)


# Clothing and hair derive their bodypack from the request, matching how the client names them.
def derive_bodypack(category, path):
    if "Hair" in category:
        return "Batch01.Generic.Scripts.HairStyles." + path
    gender = "Girl" if category.startswith("Girl") else "Boy"
    for shape in ("Shirts", "Pants", "Shoes"):
        if shape in category:
            return f"Batch01.{gender}.Scripts.{shape}.{path}"
    return None

def msg_wearable_template(category, path):                  # ServerTemplate (29) -> WearableTemplate
    bodypack = derive_bodypack(category, path)
    if bodypack is None:
        return None
    p = W().i16(26).s("Wearable").s(category).s(path)
    p.s("").f32(0.0).i8(0).i8(0).i8(0)
    p.s("").s("").s("").i16(0)
    p.s("").s("").s(path).s("").i8(0)
    p.s("").s("").s("").s("")
    p.s(bodypack)
    return frame(29, p.out(), length_size=2)

def msg_level_instance_info():                              # ServerLevelInstanceInfo (274)
    p = (W().s(START_WORLD).s(START_LEVEL).s(START_LANG).s(START_INSTANCE)
          .f32(SPAWN[0]).f32(SPAWN[1]).f32(SPAWN[2]))
    return frame(274, p.out(), length_size=2)

def msg_join_level(rotation=0.0, room=""):                  # ServerLocalPlayerJoinLevel (44)
    p = (W().f32(SPAWN[0]).f32(SPAWN[1]).f32(SPAWN[2]).f32(rotation).s(room).i32(0).i32(0))
    return frame(44, p.out(), length_size=2)


def recv_frames(conn, on_frame):
    buf = bytearray()
    while True:
        data = conn.recv(65536)
        if not data:
            return
        buf += data
        while len(buf) >= 2:
            opcode = struct.unpack(">h", bytes(buf[0:2]))[0]
            spec = C2S.get(opcode)
            if spec is None:
                print(f"  unknown opcode {opcode}, dropping {len(buf)} buffered bytes")
                buf.clear()
                break
            ls = spec["lengthSize"]
            if ls == 0:
                length = spec["fixedLen"]; hdr = 2
            elif ls == 2:
                if len(buf) < 4: break
                length = struct.unpack(">h", bytes(buf[2:4]))[0]; hdr = 4
            else:
                if len(buf) < 6: break
                length = struct.unpack(">i", bytes(buf[2:6]))[0]; hdr = 6
            if len(buf) < hdr + length:
                break
            payload = bytes(buf[hdr:hdr + length])
            del buf[:hdr + length]
            on_frame(opcode, spec["name"], payload)


class GameHandler(socketserver.BaseRequestHandler):
    def handle(self):
        peer = f"{self.client_address[0]}:{self.client_address[1]}"
        print(f"[tcp] connect {peer}")
        conn = self.request
        conn.sendall(msg_challenge())

        def on_frame(opcode, name, payload):
            if opcode == 0:
                sub = struct.unpack(">h", payload[0:2])[0] if len(payload) >= 2 else -1
                if sub == SUB_STEAM:
                    conn.sendall(msg_steam_token(TOKEN_STRING))
                elif sub == SUB_RESPONSE:
                    conn.sendall(msg_login_ok())
                    print("  login ok")
            elif opcode == 434:                              # ClientRequestInitialSettings
                conn.sendall(msg_initial_settings([]))
            elif opcode == 23:                               # ClientRequestLocalPlayerInfo
                av = PLAYER["avatar"]
                conn.sendall(msg_local_player_info(av))
                if av:
                    conn.sendall(msg_level_instance_info())
                    print(f"  entering {START_WORLD}:{START_LEVEL}")
            elif opcode == 178:                              # ClientCheckAvatarName
                conn.sendall(msg_check_avatar_name_response(R(payload).s(), 1))
            elif opcode == 245:                              # ClientRequestJoinInstance
                conn.sendall(msg_join_level())
                print("  joined level")
            elif opcode == 234:                              # ClientRequestCurrencyInfo
                conn.sendall(msg_currency_info(R(payload).s(), 1.0))
            elif opcode == 28:                               # ClientRequestTemplate
                rr = R(payload); cat = rr.s(); pth = rr.s()
                tmsg = msg_wearable_template(cat, pth)
                if tmsg:
                    conn.sendall(tmsg)
            elif opcode == 25:                               # ClientRequestCreateAvatar
                try:
                    av = parse_avatar(payload)
                    PLAYER["avatar"] = av
                    save_player()
                    print(f"  created character {av['name']!r}")
                    conn.sendall(msg_avatar_created())
                except Exception as e:
                    print(f"  failed to read avatar: {e}")
            elif opcode == 231:                              # ClientAlive
                pass

        try:
            recv_frames(conn, on_frame)
        except (ConnectionResetError, OSError):
            pass
        print(f"[tcp] disconnect {peer}")


class ThreadedTCP(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class WebLogin(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        resp = TOKEN_STRING.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)
    def do_GET(self):
        self.send_response(200); self.end_headers()


def main():
    tcp = ThreadedTCP((BIND, GAME_PORT), GameHandler)
    web = HTTPServer((BIND, WEB_PORT), WebLogin)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    print(f"MilMo server on {BIND}  game:{GAME_PORT}  web:{WEB_PORT}")
    print(f"client connects back to {HOST}:{GAME_PORT}")
    try:
        tcp.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")


if __name__ == "__main__":
    main()
