# MilMo Server

A server for MilMo, the action MMO that shut down in December 2024. The original server
was never released, so this one was rebuilt from scratch by reverse-engineering the client.

It gets you from the login screen into the tutorial level with your own character. There are
no NPCs, collectables or quests yet (that data lived on the original servers and isn't in the
client). Movement, climbing and character creation all work.

Pure Python, standard library only. No dependencies.

## What you need

- Python 3.8+
- The MilMo client. It's still free on Steam (app 896590) — install it and let it download.

## Setup

1. Point the client at the server. The client connects to `gameserver.milmogame.com`, so
   redirect that name to wherever the server runs. Edit your hosts file (needs admin):

   - Windows: `C:\Windows\System32\drivers\etc\hosts`
   - Linux/macOS: `/etc/hosts`

   Add this line (use the server's IP if it's not the same machine):

   ```
   127.0.0.1   gameserver.milmogame.com
   ```

   Then flush DNS (`ipconfig /flushdns` on Windows).

2. Run the server:

   ```
   python milmo_server.py
   ```

3. Launch MilMo through Steam. Steam has to be running. You'll get the login screen, then
   character creation, then the tutorial level.

To stop pointing at the server later, remove the hosts line.

## Hosting for other people

By default the server binds to all interfaces and tells the client to connect back to
`127.0.0.1`, which only works on the same machine. To host for others, set the public address
the client should use:

```
MILMO_HOST=your.server.ip python milmo_server.py
```

Players then put `your.server.ip   gameserver.milmogame.com` in their own hosts file.

Note: this currently tracks a single character (`player.json`). Multi-account handling is one
of the things left to build.

## What works

- Login (Steam ticket and token paths)
- Character creation, saved between restarts
- Clothes and hairstyle render in-world
- Spawning into the tutorial level
- Walking, running, jumping, climbing

## What's missing

- NPCs, collectables, exploration tokens, quests, combat targets
- Other players, chat, friends
- Shops, inventory, home

Most of these follow the same pattern that's already working (a server message plus a
template), they just need the original placement data — which was server-side. A network
capture from before the shutdown would be the cleanest way to recover it.

## How it works

MilMo uses a custom binary protocol over a single TCP socket — no third-party netcode. Every
frame is `[opcode][length][payload]` with big-endian numbers. The server answers the handshake
and the handful of messages the client needs to reach the world, and serves clothing templates
on request so the character renders correctly.

`c2s_opcodes.json` is the client-to-server opcode table (id, name, framing) used to read
incoming messages. The message builders in `milmo_server.py` show the layout of each
server-to-client message.

## Legal

MilMo and its assets belong to their respective owners. This is an independent, non-commercial
project for a game that is no longer operated. It contains no game assets — you bring your own
client from Steam. Not affiliated with Junebud or Dohi Sweden.
