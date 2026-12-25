"""Rented hashrate and home miners on LoneStrike Cash's one SV1 port (1.5.19).

What the pool tells each miner as it connects, read off the wire: a rental
(NiceHash by its software's name, any other by a tag in its worker name) is at
500,000 before its first job; every other miner on the port, connected before,
during or after, is where it always was. Used by test_cash_app.py on the whole
app, and by test_pool_rentals.py on the pool alone.

Then what the dashboard is told about a rental, on the whole app
(rental_card_checks): its shares as the pool logs them, and a block it finds.
"""
import hashlib, json, multiprocessing, os, random, socket, struct, time


class Miner:
    """One miner's connection. `log` keeps what the pool sent, in order:
    ('diff', n) for mining.set_difficulty, ('job', id) for mining.notify."""

    def __init__(self, user, agent='cash-app-e2e/1.0', port=3335, timeout=20):
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=timeout)
        self.f = self.sock.makefile('rwb')
        self.user, self.log, self.replies, self.n, self.job = user, [], {}, 0, None
        self.subscribed = self.ask('mining.subscribe', [agent] if agent is not None else [])
        self.authorized = self.ask('mining.authorize', [user, 'x'])
        self.read(until=lambda: any(k == 'job' for k, _ in self.log), timeout=timeout)

    def send(self, method, params):
        self.n += 1
        self.f.write((json.dumps({'id': self.n, 'method': method, 'params': params}) + '\n').encode())
        self.f.flush()
        return self.n

    def take(self, line):
        m = json.loads(line)
        if m.get('method') == 'mining.set_difficulty':
            self.log.append(('diff', m['params'][0]))
        elif m.get('method') == 'mining.notify':
            self.job = m['params']
            self.log.append(('job', m['params'][0]))
        elif m.get('id') is not None:
            self.replies[m['id']] = m

    def read(self, until, timeout=10):
        end = time.time() + timeout
        while not until() and time.time() < end:
            self.sock.settimeout(max(0.05, end - time.time()))
            try:
                line = self.f.readline()
            except (socket.timeout, TimeoutError):
                self.f = self.sock.makefile('rwb')      # a timed-out reader refuses further reads
                break
            if not line:
                break
            self.take(line)
        return until()

    def ask(self, method, params, timeout=20):
        i = self.send(method, params)
        self.read(until=lambda: i in self.replies, timeout=timeout)
        return self.replies.get(i)

    def more(self, seconds):
        """whatever else comes in the next few seconds"""
        self.read(until=lambda: False, timeout=seconds)

    @property
    def ok(self):
        return bool(self.authorized) and self.authorized.get('result') is True

    @property
    def difficulties(self):
        return [v for k, v in self.log if k == 'diff']

    @property
    def at_first_job(self):
        """the difficulty its first job is mined at"""
        d = None
        for k, v in self.log:
            if k == 'job':
                return d
            d = v
        return None

    def solve(self, difficulty, timeout=600):
        """mines its last job until a hash is this difficulty, and submits it"""
        self.more(0.2)
        en1, size = self.subscribed['result'][1], self.subscribed['result'][2]
        job, prevhash, cb1, cb2, branch, version, nbits, ntime = self.job[:8]
        en2 = os.urandom(size).hex()
        root = dsha(bytes.fromhex(cb1 + en1 + en2 + cb2))
        for h in branch:
            root = dsha(root + bytes.fromhex(h))
        pb = bytes.fromhex(prevhash)
        prev = b''.join(pb[i:i + 4][::-1] for i in range(0, 32, 4))
        head = struct.pack('<I', int(version, 16)) + prev + root + struct.pack('<I', int(ntime, 16)) + struct.pack('<I', int(nbits, 16))
        nonce = grind(head, int(DIFF1 / difficulty), timeout)
        return self.ask('mining.submit', [self.user, job, en2, ntime, f'{nonce:08x}'])

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


DIFF1 = 0x00000000FFFF0000000000000000000000000000000000000000000000000000


