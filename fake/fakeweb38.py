#!/usr/bin/env python3
"""fakeweb38.py: one fake Lambda Web Function endpoint for cloud tests of lwf38.py (never used on AWS).

  python fakeweb38.py <code dir> <port> <log file> <function name> <revision id>

Listens on 127.0.0.1:<port>. The first request starts an "environment": node index.js with AWS_LAMBDA_HTTP_ENDPOINT on
an inner port, logged as platform.initStart / initReport / invokeStart. Requests are proxied (streamed). Every
W38_FAKE_SUMMARY_S seconds a platform.invokeSummary line (requests, peak concurrency, CPU, memory); after
W38_FAKE_IDLE_S idle seconds invokeReport, spinDownStart, spinDownReport, and node stops. Same field names as the
Gate 1 check saw on AWS.
"""
import http.client, json, os, socket, subprocess, sys, threading, time, uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CODE, PORT, LOGF, NAME, REV = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
IDLE = float(os.environ.get('W38_FAKE_IDLE_S', '12'))
EVERY = float(os.environ.get('W38_FAKE_SUMMARY_S', '5'))
LOCK = threading.Lock()
TICKS = os.sysconf('SC_CLK_TCK')


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def emit(typ, record, t=None):
    t = t or time.time()
    line = json.dumps({'timestamp': iso(t), 'level': 'INFO', 'type': f'platform.{typ}', 'region': 'us-east-2',
                       'record': record}, separators=(',', ':'))
    with LOCK, open(LOGF, 'a') as f:
        f.write(json.dumps({'timestamp': int(t * 1000), 'message': line}) + '\n')


def cpu_ms(pid):
    try:
        x = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()
        return (int(x[11]) + int(x[12])) * 1000 / TICKS
    except (OSError, IndexError, ValueError):
        return 0.0


def mem_mb(pid):
    try:
        for ln in open(f'/proc/{pid}/status'):
            if ln.startswith('VmHWM:'):
                return int(ln.split()[1]) // 1024
    except OSError:
        pass
    return 0


class Env:
    def __init__(self):
        self.iid = str(uuid.uuid4())
        self.t0 = time.time()
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        self.port = s.getsockname()[1]
        s.close()
        emit('initStart', {'runtimeVersion': 'nodejs26.x:nodejs.web26.v8', 'functionName': NAME, 'revisionId': REV,
                           'instanceId': self.iid, 'initializationType': 'native-http'})
        env = dict(os.environ, AWS_LAMBDA_HTTP_ENDPOINT=f'127.0.0.1:{self.port}')
        self.p = subprocess.Popen(['node', 'index.js'], cwd=CODE, env=env, stdout=sys.stdout, stderr=sys.stderr)
        for _ in range(100):
            with socket.socket() as c:
                c.settimeout(0.2)
                if c.connect_ex(('127.0.0.1', self.port)) == 0:
                    break
            time.sleep(0.1)
        self.init_cpu = cpu_ms(self.p.pid)
        emit('initReport', {'status': 'success', 'revisionId': REV, 'instanceId': self.iid, 'initializationType': 'native-http',
                            'metrics': {'totalDurationMs': round((time.time() - self.t0) * 1000, 3),
                                        'totalCpuTimeMs': self.init_cpu, 'maxMemoryUsageMb': mem_mb(self.p.pid)}})
        emit('invokeStart', {'functionName': NAME, 'revisionId': REV, 'instanceId': self.iid})
        self.inv_t0 = time.time()
        self.busy = 0
        self.peak = 0
        self.peak_all = 0
        self.n = 0
        self.n_all = 0
        self.last = time.time()
        self.cpu_mark = self.init_cpu
        self.summary_t = time.time()

    def summary(self):
        c = cpu_ms(self.p.pid)
        emit('invokeSummary', {'startTime': iso(self.summary_t), 'revisionId': REV, 'instanceId': self.iid,
                               'metrics': {'requests': self.n, 'concurrentRequests': self.peak,
                                           'cpuTimeMs': round(c - self.cpu_mark, 3), 'maxMemoryUsageMb': mem_mb(self.p.pid)}})
        self.cpu_mark, self.n, self.peak, self.summary_t = c, 0, self.busy, time.time()

    def stop(self):
        c = cpu_ms(self.p.pid)
        m = mem_mb(self.p.pid)
        emit('invokeReport', {'status': 'success', 'revisionId': REV, 'instanceId': self.iid, 'metrics': {
            'totalCpuTimeMs': round(c - self.init_cpu, 3), 'totalDurationMs': round((time.time() - self.inv_t0) * 1000, 3),
            'totalRequests': self.n_all, 'concurrentRequests': self.peak_all, 'maxMemoryUsageMb': m}})
        emit('spinDownStart', {'functionName': NAME, 'revisionId': REV, 'instanceId': self.iid})
        t = time.time()
        self.p.terminate()
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()
        emit('spinDownReport', {'status': 'success', 'revisionId': REV, 'instanceId': self.iid, 'metrics': {
            'totalDurationMs': round((time.time() - t) * 1000, 3), 'totalCpuTimeMs': 3.0, 'maxMemoryUsageMb': m}})


STATE = {'env': None}
ELOCK = threading.Lock()


def get_env():
    with ELOCK:
        if STATE['env'] is None:
            STATE['env'] = Env()
        e = STATE['env']
        e.busy += 1
        e.n += 1
        e.n_all += 1
        e.peak = max(e.peak, e.busy)
        e.peak_all = max(e.peak_all, e.busy)
        return e


def done(e):
    with ELOCK:
        e.busy -= 1
        e.last = time.time()


def ticker():
    while True:
        time.sleep(0.5)
        with ELOCK:
            e = STATE['env']
            if e is None:
                continue
            if time.time() - e.summary_t >= EVERY:
                e.summary()
            if e.busy == 0 and time.time() - e.last >= IDLE:
                e.stop()
                STATE['env'] = None


class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def proxy(self):
        e = get_env()
        try:
            n = int(self.headers.get('content-length') or 0)
            body = self.rfile.read(n) if n else None
            hdr = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'connection', 'keep-alive')}
            c = http.client.HTTPConnection('127.0.0.1', e.port, timeout=60)
            c.request(self.command, self.path, body=body, headers=hdr)
            r = c.getresponse()
            self.send_response(r.status)
            length = r.getheader('content-length')
            for k, v in r.getheaders():
                if k.lower() not in ('transfer-encoding', 'connection', 'keep-alive', 'content-length'):
                    self.send_header(k, v)
            if length is not None:
                self.send_header('content-length', length)
                self.end_headers()
                self.wfile.write(r.read())
            else:
                self.send_header('transfer-encoding', 'chunked')
                self.end_headers()
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(b'%x\r\n%s\r\n' % (len(chunk), chunk))
                    self.wfile.flush()
                self.wfile.write(b'0\r\n\r\n')
            c.close()
        except Exception as ex:  # noqa: BLE001
            try:
                self.send_response(502)
                self.send_header('content-length', '0')
                self.end_headers()
            except Exception:  # noqa: BLE001
                pass
            print(f'proxy error: {ex}', flush=True)
        finally:
            done(e)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = proxy


if __name__ == '__main__':
    threading.Thread(target=ticker, daemon=True).start()
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    finally:
        with ELOCK:
            if STATE['env']:
                STATE['env'].stop()
