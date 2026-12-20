#!/usr/bin/env python3
import asyncio
import base64
import hashlib
import json
import random
import struct
import sys
import time
from collections import deque
from itertools import count

rooms = {}
ident = count(1)
LIMIT = 16384
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf8')


def tokens(value):
    return [v.strip().lower() for v in value.split(',')]


class Client:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.id = next(ident)
        self.room = None
        self.times = deque()
        self.dead = False

    async def upgrade(self):
        raw = await self.reader.readuntil(b'\r\n\r\n')
        lines = raw.decode('latin1').split('\r\n')
        method, path, ver = lines[0].split()
        headers = {}
        for line in lines[1:-2]:
            k, v = line.split(':', 1)
            headers[k.lower()] = v.strip()
        key = headers['sec-websocket-key']
        if (method != 'GET' or ver != 'HTTP/1.1' or not headers.get('host')
                or 'websocket' not in tokens(headers['upgrade'])
                or 'upgrade' not in tokens(headers['connection'])
                or headers['sec-websocket-version'] != '13'
                or len(base64.b64decode(key, validate=True)) != 16):
            raise ValueError()
        digest = hashlib.sha1((key + GUID).encode('ascii')).digest()
        self.writer.write(b'HTTP/1.1 101 Switching Protocols\r\n'
                          b'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                          b'Sec-WebSocket-Accept: ' + base64.b64encode(digest)
                          + b'\r\n\r\n')
        await self.writer.drain()

    def close(self):
        self.dead = True
        try:
            self.writer.close()
        except Exception:
            pass

    def frame(self, op, data=b''):
        if self.dead:
            return
        try:
            if self.writer.transport.get_write_buffer_size() > 262144:
                self.writer.transport.abort()
                self.close()
                return
            n = len(data)
            head = bytes([128 | op, min(n, 126)])
            if n >= 126:
                head += struct.pack('!H', n)
            self.writer.write(head + data)
        except Exception:
            self.close()

    def send(self, **msg):
        self.frame(1, encode(msg))

    def others(self, **msg):
        for peer in self.room['members'].values():
            if peer is not self:
                peer.send(**msg)

    def handle(self, msg):
        t = msg.get('t')

        if t in ('create', 'join'):
            if self.room:
                return self.send(t='err', msg='已在房间中')

            name = msg.get('name')
            self.name = (name.strip()[:12] if isinstance(name, str) else '') or '玩家'
            self.name.encode('utf8')

            if t == 'create':
                if len(rooms) >= 200:
                    return self.send(t='err', msg='服务器房间已满')

                code = str(random.randrange(1000, 10000))
                while code in rooms:
                    code = str(random.randrange(1000, 10000))

                self.room = rooms[code] = dict(
                    code=code,
                    host=self,
                    members={self.id: self},
                    lock=False
                )

                return self.send(t='room', code=code, id=self.id)

            code = str(msg.get('code'))
            room = rooms.get(code)

            if not room:
                return self.send(t='err', msg='房间不存在')

            if room['lock']:
                return self.send(t='err', msg='房间已开打')

            members = room['members']

            if len(members) >= 6:
                return self.send(t='err', msg='房间已满')

            self.room = room
            members[self.id] = self

            self.send(
                t='joined',
                code=code,
                id=self.id,
                host=room['host'].id,
                peers=[
                    dict(id=p.id, name=p.name)
                    for p in members.values()
                ]
            )

            self.others(t='peer', id=self.id, name=self.name)

        elif self.room:
            if t == 'lock' and self.room['host'] is self:
                self.room['lock'] = msg.get('v') is True

            elif t in ('to', 'all'):
                data = encode({
                    't': 'msg',
                    'from': self.id,
                    'd': msg['d']
                })

                if len(data) > LIMIT:
                    raise ValueError()

                for i, p in self.room['members'].items():
                    if ((t == 'all' and p is not self)
                            or (t == 'to' and i == msg.get('id'))):
                        p.frame(1, data)

    def leave(self):
        room = self.room

        if not room:
            return

        room['members'].pop(self.id, None)

        if room['host'] is self:
            rooms.pop(room['code'], None)

            for peer in room['members'].values():
                peer.room = None
                peer.send(t='closed')
                peer.frame(8, b'\x03\xe8')
                peer.close()
        else:
            self.others(t='left', id=self.id)

        self.room = None

    async def ping(self):
        while not self.dead:
            await asyncio.sleep(20)
            self.frame(9)

    async def read(self, n):
        buf = bytearray()

        while len(buf) < n:
            part = await asyncio.wait_for(
                self.reader.read(n - len(buf)), 60
            )

            if not part:
                raise EOFError()

            buf.extend(part)

        return buf

    async def run(self):
        while not self.dead:
            a, b = await self.read(2)

            now = time.monotonic()

            while self.times and now - self.times[0] >= 1:
                self.times.popleft()

            self.times.append(now)

            if len(self.times) > 80:
                return

            n = b & 127

            if a not in (129, 136, 137, 138) or b < 128 or n == 127:
                return

            if n == 126:
                n, = struct.unpack('!H', await self.read(2))

                if a != 129 or not 126 <= n <= LIMIT:
                    return

            mask = await self.read(4)
            raw = await self.read(n)

            data = bytes(
                v ^ mask[i % 4]
                for i, v in enumerate(raw)
            )

            if a == 136:
                if n == 1:
                    return

                if n >= 2:
                    code, = struct.unpack('!H', data[:2])

                    if (not (1000 <= code <= 1014 or 3000 <= code <= 4999)
                            or code in (1004, 1005, 1006)):
                        return

                    data[2:].decode('utf8')

                self.frame(8, data)
                return

            if a == 137:
                self.frame(10, data)

            elif a == 129:
                self.handle(json.loads(data.decode('utf8')))


async def accept(reader, writer):
    client = Client(reader, writer)
    task = None

    try:
        await asyncio.wait_for(client.upgrade(), 60)
        task = asyncio.ensure_future(client.ping())
        await client.run()

    except Exception:
        pass

    finally:
        if task:
            task.cancel()

        client.leave()
        client.close()


if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8770

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    server = loop.run_until_complete(
        asyncio.start_server(accept, '127.0.0.1', port)
    )

    print('Relay listening on port {}'.format(port), flush=True)

    try:
        loop.run_forever()

    except KeyboardInterrupt:
        pass

    finally:
        server.close()
        loop.run_until_complete(server.wait_closed())
        loop.close()