def dsha(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def _grind(head, target, first, step, found):
    mid, tail, n = hashlib.sha256(head[:64]), head[64:], first
    sha, pack = hashlib.sha256, struct.Struct('<I').pack
    low = target >> 224                                      # the hash's top 4 bytes: few get past these
    while not found.is_set() and n < 1 << 32:
        for n in range(n, min(n + step * 50000, 1 << 32), step):
            h = mid.copy()
            h.update(tail + pack(n))
            d = sha(h.digest()).digest()
            if int.from_bytes(d[28:], 'little') <= low and int.from_bytes(d, 'little') <= target:
                return n
        n += step
    return None


def _worker(head, target, first, step, found, out):
    n = _grind(head, target, first, step, found)
    if n is not None:
        found.set()
        out.put(n)


def grind(head, target, timeout):
    """a nonce for this 76-byte header, on every core"""
    ctx = multiprocessing.get_context('fork')
    found, out, k = ctx.Event(), ctx.Queue(), os.cpu_count() or 1
    ps = [ctx.Process(target=_worker, args=(head, target, i, k, found, out), daemon=True) for i in range(k)]
    for p in ps:
        p.start()
    try:
        return out.get(timeout=timeout)
    finally:
        found.set()
        for p in ps:
            p.join(5)
            if p.is_alive():
                p.terminate()


def rental_checks(check, address, port=3335, start=42, rental=500000):
    """start: the difficulty this pool starts its own miners at"""
    home = Miner(f'{address}.bitaxe', agent='bitaxe/BM1370/v2.9.0', port=port)
    check('a home miner starts where it always did', home.ok and home.at_first_job == start, (home.authorized, home.log[:6]))

    nh = Miner(f'{address}.anything', agent='NiceHash/1.0.0', port=port)
    check(f'NiceHash, by its software, is at {rental:,} from the first difficulty it is given',
          nh.ok and nh.difficulties[:1] == [rental] and nh.at_first_job == rental, (nh.authorized, nh.log[:6]))
    for name in ('braiins', 'nicehash', 'rental', 'hashpower', 'mrr', 'MRR2', 'big.braiins', 'BRAIINS'):
        m = Miner(f'{address}.{name}', agent='', port=port)
        check(f'a rental named .{name} is at {rental:,} before its first job', m.ok and m.at_first_job == rental, (m.authorized, m.log[:6]))
        if name != 'braiins':
            m.close()
        else:
            named = m
    for name in ('mybraiinsrig', 'myrental', 'nh1', 'MrRobot'):         # 1.5.30: .mrr begins his name, too
        m = Miner(f'{address}.{name}', agent='cgminer/4.12', port=port)
        check(f'a name that only looks like one (.{name}) is a home miner', m.ok and m.at_first_job == start, (m.authorized, m.log[:6]))
        m.close()

    after = Miner(f'{address}.nerdqaxe', agent='NerdQAxe++/v1.0', port=port)
    check('a home miner that connects while rentals run starts where it always did', after.ok and after.at_first_job == start, (after.authorized, after.log[:6]))
    home.more(1.5)
    check('the home miner that was there all along kept its difficulty', set(home.difficulties) == {start}, home.log[:8])

    # a rental may ask for a higher difficulty; never for a lower one
    named.send('mining.suggest_difficulty', [1000])
    named.more(1.0)
    check('a rental that asks for less stays at its lowest', set(named.difficulties) == {start, rental} and named.difficulties[-1] == rental, named.log[:8])
    named.send('mining.suggest_difficulty', [2000000])
    named.more(1.0)
    check('a rental that asks for more gets it', named.difficulties[-1] == 2000000, named.log[-4:])
    home.send('mining.suggest_difficulty', [1000])
    home.more(1.0)
    check('a home miner that asks for a difficulty gets it, as before', home.difficulties[-1] == 1000, home.log[-4:])
    for m in (home, nh, named, after):
        m.close()


# asicseer-pool reads regtest's difficulty as 0.0078: a block takes about 33
# million hashes, a minute or less for Python on a few cores
REGTEST = 0.0078125


def share_line(user, diff, sdiff, result=True, agent=''):
    """a line of the pool's share log, as stratifier.c's parse_submit writes it"""
    t = time.time()
    o = {'workinfoid': 1, 'clientid': 7, 'enonce1': '00', 'nonce2': '00', 'nonce': '00', 'ntime': '00', 'diff': float(diff),
         'sdiff': float(sdiff), 'hash': '%064x' % random.getrandbits(200), 'result': result, 'errn': 0 if result else 5,
         'createdate': f'{int(t)},{int((t % 1) * 1e9)}', 'createby': 'code', 'createcode': 'parse_submit',
         'createinet': '0.0.0.0:3333', 'workername': user, 'username': user.split('.')[0], 'address': '172.18.0.1', 'agent': agent}
    if not result:
        o['reject-reason'] = 'Above target'
    return json.dumps(o) + '\n'


def rental_card_checks(check, settle, state, height, log_lines, address, port=3335):
    """The dashboard's "Crack the Vault" numbers (/api/state's `rentals`), for a
    rental and a home miner on the same port. No CPU finds a share at 500,000,
    so the pool's share log gets the lines theirs would write; the block is a
    real one, which the rental's connection mines and submits.
    settle(pred, seconds) waits for pred() to be true and returns it; state()
    is /api/state; height() the node's; log_lines(text) appends to the log."""
    rental, home = f'{address}.braiins', f'{address}.bitaxe'
    rentals = lambda: state().get('rentals')
    mine = lambda: next((r for r in rentals() or [] if r['name'] == rental), None)
    check('no rental mining: none listed, so no card', settle(lambda: rentals() == [], 30), rentals())
    m = Miner(rental, agent='', port=port)
    try:
        log_lines(share_line(home, 1000, 45000, agent='bitaxe/BM1370/v2.9.0'))
        tries = [500000 / max(random.random(), 1e-4) for _ in range(12)]
        for sd in tries:
            log_lines(share_line(rental, 500000, sd))
        log_lines(share_line(rental, 500000, 1200, result=False))
        t0 = time.time()
        settle(lambda: (mine() or {}).get('accepted') == 12 and mine()['rejected'] == 1, 40)
        r = mine() or {}
        check(f'a rental is listed from its first shares ({time.time() - t0:.0f} s), before the pool lists it', r.get('kind') == 'braiins'
              and r.get('proto') == 'sv1' and (r.get('accepted'), r.get('rejected'), r.get('work')) == (12, 1, 6000000), r)
        check('the home miner beside it is not', [x['name'] for x in rentals() or []] == [rental], [x['name'] for x in rentals() or []])
        best = sorted((round(x) for x in tries), reverse=True)[:3]
        check('its three best tries', (r.get('vault') or {}).get('top') == best, (r.get('vault'), best))

        h = height()
        ans = m.solve(REGTEST)
        check('the rental solves a block, and the node takes it', settle(lambda: height() > h, 60), ans)
        settle(lambda: (mine() or {}).get('blocks'), 90)
        r = mine() or {}
        check('it is the rental\'s, with its height and what it paid', [b['height'] for b in r.get('blocks') or []] == [h + 1]
              and r['blocks'][0]['amount'] > 0, r.get('blocks'))
        check('and the next vault is on: its work and tries start over, the rental\'s own go on', (r.get('vault') or {}).get('work') == 0
              and r['vault']['since'] > r['since'] and r['accepted'] == 12, r)
        # (within 10 s of a block, a share as hard as the network's difficulty is
        # taken for the one that solved it: on regtest, that is any share)
        time.sleep(max(0, r['vault']['since'] / 1000 + 11 - time.time()) if r.get('vault') else 11)
        log_lines(share_line(rental, 500000, 7.7e8))
        settle(lambda: (mine() or {}).get('accepted') == 13, 40)
        r = mine() or {}
        check('the next share is the next vault\'s', r.get('accepted') == 13 and r['vault']['work'] == 500000 and r['vault']['top'] == [770000000], r)
    finally:
        m.close()
    return rental
