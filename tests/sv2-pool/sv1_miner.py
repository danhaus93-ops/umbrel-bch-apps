"""A small SV1 CPU miner (hashlib) for tests: subscribe, authorize, grind the
current job, submit. Used behind SRI's translator in test_sv2_pool.py."""
import hashlib, json, socket, struct, threading, time


def dsha(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


DIFF1 = 0x00000000FFFF0000000000000000000000000000000000000000000000000000


class Sv1Miner(threading.Thread):
    """subscribe, authorize, grind the current job with hashlib, submit."""

    def __init__(self, port, user):
        super().__init__(daemon=True)
        self.port, self.user = port, user
        self.stop = threading.Event()
        self.accepted = self.rejected = self.submitted = 0
        self.errors = []
        self.job = None
        self.diff = 1.0
        self.lock = threading.Lock()

    def send(self, f, obj):
        f.write((json.dumps(obj) + '\n').encode())
        f.flush()

    def reader(self, f):
        try:
            for line in f:
                m = json.loads(line)
                with self.lock:
                    if m.get('method') == 'mining.set_difficulty':
                        self.diff = float(m['params'][0])
                    elif m.get('method') == 'mining.notify':
                        self.job = m['params']
                        self.en2 = 0
                    elif m.get('id') == 1:
                        self.en1, self.en2size = m['result'][1], m['result'][2]
                    elif isinstance(m.get('id'), int) and m['id'] >= 100:
                        if m.get('result') is True:
                            self.accepted += 1
                        else:
                            self.rejected += 1
                            self.errors.append(m.get('error'))
        except Exception as e:  # noqa: BLE001
            self.errors.append(f'reader: {e}')

    def run(self):
        sock = socket.create_connection(('127.0.0.1', self.port), timeout=30)
        sock.settimeout(None)
        f = sock.makefile('rwb')
        self.en1 = None
        self.send(f, {'id': 1, 'method': 'mining.subscribe', 'params': ['lonestrike-e2e/1.0']})
        self.send(f, {'id': 2, 'method': 'mining.authorize', 'params': [self.user, 'x']})
        threading.Thread(target=self.reader, args=(f,), daemon=True).start()
        sid, nonce, cur = 100, 0, None
        while not self.stop.is_set():
            with self.lock:
                job, diff, en1 = self.job, self.diff, self.en1
            if not job or en1 is None:
                time.sleep(0.2)
                continue
            if job is not cur:                      # a new job: build its header
                cur, nonce = job, 0
                job_id, prevhash, cb1, cb2, branch, version, nbits, ntime = job[:8]
                with self.lock:
                    en2 = self.en2.to_bytes(self.en2size, 'big').hex()
                    self.en2 += 1
                root = dsha(bytes.fromhex(cb1 + en1 + en2 + cb2))
                for h in branch:
                    root = dsha(root + bytes.fromhex(h))
                pb = bytes.fromhex(prevhash)
                prev = b''.join(pb[i:i + 4][::-1] for i in range(0, 32, 4))
                base = (struct.pack('<I', int(version, 16)) + prev + root
                        + struct.pack('<I', int(ntime, 16)) + struct.pack('<I', int(nbits, 16)))
                target = int(DIFF1 / diff)
            for n in range(nonce, nonce + 20000):
                if int.from_bytes(dsha(base + struct.pack('<I', n)), 'little') <= target:
                    self.send(f, {'id': sid, 'method': 'mining.submit',
                                  'params': [self.user, job_id, en2, ntime, f'{n:08x}']})
                    sid += 1
                    self.submitted += 1
            nonce += 20000
            if nonce >= 0xffffffff:
                cur = None
        sock.close()
