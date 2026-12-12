#!/usr/bin/env python3
"""rec.py: drive a real interactive terminal program (Claude Code, or a shell) in a pty, optionally
through the relay, and record it. Week 10's recorder, moved to his Mac for week 11: no root, no
second user; each run gets a fresh HOME outside the studio folder instead (so no CLAUDE.md from a
parent folder can reach the request) and only the environment the run hands it.

A run folder gets:
  session.cast        asciicast v2 of the terminal (what stage 04 draws from)
  screens/NN-name.txt the screen as text at named moments (pyte)
  steps.log           what the driver typed and waited for, with times
  wire/               every API request and response (relay.mjs), when the run has a relay
  transcripts/        Claude Code's own session files (~/.claude/projects)
"""
import codecs, fcntl, json, os, pty, re, select, shutil, signal, socket, struct, subprocess, sys, termios, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'vendor'))
import pyte  # vendored (runs/vendor), so nothing gets installed on the Mac

RELAY = os.path.join(HERE, 'relay', 'relay.mjs')
READY = r'shift\+tab to cycle|\? for shortcuts'
BUSY = r'esc to interrupt'
# Claude Code's permission dialogs (manual mode): "Do you want to proceed?", "Do you want to make this edit to x?",
# "Do you want to create x?". Enter picks the highlighted first option, "1. Yes".
PERMISSION = re.compile(r'Do you want to (proceed|make this edit|create|allow|run|overwrite)')
YES_FIRST = re.compile(r'[❯>]\s*1\.\s*Yes')


def which(name):
    p = shutil.which(name)
    if not p:
        raise SystemExit(f'{name} not found on PATH')
    return p


def claude_version(claude):
    out = subprocess.run([claude, '--version'], capture_output=True, text=True).stdout.strip()
    return out.split()[0] if out else 'unknown'


def prepare_home(home, project, version, key=None):
    """A fresh HOME, as if Claude Code had been set up once before: onboarding done, this folder
    trusted and, when the run uses an API key, that key approved. Nothing else carried over."""
    if os.path.exists(home):
        shutil.rmtree(home)
    os.makedirs(os.path.join(home, '.claude'), exist_ok=True)
    cfg = {
        'numStartups': 3,
        'installMethod': 'global',
        'autoUpdates': False,
        'hasCompletedOnboarding': True,
        'lastOnboardingVersion': version,
        'lastReleaseNotesSeen': version,
        'theme': 'dark',
        'hasSeenTasksHint': True,
        'hasAcknowledgedCostThreshold': True,
        'shiftEnterKeyBindingInstalled': True,
        'userID': os.urandom(32).hex(),
        'firstStartTime': '2026-10-01T09:00:00.000Z',
        'projects': {project: {
            'allowedTools': [], 'hasTrustDialogAccepted': True, 'hasCompletedProjectOnboarding': True,
            'projectOnboardingSeenCount': 1, 'hasClaudeMdExternalIncludesApproved': False,
        }},
    }
    if key:
        cfg['customApiKeyResponses'] = {'approved': [key[-20:]], 'rejected': []}
    path = os.path.join(home, '.claude.json')
    with open(path, 'w') as f:
        json.dump(cfg, f, indent=2)
    os.chmod(path, 0o600)


def wait_port(port, timeout=10):
    t = time.time()
    while time.time() - t < timeout:
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                return
        time.sleep(0.1)
    raise SystemExit(f'relay did not open :{port}')


def start_relay(port, upstream, log_dir):
    os.makedirs(log_dir, exist_ok=True)
    out = open(os.path.join(log_dir, 'relay.out'), 'a')
    p = subprocess.Popen([which('node'), RELAY, '--port', str(port), '--log', log_dir, '--upstream', upstream],
                         stdout=out, stderr=subprocess.STDOUT)
    wait_port(port)
    return p


class Session:
    def __init__(self, run_dir, cwd, command, env, cols=80, rows=32, relay=None, title=None):
        """relay: {'port': 8891, 'upstream': 'https://api.anthropic.com'} starts relay.mjs with its log in <run_dir>/wire."""
        self.dir, self.cwd, self.command, self.env = run_dir, cwd, list(command), dict(env)
        self.cols, self.rows, self.relay_cfg = cols, rows, relay
        self.title = title or os.path.basename(run_dir.rstrip('/'))
        os.makedirs(os.path.join(self.dir, 'screens'), exist_ok=True)
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self.lock = threading.Lock()
        self.dec = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.last_out = time.time()
        self.nsnap = 0
        self.alive = True
        self.relay = None
        self.approvals = 0
        self.t0 = time.time()

    # -------------------------------------------------------------- logging
    def log(self, msg):
        line = f'{time.strftime("%H:%M:%S", time.gmtime())} +{self.t():8.2f}s {msg}'
        print(f'[{self.title}] {line}', flush=True)
        with open(os.path.join(self.dir, 'steps.log'), 'a') as f:
            f.write(line + '\n')

    def t(self):
        return round(time.time() - self.t0, 3)

    # -------------------------------------------------------------- start / stop
    def start(self):
        if self.relay_cfg:
            self.relay = start_relay(self.relay_cfg['port'], self.relay_cfg['upstream'], os.path.join(self.dir, 'wire'))
        self.t0 = time.time()
        self.cast = open(os.path.join(self.dir, 'session.cast'), 'w')
        self.cast.write(json.dumps({'version': 2, 'width': self.cols, 'height': self.rows, 'timestamp': int(self.t0),
                                    'env': {'TERM': 'xterm-256color', 'SHELL': self.env.get('SHELL', '/bin/zsh')},
                                    'title': self.title}) + '\n')
        pid, fd = pty.fork()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', self.rows, self.cols, 0, 0))
            os.chdir(self.cwd)
            os.execve(self.command[0], self.command, self.env)
        self.pid, self.fd = pid, fd
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', self.rows, self.cols, 0, 0))
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.log(f'started {" ".join(os.path.basename(c) if i == 0 else c for i, c in enumerate(self.command))} '
                 f'in {self.cwd} ({self.cols}x{self.rows})' + (f' relay :{self.relay_cfg["port"]} -> {self.relay_cfg["upstream"]}' if self.relay_cfg else ''))

    def _answer_queries(self, data):
        # Reply to the terminal queries a real terminal would answer.
        if '\x1b[6n' in data:
            with self.lock:
                y, x = self.screen.cursor.y + 1, self.screen.cursor.x + 1
            os.write(self.fd, f'\x1b[{y};{x}R'.encode())
        if '\x1b[c' in data or '\x1b[0c' in data:
            os.write(self.fd, b'\x1b[?62;22c')
        if '\x1b]11;?' in data:
            os.write(self.fd, b'\x1b]11;rgb:0f0f/1111/1515\x1b\\')
        if '\x1b]10;?' in data:
            os.write(self.fd, b'\x1b]10;rgb:e6e6/e8e8/eeee\x1b\\')

    def _read(self):
        while self.alive:
            try:
                r, _, _ = select.select([self.fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                b = os.read(self.fd, 65536)
            except OSError:
                break
            if not b:
                break
            s = self.dec.decode(b)
            now = time.time()
            with self.lock:
                self.cast.write(json.dumps([round(now - self.t0, 6), 'o', s]) + '\n')
                self.stream.feed(s)
                self.last_out = now
            try:
                self._answer_queries(s)
            except OSError:
                break
        self.alive = False

    def exited(self):
        try:
            done, _ = os.waitpid(self.pid, os.WNOHANG)
            return bool(done)
        except ChildProcessError:
            return True

    def stop(self, exit_text='/exit', timeout=20, copy_transcripts_from=None):
        self.log('stopping')
        if exit_text and self.alive:
            try:
                self.type(exit_text, cps=40); self.enter()
            except OSError:
                pass
        t = time.time()
        while time.time() - t < timeout:
            if self.exited():
                break
            time.sleep(0.3)
        else:
            try:
                os.kill(self.pid, signal.SIGTERM)
                time.sleep(1)
                os.kill(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        self.alive = False
        time.sleep(0.5)
        with self.lock:
            self.cast.close()
        if self.relay:
            self.relay.terminate()
            try:
                self.relay.wait(10)
            except subprocess.TimeoutExpired:
                self.relay.kill()
        # Claude Code's own session files (main + subagents), never its config (it can hold part of a key)
        if copy_transcripts_from and os.path.isdir(copy_transcripts_from):
            shutil.copytree(copy_transcripts_from, os.path.join(self.dir, 'transcripts'), dirs_exist_ok=True)
        self.log('stopped')

    # -------------------------------------------------------------- screen
    def text(self):
        with self.lock:
            return '\n'.join(line.rstrip() for line in self.screen.display)

    def snap(self, name):
        self.nsnap += 1
        p = os.path.join(self.dir, 'screens', f'{self.nsnap:02d}-{name}.txt')
        with open(p, 'w') as f:
            f.write(f'# {self.title} · {name} · t={self.t():.1f}s · {time.strftime("%H:%M:%S", time.gmtime())} UTC\n')
            f.write(self.text() + '\n')
        self.log(f'snap {os.path.basename(p)}')
        return p

    # -------------------------------------------------------------- input
    def write(self, s):
        os.write(self.fd, s.encode())
        with self.lock:
            self.cast.write(json.dumps([round(time.time() - self.t0, 6), 'i', s]) + '\n')

    def type(self, text, cps=30):
        for ch in text:
            self.write(ch)
            time.sleep(1 / cps)

    def enter(self):
        time.sleep(0.4)
        self.write('\r')
        self.entered = time.time()
        self.log('enter')

    def key(self, seq, name=''):
        self.write(seq)
        self.log(f'key {name or repr(seq)}')

    def say(self, text, cps=30):
        self.since = time.time()
        self.log(f'type: {text}')
        self.type(text, cps)
        self.enter()

    # -------------------------------------------------------------- waiting
    def wait_for(self, pattern, timeout=60, gone=False, snap_on_timeout=True):
        rx = re.compile(pattern)
        t = time.time()
        while time.time() - t < timeout:
            found = bool(rx.search(self.text()))
            if found != gone:
                return True
            if not self.alive:
                break
            time.sleep(0.2)
        if snap_on_timeout:
            self.snap('timeout')
        raise TimeoutError(f'{"gone" if gone else "wait"} {pattern!r} after {timeout}s')

    def wait_quiet(self, secs=3, timeout=60):
        t = time.time()
        while time.time() - t < timeout:
            if time.time() - self.last_out >= secs:
                return
            time.sleep(0.2)

    def inflight(self):
        try:
            n, ts = open(os.path.join(self.dir, 'wire', 'inflight')).read().split()
            return int(n), int(ts) / 1000
        except (OSError, ValueError):
            return 0, 0

    def approve_if_asked(self):
        """Manual mode asks before edits and commands: answer the first option (Yes) and log it,
        the way a person at the keyboard would. Returns True when it approved something."""
        scr = self.text()
        if PERMISSION.search(scr) and YES_FIRST.search(scr):
            self.approvals += 1
            what = PERMISSION.search(scr).group(0)
            self.snap(f'ask-{self.approvals}')
            time.sleep(0.6)
            self.key('\r', f'enter (approve: {what})')
            time.sleep(1.5)
            return True
        return False

    def wait_turn(self, timeout=900, settle=10, busy=BUSY, since=None, approve=True, watch=None):
        """Wait until Claude is idle: it has used the API since the call, no busy marker is on
        screen, no permission question is open, and no request is in flight or finished in the
        last `settle` seconds. watch(session, elapsed) is called about every 2 s (for snapshots).
        Returns 'done', or 'timeout' after `timeout` seconds (the session is left running)."""
        rx = re.compile(busy)
        t = time.time(); seen = False; last_watch = 0
        since = since or getattr(self, 'since', t)
        while time.time() - t < timeout:
            if approve and self.approve_if_asked():
                continue
            n, last = self.inflight()
            seen = seen or n > 0 or last > since
            if seen and n == 0 and time.time() - last >= settle and not rx.search(self.text()) and not PERMISSION.search(self.text()):
                self.log(f'turn done after {time.time() - t:.0f}s')
                return 'done'
            if not self.alive:
                raise RuntimeError('program exited')
            if watch and time.time() - last_watch >= 2:
                last_watch = time.time()
                watch(self, time.time() - t)
            time.sleep(0.5)
        self.snap('turn-timeout')
        self.log(f'turn not done after {timeout}s')
        return 'timeout'
