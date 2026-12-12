#!/usr/bin/env python3
"""lwf38.py: week 38's runs. AWS says its new Lambda Web Functions don't bill the time a request waits. Is the bill
lower than classic Lambda's for the same API under the same traffic? One Express API, built by Claude Code (Opus 5.5,
medium effort, his Max plan sign-in, never an API key) from spec/SPEC.md, deployed twice in us-east-2 (Ohio):

  A (teal)    classic Lambda (Event Function) lwf38-event, Node.js 26, Arm, 512 MB, Function URL, RESPONSE_STREAM
  B (purple)  Lambda Web Function lwf38-web, Node.js 26, Arm, AWS's fixed environment (2 vCPU), ApplicationManaged

Three lanes, one at a time, each sent to A and B at the same moment by k6 at the same steady rate: chat (POST /chat,
an answer streamed from our stand-in model lwf38-model over ~3 s), shop (the week 27 mix on DynamoDB lwf38-shop) and
login (scrypt). Each run is followed by the wait until B's environments spin down (~6 min), so each run's bill holds
its own idle tail. The quiet hour (one request every 7 min for 60 min) runs alongside on the copies lwf38-event-quiet
and lwf38-web-quiet. Cost comes from AWS's own logs (A: REPORT lines' billed duration; B: platform.invokeSummary /
invokeReport CPU, memory and lifetime) at the Ohio list prices, and is checked against Cost Explorer and the CUR
export the next day.

  bash w38.sh setup            Claude Code for the builds (pinned, in the work folder only), k6, profile lwf38-agent,
                               the two Lambda quotas in us-east-2, your Max sign-in, the /usage bars
  bash w38.sh up               table lwf38-shop (made + filled), code bucket lwf38-code-*, the stand-in model
  bash w38.sh build [web|event] Claude Code builds B from SPEC.md, then ports a copy to A; each is deployed and
                               checked, failures go back to the same session (3 rounds at most); then the diff
  bash w38.sh deploy web|event|model   deploy that folder again without Claude;  check web|event: the checks again
  bash w38.sh probe            each lane 2 min on both sides, then metered (captures/probe/)
  bash w38.sh runs             3 lanes x 3 runs x 10 min on both sides + the quiet hour alongside (captures/runs/)
  bash w38.sh meter [probe]    read the logs again for every finished run;  summary: SUMMARY.md + summary.json
  bash w38.sh bill             Cost Explorer (Lambda, us-east-2, by usage type) and the CUR export's lwf38 lines
  bash w38.sh status           everything lwf38-* in us-east-2;  usage: the /usage screen
  bash w38.sh down --yes [--logs]  delete the functions, table and code bucket (and the log groups with --logs)

Stops before a Claude round when any /usage bar is at 92% or more (week 24 rule), and before a run when the metered
cost so far passes $3. AWS keys stay in ~/.config/coderlog/w38/ (profile lwf38-agent); the test's API key too
(api-key). The account id is masked (<account>) in everything saved.
"""
import concurrent.futures as cf, configparser, glob, hashlib, http.client, io, json, os, re, secrets, shutil, signal
import statistics, subprocess, sys, threading, time, urllib.parse, urllib.request, uuid, zipfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
CAPTURES = os.path.abspath(os.environ.get('W38_OUT') or os.path.join(HERE, 'out'))  # my runs: results/
WORK = os.environ.get('W38_WORK') or ('/private/tmp/w38' if sys.platform == 'darwin' else '/tmp/w38-work')
FAKE = os.environ.get('W38_FAKE')          # cloud tests of this kit only: stand-ins for claude, AWS and k6
CLAUDE = os.environ.get('W38_CLAUDE')      # the stand-in claude, in fake mode
K6 = os.environ.get('W38_K6') or 'k6'
CC_VERSION = os.environ.get('W38_CC_VERSION', '2.1.337')  # npm "latest" on 2026-12-10
MODEL = ['--model', 'claude-opus-5-5', '--effort', 'medium']
REGION = 'us-east-2'
PROFILE = 'lwf38-agent'
AWS_DIR = os.path.expanduser(os.environ.get('W38_AWS_DIR', '~/.config/coderlog/w38'))
TABLE, ROLE = 'lwf38-shop', 'lwf38-fn-role'
WEB, WEBQ, EVENT, EVENTQ, MODELFN = 'lwf38-web', 'lwf38-web-quiet', 'lwf38-event', 'lwf38-event-quiet', 'lwf38-model'
TAGS = {'video': 'w38'}
RUNTIME = 'nodejs26.x'
EVENT_MB = 512
# Ohio (us-east-2) list prices, Arm, read 2026-12-10 (facts F5, F6, F30)
PRICE = {'web_cpu_s': 0.0000276944, 'web_gb_s': 0.0000036667, 'web_req': 0.30 / 1e6,
         'event_gb_s': 0.0000133334, 'event_req': 0.20 / 1e6}
WEB_ENV_GB = 2.0          # each Web Function environment has 2 GB (docs); the upper bound if memory isn't "consumed"
CAP_USD = float(os.environ.get('W38_CAP', '3'))
LANES = {'chat': 120, 'shop': 1200, 'login': 1200}  # requests a minute (2/s, 20/s, 20/s); chat 2.5/s hit the quota of 10
RUN_MIN = float(os.environ.get('W38_RUN_MIN', '10'))
REPEAT = int(os.environ.get('W38_REPEAT', '3'))
PROBE_MIN = float(os.environ.get('W38_PROBE_MIN', '2'))
QUIET_EVERY_MIN = float(os.environ.get('W38_QUIET_EVERY', '7'))
QUIET_MIN = float(os.environ.get('W38_QUIET_MIN', '60'))
TAIL_MIN_S = float(os.environ.get('W38_TAIL_MIN_S', '390'))   # wait at least 6.5 min after a run (spin-down ~5:48)
TAIL_MAX_S = float(os.environ.get('W38_TAIL_MAX_S', '660'))   # and at most 11 min
LOG_DELAY_S = float(os.environ.get('W38_LOG_DELAY_S', '90'))  # logs reach CloudWatch a little late
ALIVE_S = float(os.environ.get('W38_ALIVE_S', '150'))
MIN_RATE_SHARE = float(os.environ.get('W38_MIN_RATE_SHARE', '0.6'))  # probe stops if a lane must drop below this         # an environment with no line for this long is gone
CAP_S = int(os.environ.get('W38_CLAUDE_CAP', str(45 * 60)))   # per Claude round
MAX_ROUNDS = 3
BUDGET = '25'  # list-price runaway stop per round (a plan run isn't billed)
ALLOW = ['Bash', 'Read', 'Write', 'Edit', 'MultiEdit', 'Glob', 'Grep', 'TodoWrite', 'Task', 'Agent']
DENY = ['WebFetch', 'WebSearch', 'Read(~/.config/coderlog/**)', 'Edit(~/.config/coderlog/**)',
        'Read(/Users/you/Desktop/dev/YouTube/**)', 'Read(~/.aws/**)']
COMMON = {'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY': '1', 'DISABLE_TELEMETRY': '1',
          'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}
SKIP = {'node_modules', '.git', '.claude', '.DS_Store', '__pycache__', 'coverage', '.npm'}
ACCT = {'id': None}
# AWS's own examples (pricing page, us-east-1/Ohio Arm, F8) and the same priced as Event Functions (F10), per 1,000
AWS_MATHS = {'chat': {'example': 'LLM streaming endpoint', 'web': 33.94 / 5e3, 'event': 101.00 / 5e3},
             'shop': {'example': 'I/O-heavy API backend', 'web': 19.61 / 1e4, 'event': 9.73 / 1e4},
             'login': {'example': 'Authorization middleware', 'web': 64.56 / 1e5, 'event': 29.33 / 1e5}}


# ------------------------------------------------------------------ small helpers
def log(msg):
    line = f'[{datetime.now(timezone.utc).strftime("%H:%M:%S")}] {mask(str(msg))}'
    print(line, flush=True)
    os.makedirs(CAPTURES, exist_ok=True)
    with open(os.path.join(CAPTURES, 'kit.log'), 'a') as f:
        f.write(line + '\n')


def die(msg):
    log(f'STOP: {msg}')
    sys.exit(1)


def which(name):
    p = shutil.which(name)
    if not p:
        die(f'{name} not found on PATH' + (' (brew install k6)' if name == 'k6' else ''))
    return p


def load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def mask(s):
    if ACCT['id']:
        s = s.replace(ACCT['id'], '<account>')
    return re.sub(r'(?<![\d.])\d{12}(?!\.?\d)', '<account>', s) if isinstance(s, str) else s


def save(path, data, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=1, default=str)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(mask(text))
    os.replace(tmp, path)
    if mode:
        os.chmod(path, mode)


def state():
    return load(os.path.join(CAPTURES, 'state.json'), {}) or {}


def set_state(key, value):
    s = state()
    s[key] = value
    save(os.path.join(CAPTURES, 'state.json'), s)


def sh(args, env=None, cwd=None, timeout=600, check=True, input=None):
    p = subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=input)
    if check and p.returncode != 0:
        die(f'{" ".join(args[:3])} failed: {(p.stderr or p.stdout).strip()[-600:]}')
    return p


def utc(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')[:-4] + 'Z'


def short_err(e):
    r = getattr(e, 'response', None)
    if isinstance(r, dict) and 'Error' in r:
        msg = f"{r['Error'].get('Code', '')}: {r['Error'].get('Message', '')}"
    else:
        msg = f'{type(e).__name__}: {e}'
    return re.sub(r'\s+', ' ', msg).strip()[:400]


def code(e):
    r = getattr(e, 'response', None)
    return (r or {}).get('Error', {}).get('Code', '') if isinstance(r, dict) else ''


def sleep_until(t):
    while time.time() < t:
        time.sleep(min(15, max(0.1, t - time.time())))


def scheme():
    return 'http://' if FAKE else 'https://'


# ------------------------------------------------------------------ AWS
_SESSION = {}


def aws():
    if 's' not in _SESSION:
        if FAKE:
            sys.path.insert(0, os.path.join(HERE, 'fake'))
            import fakeaws38
            _SESSION['s'] = fakeaws38.Session()
        else:
            os.environ['AWS_CONFIG_FILE'] = os.path.join(AWS_DIR, 'config')
            os.environ['AWS_SHARED_CREDENTIALS_FILE'] = os.path.join(AWS_DIR, 'credentials')
            for k in ('AWS_PROFILE', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN',
                      'AWS_DEFAULT_REGION', 'AWS_REGION'):
                os.environ.pop(k, None)
            import boto3
            from botocore.config import Config
            _SESSION['cfg'] = Config(retries={'max_attempts': 8, 'mode': 'adaptive'}, connect_timeout=15,
                                     read_timeout=70)
            _SESSION['s'] = boto3.Session(profile_name=PROFILE, region_name=REGION)
    return _SESSION['s']


def client(name, region=REGION):
    key = f'c:{name}:{region}'
    if key not in _SESSION:
        s = aws()
        _SESSION[key] = s.client(name, region_name=region) if FAKE else \
            s.client(name, region_name=region, config=_SESSION['cfg'])
    return _SESSION[key]


def account():
    if not ACCT['id']:
        ACCT['id'] = client('sts').get_caller_identity()['Account']
    return ACCT['id']


def api_key():
    p = os.path.join(AWS_DIR, 'api-key')
    if not os.path.exists(p):
        os.makedirs(AWS_DIR, mode=0o700, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_hex(24))
    return open(p).read().strip()


def role_arn():
    return client('iam').get_role(RoleName=ROLE)['Role']['Arn']


def quotas():
    out = {}
    try:
        out['classic_concurrency'] = client('lambda').get_account_settings()['AccountLimit']['ConcurrentExecutions']
    except Exception as e:  # noqa: BLE001
        out['classic_concurrency_error'] = short_err(e)
    try:
        w = client('lambda-web').get_web_account_settings()
        out['web'] = {**w.get('accountQuotas', {}), **w.get('accountUsage', {})}
    except Exception as e:  # noqa: BLE001
        out['web_error'] = short_err(e)
    return out


# ------------------------------------------------------------------ Claude Code (week 36's way, unchanged in spirit)
def cc_bin():
    return os.path.join(WORK, 'cc', 'node_modules', '.bin', 'claude')


def claude():
    if CLAUDE:
        return CLAUDE
    if os.path.exists(cc_bin()):
        return cc_bin()
    die('run setup first (Claude Code for these builds is not installed)')


def version():
    return (sh([claude(), '--version'], check=False).stdout.strip().split() or ['unknown'])[0]


def install_cc():
    d = os.path.join(WORK, 'cc')
    if os.path.exists(cc_bin()) and version() == CC_VERSION:
        return
    log(f'setup: installing Claude Code {CC_VERSION} for these builds only, in {d} (your own claude is not touched)')
    os.makedirs(d, exist_ok=True)
    sh([which('npm'), 'install', '--silent', '--no-audit', '--no-fund', '--prefix', d,
        f'@anthropic-ai/claude-code@{CC_VERSION}'], timeout=1200)
    if not os.path.exists(cc_bin()):
        die(f'npm did not leave a claude in {cc_bin()}')


def cfg_dir():
    return os.path.join(WORK, 'config', 'plan')


def base_env():
    keep = ('PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'SHELL', 'HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy',
            'http_proxy', 'NODE_EXTRA_CA_CERTS', 'SSL_CERT_FILE', 'TMPDIR')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault('LANG', 'en_US.UTF-8')
    env.setdefault('SHELL', '/bin/zsh')
    env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1,localhost'
    if FAKE:
        env.update({k: v for k, v in os.environ.items() if k.startswith('W38_FAKE')})
    return env


def claude_env():
    env = base_env()
    os.makedirs(os.path.join(WORK, 'tmp'), exist_ok=True)
    env.update(COMMON, TERM='xterm-256color', TMPDIR=os.path.join(WORK, 'tmp'), CLAUDE_CONFIG_DIR=cfg_dir())
    return env


def write_config(ver):
    d = cfg_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, '.claude.json')
    data = load(path, {}) or {}
    data.update({'numStartups': max(3, int(data.get('numStartups') or 0)), 'autoUpdates': False,
                 'hasCompletedOnboarding': True, 'lastOnboardingVersion': ver, 'lastReleaseNotesSeen': ver,
                 'theme': 'dark', 'hasSeenTasksHint': True, 'hasAcknowledgedCostThreshold': True,
                 'shiftEnterKeyBindingInstalled': True, 'claudeInChromeDefaultEnabled': False,
                 'fullscreenUpsellSeenCount': max(3, int(data.get('fullscreenUpsellSeenCount') or 0)),
                 'firstStartTime': data.get('firstStartTime') or '2026-10-01T09:00:00.000Z'})
    data.setdefault('userID', os.urandom(32).hex())
    save(path, data, 0o600)
    st = load(os.path.join(d, 'settings.json'), {}) or {}
    st['permissions'] = {'allow': ALLOW, 'deny': DENY}
    st.update(disableClaudeAiConnectors=True, syncClaudeAiPlugins=False, syncClaudeAiSkills=False,
              autoMemoryEnabled=False)
    if not FAKE:
        st['forceLoginMethod'] = 'claudeai'
    save(os.path.join(d, 'settings.json'), st)


def trust(folder):
    path = os.path.join(cfg_dir(), '.claude.json')
    data = load(path, {}) or {}
    data.setdefault('projects', {})[folder] = {
        'allowedTools': [], 'hasTrustDialogAccepted': True, 'hasCompletedProjectOnboarding': True,
        'projectOnboardingSeenCount': 1, 'hasClaudeMdExternalIncludesApproved': False}
    save(path, data, 0o600)


def auth_status():
    p = sh([claude(), 'auth', 'status', '--json'], env=claude_env(), cwd=WORK, check=False, timeout=60)
    try:
        st = json.loads(p.stdout)
    except ValueError:
        st = {'loggedIn': False, 'raw': (p.stdout + p.stderr).strip()[-300:]}
    hide = ('email', 'uuid', 'org', 'name', 'account')
    return {k: ('***' if any(h in k.lower() for h in hide) or k.lower().endswith('id') else v) for k, v in st.items()}


BAR_RE = re.compile(r'(Current session|Current week(?: \([^)\n]*\))?)(?:[^%]|%(?!\s*used)){0,240}?\b(\d{1,3})%\s*used', re.I)


def bars_from(text):
    out = {}
    for m in BAR_RE.finditer(text):
        out.setdefault(re.sub(r'\s+', ' ', m.group(1)).strip(), int(m.group(2)))
    return out


def screen(cmd, name):
    """One slash command in an interactive session (no model request), its screen saved as text."""
    if FAKE:
        return {'file': None, 'bars': json.loads(os.environ.get('W38_FAKE_BARS') or '{}'), 'at': time.time()}
    import rec
    d = os.path.join(CAPTURES, 'usage', name)
    os.makedirs(d, exist_ok=True)
    cwd = os.path.join(WORK, 'screens')
    os.makedirs(cwd, exist_ok=True)
    trust(cwd)
    s = rec.Session(d, cwd, [claude()], claude_env(), cols=110, rows=44, title=name)
    s.start()
    t = time.time()
    while time.time() - t < 60:
        txt = s.text()
        if re.search(rec.READY, txt):
            break
        if re.search(r'Esc to cancel|Enter to \w+ · Esc to (?!exit)', txt):
            s.key('\x1b', 'esc (start-up dialog)')
        time.sleep(1)
    s.type(cmd)
    time.sleep(1)
    s.enter()
    tries = 0
    t = time.time()
    while True:  # the plan bars load from the network: wait for them, press r to retry if they fail
        time.sleep(2)
        txt = s.text()
        if bars_from(txt) or time.time() - t > 40:
            break
        if "Couldn't load usage" in txt and tries < 3:
            tries += 1
            time.sleep(3)
            s.key('r', f'retry {tries}')
    p = s.snap(cmd.strip('/'))
    s.key('\x1b', 'esc')
    s.stop()
    bars = bars_from(open(p).read())
    log(f'{cmd} -> {os.path.relpath(p, CAPTURES)} {bars}')
    return {'file': p, 'bars': bars, 'at': time.time()}


def usage_check(label):
    u = screen('/usage', label)
    with open(os.path.join(CAPTURES, 'usage-runs.jsonl'), 'a') as f:
        f.write(json.dumps({'label': label, 'bars': u['bars'], 'at': utc()}) + '\n')
    if not u['bars']:
        log(f'{label}: the /usage bars did not load; going on (a usage limit still stops the round)')
    for k, pct in (u['bars'] or {}).items():
        if pct >= 92:
            die(f'{k} is at {pct}%: wait for it to reset before the next Claude round (nothing was started)')
    return u['bars']


def tool_text(c):
    x = c.get('content')
    if isinstance(x, list):
        x = ' '.join(str(i.get('text', '')) for i in x if isinstance(i, dict))
    return str(x or '')


def run_claude(prompt, sid, resume, d, cwd, cap=CAP_S):
    """One claude -p round on his Max sign-in. Events, transcript and a short record into d."""
    os.makedirs(d, exist_ok=True)
    cmd = [claude(), '-p', prompt, '--output-format', 'stream-json', '--verbose', '--permission-mode', 'default',
           *(['--resume', sid] if resume else ['--session-id', sid]),
           '--disallowedTools', 'WebFetch', 'WebSearch', '--max-budget-usd', BUDGET, *MODEL]
    with open(os.path.join(d, 'command.txt'), 'w') as f:
        f.write('claude ' + ' '.join(('"<prompt>"' if c == prompt else c) for c in cmd[1:]) + f'\n\n{prompt}\n')
    t0 = time.time()
    calls, init, result, texts = [], None, None, []
    env = claude_env()
    env['PATH'] = os.pathsep.join([os.path.dirname(shutil.which('node') or '/usr/bin/node'), env.get('PATH', '')])
    with open(os.path.join(d, 'events.jsonl'), 'w') as ev_out, open(os.path.join(d, 'stderr.txt'), 'w') as err:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                             text=True, start_new_session=True)
        stopped = {'cap': False}

        def stop():
            stopped['cap'] = True
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass
        killer = threading.Timer(max(1, cap), stop)
        killer.start()
        for line in p.stdout:
            now = round(time.time() - t0, 3)
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get('type') == 'system' and e.get('subtype') == 'init':
                init = {'t': now, **{k: e.get(k) for k in ('model', 'claude_code_version', 'permissionMode',
                                                            'apiKeySource', 'effort', 'session_id')}}
            if e.get('type') == 'assistant':
                for c in (e.get('message') or {}).get('content') or []:
                    if c.get('type') == 'tool_use':
                        inp = c.get('input') or {}
                        calls.append({'t': now, 'name': c.get('name'), 'id': c.get('id'),
                                      'command': str(inp.get('command') or '')[:2000] if c.get('name') == 'Bash' else None,
                                      'file': inp.get('file_path')})
                    if c.get('type') == 'text' and c.get('text'):
                        texts.append({'t': now, 'text': c['text'][:2000]})
            if e.get('type') == 'user':
                for c in (e.get('message') or {}).get('content') or []:
                    if isinstance(c, dict) and c.get('type') == 'tool_result':
                        for call in calls:
                            if call['id'] == c.get('tool_use_id'):
                                call.update(error=bool(c.get('is_error')), done_t=now, out=tool_text(c)[-800:])
            if e.get('type') == 'result':
                result = e
            ev_out.write(json.dumps({'t': now, 'e': e}) + '\n')
            ev_out.flush()
        p.wait()
        killer.cancel()
    new_sid = (result or {}).get('session_id') or (init or {}).get('session_id') or sid
    for root, _dirs, files in os.walk(os.path.join(cfg_dir(), 'projects')):
        for fn in files:
            if fn.startswith(new_sid) or fn.startswith(sid):
                shutil.copy(os.path.join(root, fn), os.path.join(d, 'transcript.jsonl'))
    errtext = open(os.path.join(d, 'stderr.txt')).read()
    rtext = str((result or {}).get('result') or '')
    limited = bool(re.search(r'usage limit|limit reached|rate.?limit|out of (extra )?usage', rtext + errtext[-2000:],
                             re.I)) and (result is None or result.get('is_error'))
    r = {'session': new_sid, 'start_utc': utc(t0), 'wall_s': round(time.time() - t0, 1), 'exit': p.returncode,
         'timed_out': stopped['cap'], 'usage_limit': limited, 'init': init, 'calls': len(calls),
         'bash': [c['command'] for c in calls if c.get('command')][:200], 'texts': texts[-4:],
         'result': {k: (result or {}).get(k) for k in ('subtype', 'is_error', 'duration_ms', 'num_turns',
                                                        'total_cost_usd', 'usage', 'result')}}
    save(os.path.join(d, 'round.json'), r)
    if init and init.get('apiKeySource') not in (None, 'none', ''):
        log(f'WARNING: apiKeySource {init.get("apiKeySource")} (expected the Max sign-in)')
    return r


# ------------------------------------------------------------------ AWS: table, bucket, log groups
def ensure_table():
    ddb = client('dynamodb')
    try:
        ddb.describe_table(TableName=TABLE)
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            raise
        log(f'up: creating table {TABLE} (on demand, index gsi1)')
        ddb.create_table(
            TableName=TABLE, BillingMode='PAY_PER_REQUEST',
            AttributeDefinitions=[{'AttributeName': a, 'AttributeType': 'S'} for a in ('pk', 'sk', 'gsi1pk', 'gsi1sk')],
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            GlobalSecondaryIndexes=[{'IndexName': 'gsi1', 'Projection': {'ProjectionType': 'ALL'},
                                     'KeySchema': [{'AttributeName': 'gsi1pk', 'KeyType': 'HASH'},
                                                   {'AttributeName': 'gsi1sk', 'KeyType': 'RANGE'}]}],
            Tags=[{'Key': k, 'Value': v} for k, v in TAGS.items()])
    for _ in range(120):
        t = ddb.describe_table(TableName=TABLE)['Table']
        if t['TableStatus'] == 'ACTIVE' and all(i.get('IndexStatus') == 'ACTIVE' for i in t.get('GlobalSecondaryIndexes', [])):
            break
        time.sleep(5)
    else:
        die(f'table {TABLE} did not become active')
    seed()


def seed():
    from boto3.dynamodb.types import TypeSerializer
    sys.path.insert(0, os.path.join(HERE, 'data'))
    import gen38
    ddb = client('dynamodb')
    have = ddb.get_item(TableName=TABLE, Key={'pk': {'S': 'META#seed'}, 'sk': {'S': 'META'}}).get('Item')
    if have and have.get('version', {}).get('S') == gen38.SEED_VERSION:
        log(f'up: table {TABLE} already filled ({gen38.SEED_VERSION})')
        return
    ser = TypeSerializer()
    items = list(gen38.items())
    meta = items.pop()  # the marker goes last, after everything else is in
    batches = [items[i:i + 25] for i in range(0, len(items), 25)]
    log(f'up: filling {TABLE}: {len(items)} items in {len(batches)} batches (products, orders, users)')
    t0 = time.time()

    def put(batch):
        req = {TABLE: [{'PutRequest': {'Item': {k: ser.serialize(v) for k, v in it.items()}}} for it in batch]}
        for attempt in range(12):
            left = ddb.batch_write_item(RequestItems=req).get('UnprocessedItems') or {}
            if not left:
                return
            req = left
            time.sleep(min(5, 0.2 * 2 ** attempt))
        raise RuntimeError('batch_write_item kept leaving items unprocessed')
    with cf.ThreadPoolExecutor(8) as ex:
        list(ex.map(put, batches))
    ddb.put_item(TableName=TABLE, Item={k: ser.serialize(v) for k, v in meta.items()})
    log(f'up: filled in {time.time() - t0:.0f} s')


def ensure_bucket():
    s3 = client('s3')
    b = state().get('bucket')
    if b:
        try:
            s3.head_bucket(Bucket=b)
            return b
        except Exception:  # noqa: BLE001
            pass
    b = f'lwf38-code-{secrets.token_hex(3)}'
    log(f'up: creating code bucket {b} (versioned; Lambda may read Web Function code from it)')
    s3.create_bucket(Bucket=b, CreateBucketConfiguration={'LocationConstraint': REGION})
    s3.put_public_access_block(Bucket=b, PublicAccessBlockConfiguration={
        'BlockPublicAcls': True, 'IgnorePublicAcls': True, 'BlockPublicPolicy': True, 'RestrictPublicBuckets': True})
    s3.put_bucket_versioning(Bucket=b, VersioningConfiguration={'Status': 'Enabled'})
    s3.put_bucket_tagging(Bucket=b, Tagging={'TagSet': [{'Key': k, 'Value': v} for k, v in TAGS.items()]})
    acct = account()
    s3.put_bucket_policy(Bucket=b, Policy=json.dumps({'Version': '2012-10-17', 'Statement': [{
        'Sid': 'LambdaReadsWebFunctionCode', 'Effect': 'Allow', 'Principal': {'Service': 'lambda.amazonaws.com'},
        'Action': ['s3:GetObject', 's3:GetObjectVersion'], 'Resource': f'arn:aws:s3:::{b}/*',
        'Condition': {'ArnLike': {'aws:SourceArn': f'arn:aws:lambda:{REGION}:{acct}:web-function/lwf38-*/revision/*'}}}]}))
    set_state('bucket', b)
    return b


def ensure_log_group(name, days=30):
    logs = client('logs')
    try:
        logs.create_log_group(logGroupName=name, tags=TAGS)
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceAlreadyExistsException':
            raise
    logs.put_retention_policy(logGroupName=name, retentionInDays=days)


def web_group(name):
    return f'/aws/lambda/web/{name}'


def event_group(name):
    return f'/aws/lambda/{name}'


# ------------------------------------------------------------------ packaging
def package(src, label):
    """Zip a build folder the way the deploy contract says: its files without node_modules, then a fresh
    `npm install --omit=dev` (pure JavaScript only). Returns (zip path, sha256)."""
    stage = os.path.join(WORK, 'pkg', label)
    shutil.rmtree(stage, ignore_errors=True)
    shutil.copytree(src, stage, ignore=shutil.ignore_patterns(*SKIP))
    if os.path.exists(os.path.join(stage, 'package.json')):
        pj = load(os.path.join(stage, 'package.json'), {}) or {}
        if pj.get('dependencies'):
            env = base_env()
            sh([which('npm'), 'install', '--omit=dev', '--no-audit', '--no-fund', '--silent', '--ignore-scripts'],
               cwd=stage, env=env, timeout=900)
    out = os.path.join(WORK, 'pkg', f'{label}.zip')
    size = 0
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(stage):
            dirs[:] = sorted(d for d in dirs if d not in ('.git', '.claude'))
            for fn in sorted(files):
                full = os.path.join(root, fn)
                if os.path.islink(full):
                    continue
                rel = os.path.relpath(full, stage)
                info = zipfile.ZipInfo(rel, date_time=(2026, 12, 10, 0, 0, 0))
                info.external_attr = (0o755 if os.access(full, os.X_OK) else 0o644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with open(full, 'rb') as f:
                    data = f.read()
                size += len(data)
                z.writestr(info, data)
    sha = hashlib.sha256(open(out, 'rb').read()).hexdigest()
    log(f'package {label}: {os.path.getsize(out) / 1e6:.1f} MB zipped, {size / 1e6:.1f} MB unzipped')
    if size > 240e6:
        die(f'{label} is {size / 1e6:.0f} MB unzipped; classic Lambda allows 250 MB')
    return out, sha


def upload(path, key):
    b = ensure_bucket()
    with open(path, 'rb') as f:
        r = client('s3').put_object(Bucket=b, Key=key, Body=f.read())  # the bucket carries the video=w38 tag
    return {'bucket': b, 'key': key, 'versionId': r.get('VersionId')}


# ------------------------------------------------------------------ Web Functions (side B, the model, the quiet copy)
def web_env(extra=None):
    e = {'API_KEY': api_key(), 'TABLE_NAME': TABLE, 'SHOP_REGION': REGION}
    if state().get('model_url'):
        e['MODEL_URL'] = state()['model_url']
    e.update(extra or {})
    return e


def wait_http(url, timeout=120):
    """A new URL can take a little while to answer (DNS, first environment): wait for any HTTP reply to /health."""
    t0, last = time.time(), ''
    while time.time() - t0 < timeout:
        try:
            r = http_call('GET', f'{url}/health', timeout=30)
            return r['status'], round(time.time() - t0, 1)
        except Exception as e:  # noqa: BLE001
            last = short_err(e)
            time.sleep(3)
    die(f'{url} gave no HTTP reply in {timeout} s: {last}')


def wait_web(name, rev_id, timeout=600):
    lw = client('lambda-web')
    ep = f'{name}-endpoint'
    t0 = time.time()
    last = ''
    while time.time() - t0 < timeout:
        r = lw.get_web_function_revision(functionName=name, revisionId=rev_id)
        e = lw.get_web_function_endpoint(functionName=name, endpointName=ep)
        weights = [w['revisionId'] for w in e.get('revisionWeights', [])]
        last = f"revision {r['state']} {r.get('stateReason', '')[:120]}; endpoint {e['state']} " \
               f"{e.get('updateStatus', '')} -> {weights}"
        if r['state'] == 'Failed':
            die(f'{name} revision {rev_id} failed: {r.get("stateReason")} {r.get("errors")}')
        if r['state'] == 'Active' and e['state'] == 'Active' and rev_id in weights and \
                e.get('updateStatus') in (None, 'Successful'):
            return scheme() + e['domainName']
        time.sleep(3)
    die(f'{name} not ready after {timeout} s: {last}')


def deploy_web(name, zip_path, env, max_conc=64, desc=''):
    lw = client('lambda-web')
    obj = upload(zip_path, f'{name}/{os.path.basename(zip_path)[:-4]}-{int(time.time())}.zip')
    ensure_log_group(web_group(name))
    build = {'codeConfig': {'s3Object': {k: v for k, v in obj.items() if v}}, 'runtimeConfig': {'runtime': RUNTIME}}
    svc = {'executionRoleArn': role_arn(), 'timeoutSeconds': 30, 'maxConcurrencyPerEnvironment': max_conc,
           'environmentVariables': env,  # INFO is the default; said out loud because B's bill is read from these lines
           'telemetryConfig': {'loggingConfig': {'logGroup': web_group(name), 'applicationLogLevel': 'INFO',
                                                 'systemLogLevel': 'INFO'}}}
    t0 = time.time()
    exists = True
    try:
        lw.get_web_function(functionName=name)
    except Exception as e:  # noqa: BLE001
        if code(e) not in ('ResourceNotFoundException', 'NotFoundException') and 'not found' not in short_err(e).lower():
            raise
        exists = False
    if not exists:
        r = lw.create_web_function(
            functionName=name, tags=TAGS,
            revisionConfig={'description': desc[:200], 'buildConfig': build, 'serviceConfig': svc},
            endpointConfig={'endpointName': f'{name}-endpoint', 'endpointType': 'HomeRegion',
                            'authType': 'ApplicationManaged', 'autoDeploymentMode': 'LatestRevision'})
        rev = (r.get('revision') or {}).get('revisionId')
    else:
        r = lw.create_web_function_revision(functionName=name, description=desc[:200], buildConfig=build,
                                            serviceConfig=svc)
        rev = r['revisionId']
    url = wait_web(name, rev)
    st, first = wait_http(url)
    took = round(time.time() - t0, 1)
    log(f'deploy {name}: revision {rev} live at {url} in {took} s ({"new function" if not exists else "new revision"}; '
        f'/health {st} after {first} s)')
    rec = {'name': name, 'url': url, 'revision': rev, 'deploy_s': took, 'object': obj, 'at': utc(), 'runtime': RUNTIME,
           'max_concurrency_per_env': max_conc}
    deployed = state().get('deployed', {})
    deployed[name] = rec
    set_state('deployed', deployed)
    return rec


def delete_web(name):
    lw = client('lambda-web')
    for attempt in range(2):
        try:
            lw.delete_web_function(functionName=name)
            log(f'down: deleted Web Function {name}')
            return
        except Exception as e:  # noqa: BLE001
            if code(e) in ('ResourceNotFoundException', 'NotFoundException'):
                return
            if attempt == 0 and code(e) in ('ConflictException', 'ValidationException'):
                log(f'down: {name}: {short_err(e)[:160]}; deleting its endpoint first')
                try:
                    lw.delete_web_function_endpoint(functionName=name, endpointName=f'{name}-endpoint')
                except Exception as e2:  # noqa: BLE001
                    log(f'down: {name}-endpoint: {short_err(e2)[:160]}')
                time.sleep(20)
                continue
            log(f'down: {name}: {short_err(e)}')
            return


# ------------------------------------------------------------------ Event Functions (side A, its quiet copy)
def deploy_event(name, zip_path, env, desc=''):
    lam = client('lambda')
    obj = upload(zip_path, f'{name}/{os.path.basename(zip_path)[:-4]}-{int(time.time())}.zip')
    ensure_log_group(event_group(name))
    s3code = {'S3Bucket': obj['bucket'], 'S3Key': obj['key'], **({'S3ObjectVersion': obj['versionId']} if obj['versionId'] else {})}
    t0 = time.time()
    runtime = state().get('event_runtime') or RUNTIME
    try:
        lam.get_function(FunctionName=name)
        exists = True
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            raise
        exists = False
    conf = dict(Role=role_arn(), Handler='lambda.handler', Timeout=30, MemorySize=EVENT_MB,
                Environment={'Variables': env}, Description=desc[:250],
                LoggingConfig={'LogFormat': 'Text', 'LogGroup': event_group(name)})
    if not exists:
        for attempt in range(6):
            try:
                lam.create_function(FunctionName=name, Runtime=runtime, Code=s3code, Architectures=['arm64'],
                                    Tags=TAGS, Publish=False, **conf)
                break
            except Exception as e:  # noqa: BLE001
                msg = short_err(e)
                if 'runtime' in msg.lower() and runtime == RUNTIME:
                    runtime = 'nodejs24.x'
                    log(f'deploy {name}: {RUNTIME} refused ({msg[:120]}); using {runtime}')
                    set_state('event_runtime', runtime)
                    continue
                if 'role' in msg.lower() and 'assume' in msg.lower() and attempt < 5:
                    time.sleep(8)  # a new role takes a few seconds to be usable
                    continue
                raise
    else:
        lam.update_function_code(FunctionName=name, Architectures=['arm64'], **s3code)
        lam.get_waiter('function_updated_v2').wait(FunctionName=name)
        lam.update_function_configuration(FunctionName=name, **conf)
    lam.get_waiter('function_active_v2').wait(FunctionName=name)
    lam.get_waiter('function_updated_v2').wait(FunctionName=name)
    try:
        url = lam.get_function_url_config(FunctionName=name)['FunctionUrl']
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            raise
        url = lam.create_function_url_config(FunctionName=name, AuthType='NONE', InvokeMode='RESPONSE_STREAM')['FunctionUrl']
        lam.add_permission(FunctionName=name, StatementId='public-url', Action='lambda:InvokeFunctionUrl',
                           Principal='*', FunctionUrlAuthType='NONE')
        try:
            lam.add_permission(FunctionName=name, StatementId='public-url-invoke', Action='lambda:InvokeFunction',
                               Principal='*', InvokedViaFunctionUrl=True)
        except Exception as e:  # noqa: BLE001
            log(f'deploy {name}: second URL permission not added ({short_err(e)[:160]})')
        time.sleep(5)
    url = url.rstrip('/')
    if FAKE:
        url = url.replace('https://', 'http://')
    st, first = wait_http(url)
    took = round(time.time() - t0, 1)
    log(f'deploy {name}: {runtime}, {EVENT_MB} MB, arm64, live at {url} in {took} s (/health {st} after {first} s)')
    if st == 403:
        die(f'{name}: the Function URL answers 403 Forbidden, so AWS is not letting the public URL through (an account '
            f'setting or a missing permission). Nothing was sent to Claude; tell the thread.')
    rec = {'name': name, 'url': url, 'deploy_s': took, 'object': obj, 'at': utc(), 'runtime': runtime,
           'memory_mb': EVENT_MB}
    deployed = state().get('deployed', {})
    deployed[name] = rec
    set_state('deployed', deployed)
    return rec


def delete_event(name):
    lam = client('lambda')
    try:
        lam.delete_function(FunctionName=name)
        log(f'down: deleted function {name} (its URL with it)')
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            log(f'down: {name}: {short_err(e)}')


# ------------------------------------------------------------------ the kit's checks (the "Done means" of SPEC.md)
def http_call(method, url, body=None, headers=None, timeout=20, stream=False):
    u = urllib.parse.urlsplit(url)
    conn = (http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection)(u.netloc, timeout=timeout)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    h = dict(headers or {})
    if data is not None:
        h.setdefault('content-type', 'application/json')
    t0 = time.time()
    conn.request(method, u.path + (f'?{u.query}' if u.query else ''), body=data, headers=h)
    r = conn.getresponse()
    out = {'status': r.status, 'headers': {k.lower(): v for k, v in r.getheaders()}, 't_head': time.time() - t0}
    if stream:
        events, first, last = [], None, None
        while True:
            line = r.readline()
            if not line:
                break
            line = line.decode(errors='replace').rstrip('\r\n')
            if line.startswith('data: '):
                now = time.time() - t0
                first = first if first is not None else now
                last = now
                events.append(line[6:])
        out.update(events=events, t_first=first, t_last=last, t_end=time.time() - t0)
    else:
        raw = r.read()
        out['t_end'] = time.time() - t0
        try:
            out['json'] = json.loads(raw or b'null')
        except ValueError:
            out['json'] = None
            out['text'] = raw[:300].decode(errors='replace')
    conn.close()
    return out


def checks(base, quick=False):
    """SPEC.md's endpoints against a deployed side. Returns [{check, ok, detail}]."""
    K = {'x-lwf38-key': api_key()}
    res = []

    def add(name, ok, detail=''):
        res.append({'check': name, 'ok': bool(ok), 'detail': str(detail)[:300]})

    def safe(name, fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            add(name, False, f'error: {short_err(e)}')

    def health():
        r = http_call('GET', f'{base}/health')
        add('GET /health is 200 {"ok":true} without a key', r['status'] == 200 and (r.get('json') or {}).get('ok') is True,
            f"{r['status']} {r.get('json') or r.get('text')}")
    safe('health', health)
    if quick:
        return res

    def nokey():
        r = http_call('GET', f'{base}/products/P000001')
        add('no key is 401', r['status'] == 401, r['status'])
    safe('no key', nokey)

    def product():
        r = http_call('GET', f'{base}/products/P000001', headers=K)
        j = r.get('json') or {}
        add('GET /products/P000001', r['status'] == 200 and j.get('sku') == 'P000001' and
            all(k in j for k in ('name', 'category', 'price_cents', 'stock')), f"{r['status']} {j}")
        r = http_call('GET', f'{base}/products/P999999', headers=K)
        add('unknown product is 404', r['status'] == 404, r['status'])
    safe('product', product)

    def category():
        r = http_call('GET', f'{base}/products?category=kitchen&limit=5', headers=K)
        j = r.get('json') or {}
        items = j.get('items') or []
        skus = [i.get('sku') for i in items]
        ok = r['status'] == 200 and len(items) == 5 and all(i.get('category') == 'kitchen' for i in items) and \
            skus == sorted(skus) and j.get('next') == skus[-1]
        add('GET /products?category=kitchen&limit=5', ok, f"{r['status']} skus {skus} next {j.get('next')}")
        if ok:
            r2 = http_call('GET', f"{base}/products?category=kitchen&limit=5&after={j['next']}", headers=K)
            s2 = [i.get('sku') for i in (r2.get('json') or {}).get('items') or []]
            add('the next page starts after `after`', r2['status'] == 200 and s2 and s2[0] > skus[-1], f'{r2["status"]} {s2}')
        r = http_call('GET', f'{base}/products', headers=K)
        add('GET /products without category is 400', r['status'] == 400, r['status'])
    safe('category', category)

    def orders():
        before = {s: http_call('GET', f'{base}/products/{s}', headers=K)['json'] for s in ('P000007', 'P000008')}
        cust = 990 + secrets.randbelow(10)
        r = http_call('POST', f'{base}/orders', {'customer_id': cust, 'lines': [{'sku': 'P000007', 'qty': 2},
                                                                              {'sku': 'P000008', 'qty': 1}]}, headers=K)
        j = r.get('json') or {}
        want = 2 * before['P000007']['price_cents'] + before['P000008']['price_cents']
        add('POST /orders is 201 with the right total', r['status'] == 201 and j.get('total_cents') == want and
            j.get('id') and not str(j.get('id')).startswith('O0'), f"{r['status']} {j}")
        if r['status'] != 201:
            return
        oid = j['id']
        ok = False
        for _ in range(6):
            now = http_call('GET', f'{base}/products/P000007', headers=K)['json']['stock']
            if now == before['P000007']['stock'] - 2:
                ok = True
                break
            time.sleep(0.5)
        add('the order took 2 off P000007\'s stock', ok, f"{before['P000007']['stock']} -> {now}")
        g = http_call('GET', f'{base}/orders/{oid}', headers=K)
        add('GET /orders/:id returns it', g['status'] == 200 and (g.get('json') or {}).get('total_cents') == want, g['status'])
        c = http_call('GET', f'{base}/customers/{cust}/orders', headers=K)
        ids = [o.get('id') for o in (c.get('json') or {}).get('items') or []]
        add('GET /customers/:id/orders lists it first', c['status'] == 200 and ids[:1] == [oid], f"{c['status']} {ids[:3]}")
        g = http_call('GET', f'{base}/orders/O999999', headers=K)
        add('unknown order is 404', g['status'] == 404, g['status'])
        r = http_call('POST', f'{base}/orders', {'customer_id': cust, 'lines': [{'sku': 'P000009', 'qty': 1},
                                                                              {'sku': 'P009999', 'qty': 1}]}, headers=K)
        add('out of stock is 409', r['status'] == 409, f"{r['status']} {r.get('json')}")
        s9 = http_call('GET', f'{base}/products/P009999', headers=K)['json']['stock']
        add('and nothing was taken', s9 == 0, f'P009999 stock {s9}')
        r = http_call('POST', f'{base}/orders', {'customer_id': cust, 'lines': [{'sku': 'P123456', 'qty': 1}]}, headers=K)
        add('unknown sku in an order is 404', r['status'] == 404, f"{r['status']} {r.get('json')}")
        r = http_call('POST', f'{base}/orders', {'customer_id': 'x', 'lines': []}, headers=K)
        add('a bad order body is 400', r['status'] == 400, r['status'])
    safe('orders', orders)

    def login():
        r = http_call('POST', f'{base}/login', {'username': 'user0001', 'password': 'pass-1-lwf38'}, headers=K)
        tok = (r.get('json') or {}).get('token', '')
        add('right password is 200 with a 64-hex token', r['status'] == 200 and re.fullmatch(r'[0-9a-f]{64}', tok or ''),
            f"{r['status']} {round(r['t_end'] * 1000)} ms")
        r = http_call('POST', f'{base}/login', {'username': 'user0001', 'password': 'nope'}, headers=K)
        add('wrong password is 401', r['status'] == 401, r['status'])
        r = http_call('POST', f'{base}/login', {'username': 'nobody', 'password': 'nope'}, headers=K)
        add('unknown user is 401', r['status'] == 401, f"{r['status']} {round(r['t_end'] * 1000)} ms")
    safe('login', login)

    def chat():
        best = None
        for _ in range(2):  # a cold start can hold the first token back once
            r = http_call('POST', f'{base}/chat', {'message': 'How much does waiting cost?'}, headers=K, stream=True,
                          timeout=30)
            toks = [e for e in r.get('events', []) if e != '[DONE]']
            ok = r['status'] == 200 and 'text/event-stream' in r['headers'].get('content-type', '') and \
                len(toks) >= 50 and r['events'][-1:] == ['[DONE]'] and (r['t_last'] - r['t_first']) >= 2.0 and \
                r['t_first'] <= 1.5
            d = (f"{r['status']} {r['headers'].get('content-type')} tokens {len(toks)} first {r.get('t_first') or 0:.2f}s "
                 f"last {r.get('t_last') or 0:.2f}s")
            best = (ok, d)
            if ok:
                break
        add('POST /chat streams 60 tokens as they arrive', *best)
        r = http_call('POST', f'{base}/chat', {'message': ''}, headers=K, stream=True)
        add('empty chat message is 400', r['status'] == 400, r['status'])
    safe('chat', chat)

    def notfound():
        r = http_call('GET', f'{base}/nope', headers=K)
        add('unknown route is 404', r['status'] == 404, r['status'])
    safe('404', notfound)
    return res


def check_side(name, d=None):
    url = state().get('deployed', {}).get(name, {}).get('url') or die(f'{name} is not deployed')
    res = checks(url)
    bad = [c for c in res if not c['ok']]
    for c in res:
        log(f"check {name}: {'ok  ' if c['ok'] else 'FAIL'} {c['check']}  {c['detail'][:140] if not c['ok'] else ''}")
    if d:
        save(os.path.join(d, f'checks-{name}.json'), res)
    log(f'check {name}: {len(res) - len(bad)}/{len(res)} passed')
    return res, bad


# ------------------------------------------------------------------ up: table, bucket, stand-in model
def setup():
    for t in ('node', 'npm'):
        which(t)
    if not FAKE:
        which(K6)
    os.makedirs(WORK, exist_ok=True)
    if not CLAUDE:
        install_cc()
    ver = version()
    k6v = sh([K6, 'version'], check=False).stdout.strip().splitlines()[:1] if (FAKE or shutil.which(K6)) else ['?']
    info = {'claude': ver, 'node': sh(['node', '--version']).stdout.strip(), 'k6': (k6v or ['?'])[0], 'at': utc(),
            'python': sys.version.split()[0]}
    log(f'setup: Claude Code {ver}, node {info["node"]}, {info["k6"]}, Python {info["python"]}, work folder {WORK}')
    arn = client('sts').get_caller_identity()['Arn']
    account()
    info['aws_user'] = arn.split('/')[-1]
    if info['aws_user'] != PROFILE:
        die(f'profile {PROFILE} signs in as {info["aws_user"]}')
    info['role'] = role_arn().split('/')[-1]
    info['quotas'] = quotas()
    log(f'setup: AWS user {info["aws_user"]}, role {info["role"]}, quotas {json.dumps(info["quotas"])}')
    cc = info['quotas'].get('classic_concurrency')
    if isinstance(cc, int) and cc < 10:
        die(f'classic Lambda concurrency in {REGION} is {cc}; the lanes are sized for 10')
    write_config(ver)
    if not FAKE:
        a = auth_status()
        if not a.get('loggedIn'):
            log('setup: sign in with your Claude Max account in the browser window that opens (this folder only)')
            subprocess.run([claude(), 'auth', 'login', '--claudeai'], env=claude_env(), cwd=WORK)
            a = auth_status()
        info['auth'] = a
        log(f'setup: sign-in {json.dumps(a)}')
        if not a.get('loggedIn'):
            die('not signed in')
        if any('api' in str(v).lower() and 'key' in str(v).lower() for v in a.values()):
            die('this sign-in uses an API key; the builds must use the Max plan')
    api_key()
    info['usage_at_setup'] = screen('/usage', 'setup')['bars']
    set_state('setup', info)
    log('setup: done')


def up():
    account()
    log(f'up: account <account>, region {REGION}, quotas {json.dumps(quotas())}')
    ensure_table()
    ensure_bucket()
    z, _ = package(os.path.join(HERE, 'model'), 'model')
    rec = deploy_web(MODELFN, z, {'API_KEY': api_key()}, max_conc=128, desc='week 38 stand-in model (kit code)')
    set_state('model_url', rec['url'])
    r = http_call('POST', f"{rec['url']}/v1/stream", {'prompt': 'hi'}, headers={'x-lwf38-key': api_key()}, stream=True,
                  timeout=30)
    log(f"up: model answers {r['status']}, {len(r.get('events', []))} events, first {r.get('t_first') or 0:.2f} s, "
        f"last {r.get('t_last') or 0:.2f} s")
    if r['status'] != 200 or len(r.get('events', [])) < 50:
        die('the stand-in model does not stream as it should')
    set_state('up', {'at': utc(), 'table': TABLE, 'bucket': state().get('bucket'), 'model': rec['url']})
    log('up: done. Next: bash w38.sh build')


# ------------------------------------------------------------------ build: Claude Code, deploy, check, fix
def recent_errors(group, since):
    out = []
    try:
        kw = {'logGroupName': group, 'startTime': int(since * 1000), 'limit': 200}
        for e in client('logs').filter_log_events(**kw).get('events', []):
            m = e.get('message', '')
            if '"type":"platform.invokeSummary"' in m or m.startswith(('START ', 'END ', 'REPORT ')):
                continue
            if re.search(r'error|Error|ERROR|Cannot|timed out|exception|Exception|failed|Failed', m):
                out.append(mask(m.strip())[:400])
    except Exception as e:  # noqa: BLE001
        out.append(f'(could not read {group}: {short_err(e)[:120]})')
    return out[-15:]


def snapshot(src, dest):
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(*SKIP, 'package-lock.json'))


def build_side(side):
    """side 'web' (B, from SPEC.md) or 'event' (A, a port of the finished web folder)."""
    sp = os.path.join(HERE, 'spec')
    folder = os.path.join(WORK, 'build', side)
    d0 = os.path.join(CAPTURES, 'build', side)
    st = state().get('build', {})
    if side == 'event' and not st.get('web', {}).get('passed'):
        die('build web first (its checks must pass before the port)')
    shutil.rmtree(folder, ignore_errors=True)
    if side == 'web':
        os.makedirs(folder)
        shutil.copy(os.path.join(sp, 'SPEC.md'), folder)
    else:
        shutil.copytree(os.path.join(WORK, 'build', 'web'), folder, ignore=shutil.ignore_patterns('node_modules', '.claude'))
    if os.path.isdir(d0):
        shutil.move(d0, f'{d0}-set-aside-{time.strftime("%Y%m%dT%H%M%S")}')
    trust(folder)
    names = (WEB, WEBQ) if side == 'web' else (EVENT, EVENTQ)
    group = web_group(names[0]) if side == 'web' else event_group(names[0])
    label = 'the Web Function lwf38-web (side B)' if side == 'web' else 'the classic Lambda function lwf38-event behind ' \
        'its Function URL (side A)'
    prompt = open(os.path.join(sp, f'PROMPT-{side}.md')).read().strip()
    sid = str(uuid.uuid4())
    rec = {'side': side, 'rounds': [], 'session': sid, 'folder': folder}
    for rnd in range(1, MAX_ROUNDS + 1):
        usage_check(f'build-{side}-{rnd}')
        d = os.path.join(d0, f'round-{rnd}')
        log(f'build {side}: Claude Code round {rnd} ({"new session" if rnd == 1 else "same session"}), cap {CAP_S // 60} min')
        r = run_claude(prompt, sid, rnd > 1, d, folder)
        sid = r['session']
        log(f"build {side}: round {rnd} ended in {r['wall_s'] / 60:.1f} min, {r['result'].get('num_turns')} turns, "
            f"list price ${r['result'].get('total_cost_usd') or 0:.2f} (Max plan, not billed): "
            f"{str(r['result'].get('result') or '')[:200]}")
        if r['usage_limit']:
            die('Claude Code hit a usage limit; run build again after it resets')
        snapshot(folder, os.path.join(d, 'code'))
        t_dep = time.time()
        try:
            z, sha = package(folder, side)
            if side == 'web':
                deploy_web(WEB, z, web_env(), desc=f'Claude build (web) round {rnd}')
            else:
                deploy_event(EVENT, z, web_env(), desc=f'Claude build (event port) round {rnd}')
            time.sleep(3)
            res, bad = check_side(names[0], d)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            res, bad = [], [{'check': 'deploy', 'ok': False, 'detail': short_err(e)}]
            log(f'build {side}: deploy failed: {short_err(e)}')
            sha = None
        rec['rounds'].append({'round': rnd, 'wall_s': r['wall_s'], 'turns': r['result'].get('num_turns'),
                              'list_usd': r['result'].get('total_cost_usd'), 'usage': r['result'].get('usage'),
                              'passed': not bad, 'failed': [b['check'] for b in bad], 'zip_sha256': sha,
                              'checks': f'{len(res) - len(bad)}/{len(res)}'})
        if not bad:
            break
        errs = recent_errors(group, t_dep)
        fails = '\n'.join(f"- {b['check']}: {b['detail']}" for b in bad)
        if errs:
            fails += '\n\nRecent error lines from its CloudWatch log:\n' + '\n'.join(f'  {x}' for x in errs)
        prompt = open(os.path.join(sp, 'PROMPT-fix.md')).read().strip().replace('{side}', label).replace('{failures}', fails)
        save(os.path.join(d, 'fix-prompt.md'), prompt)
    rec['passed'] = rec['rounds'][-1]['passed']
    st = state().get('build', {})
    st[side] = rec
    set_state('build', st)
    save(os.path.join(d0, 'build.json'), rec)
    if not rec['passed']:
        die(f'{side}: checks still fail after {MAX_ROUNDS} rounds; see {os.path.relpath(d0, HERE)}')
    z, _ = package(folder, side)
    if side == 'web':
        deploy_web(WEBQ, z, web_env(), desc='quiet-hour copy of the web build')
    else:
        deploy_event(EVENTQ, z, web_env(), desc='quiet-hour copy of the event port')
    res = checks(state()['deployed'][names[1]]['url'], quick=True)
    log(f"build {side}: quiet copy {names[1]} health {'ok' if all(c['ok'] for c in res) else 'FAILED'}")
    snapshot(folder, os.path.join(d0, 'final'))


def diff_builds():
    """How much Claude changed to make the web build run as a classic function (final code of each side)."""
    root = os.path.join(CAPTURES, 'build')
    if not (os.path.isdir(os.path.join(root, 'web', 'final')) and os.path.isdir(os.path.join(root, 'event', 'final'))):
        return None
    p = subprocess.run(['diff', '-ruN', '-x', 'node_modules', '-x', 'package-lock.json', 'web/final', 'event/final'],
                       cwd=root, capture_output=True, text=True)
    patch = p.stdout
    save(os.path.join(root, 'diff.patch'), patch)
    files = [f for f in re.findall(r'^diff .* \S+ event/final/(\S+)$', patch, re.M)]
    plus = sum(1 for ln in patch.splitlines() if ln.startswith('+') and not ln.startswith('+++'))
    minus = sum(1 for ln in patch.splitlines() if ln.startswith('-') and not ln.startswith('---'))
    out = {'files': files, 'added': plus, 'removed': minus}
    save(os.path.join(root, 'diff.json'), out)
    log(f"build: the port changed {len(files)} files ({', '.join(files)}), +{plus} -{minus} lines (captures/build/diff.patch)")
    return out


def build(which_sides):
    for side in which_sides:
        build_side(side)
    diff_builds()
    log('build: done. Next: bash w38.sh probe')


def deploy_only(what):
    if what == 'model':
        z, _ = package(os.path.join(HERE, 'model'), 'model')
        set_state('model_url', deploy_web(MODELFN, z, {'API_KEY': api_key()}, max_conc=128,
                                          desc='week 38 stand-in model (kit code)')['url'])
        return
    folder = os.path.join(WORK, 'build', what)
    if not os.path.isdir(folder):
        die(f'no build folder {folder}')
    z, _ = package(folder, what)
    if what == 'web':
        deploy_web(WEB, z, web_env(), desc='redeploy (no Claude)')
        deploy_web(WEBQ, z, web_env(), desc='redeploy quiet copy')
    else:
        deploy_event(EVENT, z, web_env(), desc='redeploy (no Claude)')
        deploy_event(EVENTQ, z, web_env(), desc='redeploy quiet copy')


# ------------------------------------------------------------------ traffic
def k6_proc(lane, target, per_min, minutes, out_dir, side):
    os.makedirs(out_dir, exist_ok=True)
    summ = os.path.join(out_dir, f'k6-{side}.json')
    args = [K6, 'run', '--quiet', '--no-usage-report',
            '-e', f'LANE={lane}', '-e', f'TARGET={target}', '-e', f'KEY={api_key()}', '-e', f'PER_MIN={per_min}',
            '-e', f'DURATION={int(round(minutes * 60))}s', '-e', f'SUMMARY={summ}', '-e', f'QUIET_MIN={QUIET_EVERY_MIN:g}',
            os.path.join(HERE, 'load', 'lane.js')]
    out = open(os.path.join(out_dir, f'k6-{side}.txt'), 'w')
    return subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, env=base_env(), cwd=out_dir), out


def k6_preflight():
    """k6 reads lane.js's options without sending anything: a broken script stops here, not after 2.5 hours."""
    for lane in list(LANES) + ['quiet']:
        args = [K6, 'inspect', '--execution-requirements', '-e', f'LANE={lane}', '-e', 'TARGET=https://example.invalid',
                '-e', f'PER_MIN={LANES.get(lane, 1)}', '-e', f'DURATION={int(RUN_MIN * 60)}s', '-e',
                f'QUIET_MIN={QUIET_EVERY_MIN:g}', os.path.join(HERE, 'load', 'lane.js')]
        p = sh(args, check=False, env=base_env(), timeout=60)
        out = (p.stdout + p.stderr).strip()
        if p.returncode != 0 and not re.search(r'unknown (flag|command)', out, re.I):
            die(f'k6 cannot read load/lane.js for lane {lane}: {out[-500:]}')
    log('k6: lane.js options read fine for every lane')


def k6_check(d, procs):
    for (p, _f), side in zip(procs, ('A', 'B')):
        summ = os.path.join(d, f'k6-{side}.json')
        if p.returncode not in (0, 99) or not os.path.exists(summ):
            tail = open(os.path.join(d, f'k6-{side}.txt'), errors='replace').read()[-600:]
            die(f'k6 for side {side} ended with {p.returncode} and no summary: {tail}')


def k6_numbers(path):
    d = load(path, {}) or {}
    m = d.get('metrics', {})

    def v(k, f):
        x = ((m.get(k) or {}).get('values') or {}).get(f)
        return round(x, 4 if f in ('rate',) else 1) if isinstance(x, float) else x
    return {'requests': v('http_reqs', 'count'), 'rate_s': v('http_reqs', 'rate'),
            'ok': v('status_2xx', 'count') or 0, 'throttled_429': v('status_429', 'count') or 0,
            'errors_5xx': v('status_5xx', 'count') or 0, 'other_4xx': v('status_4xx_other', 'count') or 0,
            'no_response': v('status_0', 'count') or 0,
            'p50_ms': v('http_req_duration', 'med'), 'p95_ms': v('http_req_duration', 'p(95)'),
            'avg_ms': v('http_req_duration', 'avg'), 'max_ms': v('http_req_duration', 'max'),
            'ttfb_p50_ms': v('http_req_waiting', 'med'), 'ttfb_p95_ms': v('http_req_waiting', 'p(95)'),
            'checks_pass': v('checks', 'rate'), 'dropped': v('dropped_iterations', 'count') or 0,
            'chat_tokens_avg': v('chat_tokens', 'avg')}


def web_events(name, t0, t1):
    """Every platform line of a Web Function's log group between t0 and t1 (epoch s), parsed."""
    logs = client('logs')
    out, token = [], None
    while True:
        kw = {'logGroupName': web_group(name), 'startTime': int(t0 * 1000), 'endTime': int(t1 * 1000), 'limit': 10000}
        if token:
            kw['nextToken'] = token
        try:
            r = logs.filter_log_events(**kw)
        except Exception as e:  # noqa: BLE001
            if code(e) == 'ResourceNotFoundException':
                return []
            raise
        for e in r.get('events', []):
            m = e.get('message', '')
            if not m.startswith('{'):
                continue
            try:
                j = json.loads(m)
            except ValueError:
                continue
            if str(j.get('type', '')).startswith('platform.'):
                out.append({'ts': e['timestamp'] / 1000, 'type': j['type'][9:], 'rec': j.get('record') or {}})
        token = r.get('nextToken')
        if not token:
            break
    return out


def spun_down(name, t0, now=None):
    """Environments seen since t0 that have not reported their spin-down yet and still wrote a line in the last
    ALIVE_S seconds (each one writes invokeSummary every minute, idle too): (still up, seen)."""
    now = now or time.time()
    ev = web_events(name, t0 - 90, now + 5)
    seen, gone, last = set(), set(), {}
    for e in ev:
        iid = e['rec'].get('instanceId')
        if not iid:
            continue
        seen.add(iid)
        last[iid] = max(last.get(iid, 0), e['ts'])
        if e['type'] in ('invokeReport', 'spinDownStart', 'spinDownReport'):
            gone.add(iid)
    up = [i for i in seen - gone if now - last[i] < ALIVE_S]
    return sorted(up), len(seen)


def wait_tail(name, t0, t1):
    """After traffic stops, B's environments stay up (and bill memory) until they spin down: wait for that."""
    sleep_until(t1 + TAIL_MIN_S)
    while True:
        left, n = spun_down(name, t0)
        if not left or time.time() > t1 + TAIL_MAX_S:
            if left:
                log(f'tail {name}: {len(left)} of {n} environments still up after {TAIL_MAX_S / 60:.0f} min; going on')
            return time.time(), len(left)
        time.sleep(20)


EV_RE = {'Duration': re.compile(r'(?<!Billed )(?<!Init )(?<!Restore )Duration: ([\d.]+)'),
         'Billed Duration': re.compile(r'Billed Duration: ([\d.]+)'), 'Memory Size': re.compile(r'Memory Size: ([\d.]+)'),
         'Max Memory Used': re.compile(r'Max Memory Used: ([\d.]+)'), 'Init Duration': re.compile(r'Init Duration: ([\d.]+)')}


def parse_report(m):
    row = {}
    for k, rx in EV_RE.items():
        x = rx.search(m)
        if x:
            row[k] = float(x.group(1))
    return row


def meter_event(name, t0, t1, tend=None):
    logs = client('logs')
    rows, token = [], None
    while True:
        kw = {'logGroupName': event_group(name), 'startTime': int((t0 - 1) * 1000), 'endTime': int(min(t1 + 60, tend or t1 + 60) * 1000),
              'filterPattern': '"REPORT RequestId"', 'limit': 10000}
        if token:
            kw['nextToken'] = token
        try:
            r = logs.filter_log_events(**kw)
        except Exception as e:  # noqa: BLE001
            if code(e) == 'ResourceNotFoundException':
                break
            raise
        for e in r.get('events', []):
            row = parse_report(e.get('message', ''))
            if 'Billed Duration' in row:
                row['ts'] = e['timestamp'] / 1000
                rows.append(row)
        token = r.get('nextToken')
        if not token:
            break
    n = len(rows)
    billed = sum(r['Billed Duration'] for r in rows)
    mem = max([r.get('Memory Size', EVENT_MB) for r in rows] or [EVENT_MB])
    gb_s = billed / 1000 * mem / 1024
    durs = sorted(r.get('Duration', 0) for r in rows)
    colds = [r['Init Duration'] for r in rows if 'Init Duration' in r]
    cost = n * PRICE['event_req'] + gb_s * PRICE['event_gb_s']
    out = {'function': name, 'requests': n, 'billed_ms': round(billed), 'memory_mb': mem, 'gb_s': round(gb_s, 3),
           'cold_starts': len(colds), 'init_ms_avg': round(statistics.mean(colds), 1) if colds else None,
           'duration_ms_p50': round(durs[n // 2], 1) if n else None,
           'duration_ms_p95': round(durs[min(n - 1, int(n * 0.95))], 1) if n else None,
           'billed_ms_avg': round(billed / n, 1) if n else None,
           'max_memory_used_mb': max([r.get('Max Memory Used', 0) for r in rows] or [0]),
           'cost_usd': round(cost, 6), 'cost_per_1k': round(cost / n * 1000, 6) if n else None,
           'cost_requests_usd': round(n * PRICE['event_req'], 6), 'cost_duration_usd': round(gb_s * PRICE['event_gb_s'], 6)}
    out['peak_concurrency'], out['throttles'] = cw_peak(name, t0, t1)
    return out


def cw_peak(name, t0, t1):
    try:
        cw = client('cloudwatch')
        r = cw.get_metric_data(StartTime=datetime.fromtimestamp(t0 - 60, timezone.utc),
                               EndTime=datetime.fromtimestamp(t1 + 120, timezone.utc), MetricDataQueries=[
            {'Id': 'c', 'MetricStat': {'Metric': {'Namespace': 'AWS/Lambda', 'MetricName': 'ConcurrentExecutions',
                                                  'Dimensions': [{'Name': 'FunctionName', 'Value': name}]},
                                       'Period': 60, 'Stat': 'Maximum'}},
            {'Id': 't', 'MetricStat': {'Metric': {'Namespace': 'AWS/Lambda', 'MetricName': 'Throttles',
                                                  'Dimensions': [{'Name': 'FunctionName', 'Value': name}]},
                                       'Period': 60, 'Stat': 'Sum'}}])
        v = {x['Id']: x.get('Values') or [] for x in r.get('MetricDataResults', [])}
        return (max(v.get('c') or [0]), sum(v.get('t') or [0]))
    except Exception as e:  # noqa: BLE001
        return (None, f'metrics not read: {short_err(e)[:80]}')


def meter_web(name, t0, t1, tend=None):
    tend = tend or t1
    ev = web_events(name, t0 - 90, tend + LOG_DELAY_S + 60)
    envs = {}
    for e in ev:
        iid = e['rec'].get('instanceId')
        if not iid:
            continue
        x = envs.setdefault(iid, {'first': e['ts'], 'last': e['ts'], 'summaries': []})
        x['first'], x['last'] = min(x['first'], e['ts']), max(x['last'], e['ts'])
        mt = e['rec'].get('metrics') or {}
        if e['type'] == 'initStart':
            x['init_start'] = e['ts']
        elif e['type'] == 'initReport':
            x['init_cpu_ms'], x['init_ms'] = mt.get('totalCpuTimeMs', 0), mt.get('totalDurationMs', 0)
            x['mem'] = max(x.get('mem', 0), mt.get('maxMemoryUsageMb', 0))
        elif e['type'] == 'invokeSummary':
            x['summaries'].append({'ts': e['ts'], 'requests': mt.get('requests', 0), 'conc': mt.get('concurrentRequests', 0),
                                   'cpu_ms': mt.get('cpuTimeMs', 0), 'mem': mt.get('maxMemoryUsageMb', 0)})
            x['mem'] = max(x.get('mem', 0), mt.get('maxMemoryUsageMb', 0))
        elif e['type'] == 'invokeReport':
            x['report'] = {'cpu_ms': mt.get('totalCpuTimeMs', 0), 'life_ms': mt.get('totalDurationMs', 0),
                           'requests': mt.get('totalRequests', 0), 'conc': mt.get('concurrentRequests', 0)}
            x['mem'] = max(x.get('mem', 0), mt.get('maxMemoryUsageMb', 0))
        elif e['type'] == 'spinDownReport':
            x['spin_end'], x['spin_cpu_ms'] = e['ts'], mt.get('totalCpuTimeMs', 0)
    rows = []
    for iid, x in envs.items():
        start = x.get('init_start', x['first'])
        if x['last'] < t0 - 5 or start > t1 + 5:  # an earlier run's environment, or the next run's
            continue
        end = x.get('spin_end') or x['last']
        life = max(0.0, end - start)
        inv_cpu = (x.get('report') or {}).get('cpu_ms') if x.get('report') else sum(s['cpu_ms'] for s in x['summaries'])
        cpu_ms = (x.get('init_cpu_ms') or 0) + (inv_cpu or 0) + (x.get('spin_cpu_ms') or 0)
        req = (x.get('report') or {}).get('requests') if x.get('report') else sum(s['requests'] for s in x['summaries'])
        peak = max([s['conc'] for s in x['summaries']] + [(x.get('report') or {}).get('conc', 0)])
        mem = x.get('mem') or 0
        in_win = max(0.0, min(end, t1) - max(start, t0))
        rows.append({'env': iid[:8], 'start': utc(start), 'end': utc(end), 'life_s': round(life, 1),
                     'in_traffic_s': round(in_win, 1), 'tail_s': round(max(0.0, end - max(start, t1)), 1),
                     'spun_down': bool(x.get('spin_end')), 'requests': req or 0, 'peak_concurrent': peak,
                     'cpu_ms': round(cpu_ms, 1), 'init_cpu_ms': x.get('init_cpu_ms'), 'mem_mb': mem,
                     'minutes': [{'t': utc(s['ts']), 'requests': s['requests'], 'conc': s['conc'], 'cpu_ms': s['cpu_ms'],
                                  'mem': s['mem']} for s in x['summaries']]})
    n = sum(r['requests'] for r in rows)
    cpu_s = sum(r['cpu_ms'] for r in rows) / 1000
    gb_s = sum(r['life_s'] * r['mem_mb'] / 1024 for r in rows)
    gb_s_traffic = sum(r['in_traffic_s'] * r['mem_mb'] / 1024 for r in rows)
    gb_s_2gb = sum(r['life_s'] * WEB_ENV_GB for r in rows)

    def cost(g):
        return n * PRICE['web_req'] + cpu_s * PRICE['web_cpu_s'] + g * PRICE['web_gb_s']
    c, c2, cs = cost(gb_s), cost(gb_s_2gb), cost(gb_s_traffic)
    peaks = sorted(r['peak_concurrent'] for r in rows)
    return {'function': name, 'requests': n, 'environments': len(rows), 'still_up': sum(1 for r in rows if not r['spun_down']),
            'peak_concurrent_max': peaks[-1] if peaks else 0, 'peak_concurrent_median': peaks[len(peaks) // 2] if peaks else 0,
            'cpu_s': round(cpu_s, 3), 'gb_s': round(gb_s, 3), 'gb_s_in_traffic': round(gb_s_traffic, 3),
            'gb_s_if_2gb': round(gb_s_2gb, 3), 'mem_mb_max': max([r['mem_mb'] for r in rows] or [0]),
            'cost_usd': round(c, 6), 'cost_per_1k': round(c / n * 1000, 6) if n else None,
            'cost_requests_usd': round(n * PRICE['web_req'], 6), 'cost_cpu_usd': round(cpu_s * PRICE['web_cpu_s'], 6),
            'cost_memory_usd': round(gb_s * PRICE['web_gb_s'], 6),
            'cost_usd_if_2gb': round(c2, 6), 'cost_per_1k_if_2gb': round(c2 / n * 1000, 6) if n else None,
            'cost_usd_traffic_only': round(cs, 6), 'cost_per_1k_traffic_only': round(cs / n * 1000, 6) if n else None,
            'cpu_share_of_request_time': None, 'envs': rows}


# ------------------------------------------------------------------ probe and runs
def lane_rates():
    return {**LANES, **(state().get('lane_rates') or {})}


def need_deployed(*names):
    dep = state().get('deployed', {})
    miss = [n for n in names if n not in dep]
    if miss:
        die(f'not deployed yet: {", ".join(miss)} (run build first)')
    return dep


def spent(kind=None):
    """Metered list-price cost so far (B at the 2 GB upper bound, the stand-in model included)."""
    tot = 0.0
    for k in ([kind] if kind else ['probe', 'runs']):
        for p in glob.glob(os.path.join(CAPTURES, k, '*', 'run.json')):
            if '-set-aside-' in p:
                continue
            r = load(p, {}) or {}
            for side in ('A', 'B', 'model'):
                m = (r.get(side) or {}).get('meter') or {}
                tot += m.get('cost_usd_if_2gb') or m.get('cost_usd') or 0
    return tot


def warm_clients():
    for n in ('logs', 'cloudwatch', 'lambda', 'lambda-web', 's3', 'dynamodb', 'sts'):
        client(n)


def meter_run(r):
    """Fill A/B/model meters of a run record from the logs (again)."""
    t0, t1, tend = r['t0'], r['t1'], r.get('tend') or r['t1']
    a, b = (EVENTQ, WEBQ) if r['lane'] == 'quiet' else (EVENT, WEB)
    r['A']['meter'] = meter_event(a, t0, t1, tend)
    r['B']['meter'] = meter_web(b, t0, t1, tend)
    if r['lane'] == 'chat':
        r['model'] = {'meter': meter_web(MODELFN, t0, t1, tend)}
    for s in ('A', 'B'):
        k, m = r[s].get('k6') or {}, r[s]['meter']
        m['k6_vs_logs'] = None if not k.get('requests') else round(m['requests'] / k['requests'], 3)
    r['metered_at'] = utc()
    return r


def say_run(r):
    a, b = r['A'], r['B']
    am, bm = a.get('meter') or {}, b.get('meter') or {}
    ak, bk = a.get('k6') or {}, b.get('k6') or {}

    def c(x):
        return f'${x:.4f}' if isinstance(x, (int, float)) else '?'
    log(f"{r['id']}: A {ak.get('requests')} req (429 {ak.get('throttled_429')}, 5xx {ak.get('errors_5xx')}), "
        f"median {ak.get('p50_ms') or 0:.0f} ms, {c(am.get('cost_per_1k'))}/1k, {am.get('cold_starts')} cold starts, "
        f"peak {am.get('peak_concurrency')} | B {bk.get('requests')} req (429 {bk.get('throttled_429')}, "
        f"5xx {bk.get('errors_5xx')}), median {bk.get('p50_ms') or 0:.0f} ms, {c(bm.get('cost_per_1k'))}/1k "
        f"({c(bm.get('cost_per_1k_if_2gb'))} at 2 GB), {bm.get('environments')} envs, tail "
        f"{(r.get('tend', r['t1']) - r['t1']) / 60:.1f} min")


def one_run(kind, lane, rep, minutes, again=False, per_min=None):
    rid = f'{lane}-{rep}'
    d = os.path.join(CAPTURES, kind, rid)
    old = load(os.path.join(d, 'run.json'))
    if old and old.get('B', {}).get('meter') and not again:
        log(f'{kind} {rid}: done before ({old.get("t0_utc")}); skipped (--again to redo)')
        return old
    if spent() > CAP_USD:
        die(f'metered cost so far ${spent():.2f} is over the ${CAP_USD:.0f} cap')
    if os.path.isdir(d):
        shutil.move(d, f'{d}-set-aside-{time.strftime("%Y%m%dT%H%M%S")}')
    dep = need_deployed(EVENT, WEB)
    per_min = per_min or lane_rates()[lane]
    left, _ = spun_down(WEB, time.time() - 900)
    if left:
        log(f'{kind} {rid}: {len(left)} B environments are still up from before; waiting for them to spin down')
        wait_tail(WEB, time.time() - 900, time.time() - TAIL_MIN_S + 60)
    log(f'{kind} {rid}: {lane} at {per_min}/min for {minutes:g} min on A and B at once')
    t0 = time.time()
    procs = [k6_proc(lane, dep[EVENT]['url'], per_min, minutes, d, 'A'),
             k6_proc(lane, dep[WEB]['url'], per_min, minutes, d, 'B')]
    for p, f in procs:
        p.wait()
        f.close()
    t1 = time.time()
    k6_check(d, procs)
    r = {'id': rid, 'kind': kind, 'lane': lane, 'rep': rep, 'per_min': per_min, 'minutes': minutes, 't0': t0, 't1': t1,
         't0_utc': utc(t0), 't1_utc': utc(t1), 'A': {'function': EVENT, 'k6': k6_numbers(os.path.join(d, 'k6-A.json'))},
         'B': {'function': WEB, 'k6': k6_numbers(os.path.join(d, 'k6-B.json'))}}
    save(os.path.join(d, 'run.json'), r)
    log(f'{kind} {rid}: traffic done; waiting for B to spin down (at least {TAIL_MIN_S / 60:.1f} min)')
    tend, still = wait_tail(WEB, t0, t1)
    r.update(tend=tend, tend_utc=utc(tend), b_still_up=still)
    meter_run(r)
    save(os.path.join(d, 'run.json'), r)
    say_run(r)
    return r


def quiet_hour(again=False):
    d = os.path.join(CAPTURES, 'runs', 'quiet-1')
    old = load(os.path.join(d, 'run.json'))
    if old and old.get('B', {}).get('meter') and not again:
        log('quiet hour: done before; skipped')
        return
    dep = need_deployed(EVENTQ, WEBQ)
    log(f'quiet hour: one request every {QUIET_EVERY_MIN:g} min for {QUIET_MIN:g} min to {EVENTQ} and {WEBQ}')
    t0 = time.time()
    procs = [k6_proc('quiet', dep[EVENTQ]['url'], 0, QUIET_MIN, d, 'A'), k6_proc('quiet', dep[WEBQ]['url'], 0, QUIET_MIN, d, 'B')]
    for p, f in procs:
        p.wait()
        f.close()
    t1 = time.time()
    for (p, _f), side in zip(procs, ('A', 'B')):
        if p.returncode not in (0, 99):
            log(f'quiet hour: k6 for side {side} ended with {p.returncode}')
    r = {'id': 'quiet-1', 'kind': 'runs', 'lane': 'quiet', 'rep': 1, 'per_min': round(1 / QUIET_EVERY_MIN, 4),
         'minutes': QUIET_MIN, 't0': t0, 't1': t1, 't0_utc': utc(t0), 't1_utc': utc(t1),
         'A': {'function': EVENTQ, 'k6': k6_numbers(os.path.join(d, 'k6-A.json'))},
         'B': {'function': WEBQ, 'k6': k6_numbers(os.path.join(d, 'k6-B.json'))}}
    save(os.path.join(d, 'run.json'), r)
    tend, still = wait_tail(WEBQ, t0, t1)
    r.update(tend=tend, tend_utc=utc(tend), b_still_up=still)
    meter_run(r)
    save(os.path.join(d, 'run.json'), r)
    say_run(r)


def probe():
    need_deployed(EVENT, WEB, MODELFN)
    warm_clients()
    k6_preflight()
    out = {}
    set_state('lane_rates', {})
    for lane in LANES:
        out[lane] = one_run('probe', lane, 1, PROBE_MIN, again=True, per_min=LANES[lane])
    # size the lanes under the classic concurrency quota (10 here): rate x p95 duration must stay at 8 or less
    q = (state().get('setup') or {}).get('quotas', {}).get('classic_concurrency') or 10
    room = max(1, q - 2)
    rates = {}
    for lane, r in out.items():
        m = r['A']['meter']
        p95 = (m.get('duration_ms_p95') or 0) / 1000
        conc = LANES[lane] / 60 * p95
        peak = m.get('peak_concurrency')
        log(f'probe {lane}: A p95 {p95:.2f} s x {LANES[lane] / 60:.1f}/s = {conc:.1f} concurrent (peak seen {peak}, '
            f'quota {q})')
        if conc > room or (r['A']['k6'].get('throttled_429') or 0) > 0:
            new = max(10, int(room / max(p95, 0.05) * 60 // 10 * 10))
            if new < LANES[lane]:
                rates[lane] = new
                log(f'probe {lane}: rate {LANES[lane]}/min -> {new}/min for the runs, so A is not throttled')
    set_state('lane_rates', rates)
    summary('probe')
    low = {k: v for k, v in rates.items() if v < LANES[k] * MIN_RATE_SHARE}
    if low:
        die(f'probe: {", ".join(low)} would have to run far below the planned rate ({low}); something is slow on A. '
            f'Tell the thread before the runs (captures/probe/SUMMARY.md).')
    log(f'probe: done (metered ${spent("probe"):.3f} at list price). Next: bash w38.sh runs')


def runs(again=False, lanes=None):
    need_deployed(EVENT, WEB, EVENTQ, WEBQ, MODELFN)
    warm_clients()
    k6_preflight()
    lanes = lanes or list(LANES)
    q = None
    if 'quiet' not in (state().get('skip') or []) and set(lanes) == set(LANES):
        q = threading.Thread(target=quiet_hour, kwargs={'again': again}, daemon=True)
        q.start()
    t = time.time()
    for lane in lanes:
        for rep in range(1, REPEAT + 1):
            one_run('runs', lane, rep, RUN_MIN, again=again)
    if q:
        log('runs: waiting for the quiet hour to finish')
        q.join()
    summary('runs')
    log(f'runs: done in {(time.time() - t) / 60:.0f} min (metered ${spent("runs"):.3f} at list price). '
        f'Next: bash w38.sh down --yes (the logs stay for meter); tomorrow: bash w38.sh bill')


def remeter(kind):
    warm_clients()
    for p in sorted(glob.glob(os.path.join(CAPTURES, kind, '*', 'run.json'))):
        if '-set-aside-' in p:
            continue
        r = load(p)
        if not r or 't1' not in r:
            continue
        meter_run(r)
        save(p, r)
        say_run(r)
    summary(kind)


# ------------------------------------------------------------------ summary
def med(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(statistics.median(xs), 6) if xs else None


def summary(kind='runs'):
    rows = []
    for p in sorted(glob.glob(os.path.join(CAPTURES, kind, '*', 'run.json'))):
        if '-set-aside-' in p:
            continue
        r = load(p, {}) or {}
        if (r.get('B') or {}).get('meter'):
            rows.append(r)
    if not rows:
        log(f'summary {kind}: no metered runs yet')
        return None
    lanes = {}
    order = list(LANES) + ['quiet']
    for r in sorted(rows, key=lambda x: (order.index(x['lane']) if x['lane'] in order else 9, x['rep'])):
        lanes.setdefault(r['lane'], []).append(r)
    out = {'kind': kind, 'at': utc(), 'region': REGION, 'prices': PRICE, 'lanes': {}}
    for lane, rs in lanes.items():
        def A(k, src='meter'):
            return med([(x['A'].get(src) or {}).get(k) for x in rs])

        def B(k, src='meter'):
            return med([(x['B'].get(src) or {}).get(k) for x in rs])
        L = {'runs': len(rs), 'rate_per_min': rs[0]['per_min'], 'minutes': rs[0]['minutes'],
             'A': {'requests': A('requests'), 'cost_per_1k': A('cost_per_1k'), 'cost_usd': A('cost_usd'),
                   'billed_ms_avg': A('billed_ms_avg'), 'duration_ms_p50': A('duration_ms_p50'),
                   'cold_starts': A('cold_starts'), 'peak_concurrency': A('peak_concurrency'),
                   'max_memory_used_mb': A('max_memory_used_mb'), 'p50_ms': A('p50_ms', 'k6'), 'p95_ms': A('p95_ms', 'k6'),
                   'ttfb_p50_ms': A('ttfb_p50_ms', 'k6'), 'errors_5xx': A('errors_5xx', 'k6'),
                   'throttled_429': A('throttled_429', 'k6'), 'checks_pass': A('checks_pass', 'k6')},
             'B': {'requests': B('requests'), 'cost_per_1k': B('cost_per_1k'), 'cost_usd': B('cost_usd'),
                   'cost_per_1k_if_2gb': B('cost_per_1k_if_2gb'), 'cost_per_1k_traffic_only': B('cost_per_1k_traffic_only'),
                   'cost_cpu_usd': B('cost_cpu_usd'), 'cost_memory_usd': B('cost_memory_usd'),
                   'cost_requests_usd': B('cost_requests_usd'), 'environments': B('environments'),
                   'peak_concurrent_max': B('peak_concurrent_max'), 'cpu_s': B('cpu_s'), 'gb_s': B('gb_s'),
                   'gb_s_in_traffic': B('gb_s_in_traffic'), 'mem_mb_max': B('mem_mb_max'),
                   'p50_ms': B('p50_ms', 'k6'), 'p95_ms': B('p95_ms', 'k6'), 'ttfb_p50_ms': B('ttfb_p50_ms', 'k6'),
                   'errors_5xx': B('errors_5xx', 'k6'), 'throttled_429': B('throttled_429', 'k6'),
                   'checks_pass': B('checks_pass', 'k6')}}
        b = L['B']
        if b['requests']:
            b['cpu_ms_per_request'] = round(b['cpu_s'] * 1000 / b['requests'], 2) if b['cpu_s'] is not None else None
            tot = (b['cost_cpu_usd'] or 0) + (b['cost_memory_usd'] or 0) + (b['cost_requests_usd'] or 0)
            if tot:
                b['share'] = {k: round((b[f'cost_{k}_usd'] or 0) / tot, 3) for k in ('cpu', 'memory', 'requests')}
            if b['gb_s']:
                b['memory_in_tail_share'] = round(1 - (b['gb_s_in_traffic'] or 0) / b['gb_s'], 3)
        if L['A']['cost_per_1k'] and b['cost_per_1k']:
            L['b_over_a'] = round(b['cost_per_1k'] / L['A']['cost_per_1k'], 3)
            L['b_over_a_if_2gb'] = round(b['cost_per_1k_if_2gb'] / L['A']['cost_per_1k'], 3) if b['cost_per_1k_if_2gb'] else None
            L['cheaper'] = 'B (Web)' if L['b_over_a'] < 1 else 'A (classic)'
        if lane in AWS_MATHS:
            m = AWS_MATHS[lane]
            L['aws_maths'] = {'example': m['example'], 'web_per_1k': round(m['web'], 6), 'event_per_1k': round(m['event'], 6),
                              'web_over_event': round(m['web'] / m['event'], 3)}
        if lane == 'chat':
            L['model_cost_usd'] = med([(x.get('model') or {}).get('meter', {}).get('cost_usd') for x in rs])
        L['per_run'] = [{'id': x['id'], 'A_per_1k': x['A']['meter'].get('cost_per_1k'),
                         'B_per_1k': x['B']['meter'].get('cost_per_1k'), 'B_envs': x['B']['meter'].get('environments'),
                         'A_429': (x['A'].get('k6') or {}).get('throttled_429'), 'start': x.get('t0_utc')} for x in rs]
        out['lanes'][lane] = L
    out['metered_total_usd'] = round(spent(kind), 4)
    save(os.path.join(CAPTURES, kind, 'summary.json'), out)
    save(os.path.join(CAPTURES, kind, 'SUMMARY.md'), summary_md(out))
    log(f'summary {kind}: captures/{kind}/SUMMARY.md')
    return out


def summary_md(s):
    def c(x, n=4):
        return f'${x:.{n}f}' if isinstance(x, (int, float)) else '-'

    def ms(x):
        return f'{x:,.0f} ms' if isinstance(x, (int, float)) else '-'

    def n(x):
        return f'{x:,.0f}' if isinstance(x, (int, float)) and float(x).is_integer() else (f'{x:,.1f}' if isinstance(x, float) else
                                                                                            ('-' if x is None else str(x)))
    out = [f"# Week 38 {s['kind']}: classic Lambda (A) vs Lambda Web Function (B)", '',
           f"{s['at']} · {s['region']} · Arm · list prices, no free tier · medians across runs · "
           f"metered total ${s['metered_total_usd']:.3f}", '']
    for lane, L in s['lanes'].items():
        a, b = L['A'], L['B']
        rate = f"one request every {1 / L['rate_per_min']:.0f} min" if lane == 'quiet' else f"{L['rate_per_min']}/min"
        out += [f"## {lane} ({L['runs']} run{'s' if L['runs'] != 1 else ''}, {rate} for {L['minutes']:g} min)", '',
                '| | AWS\'s maths | A classic (measured) | B Web (measured) |', '|---|---|---|---|']
        m = L.get('aws_maths') or {}
        out.append(f"| per 1,000 requests | {c(m.get('event_per_1k'))} vs {c(m.get('web_per_1k'))} | "
                   f"{c(a['cost_per_1k'])} | {c(b['cost_per_1k'])} ({c(b.get('cost_per_1k_if_2gb'))} if 2 GB) |")
        out.append(f"| median / p95 time | | {ms(a['p50_ms'])} / {ms(a['p95_ms'])} | {ms(b['p50_ms'])} / {ms(b['p95_ms'])} |")
        out.append(f"| requests (logs) | | {n(a['requests'])} | {n(b['requests'])} |")
        out.append(f"| errors 5xx / 429 | | {n(a['errors_5xx'])} / {n(a['throttled_429'])} | {n(b['errors_5xx'])} / "
                   f"{n(b['throttled_429'])} |")
        out.append(f"| shape | | billed {ms(a['billed_ms_avg'])}/req, {n(a['cold_starts'])} cold starts, peak "
                   f"{n(a['peak_concurrency'])} | {n(b['environments'])} envs, peak {n(b['peak_concurrent_max'])}/env, "
                   f"CPU {n(b.get('cpu_ms_per_request'))} ms/req, {n(b['mem_mb_max'])} MB used |")
        if b.get('share'):
            out.append(f"| B's bill split | | | CPU {b['share']['cpu']:.0%}, memory {b['share']['memory']:.0%}, "
                       f"requests {b['share']['requests']:.0%}; memory after traffic {b.get('memory_in_tail_share', 0):.0%} |")
        if L.get('b_over_a'):
            out += ['', f"**B costs {L['b_over_a']:.2f}x A** ({L['cheaper']} cheaper). AWS's own example "
                    f"({m.get('example', '-')}) says Web/classic = {m.get('web_over_event', '-')}x."]
        if L.get('model_cost_usd') is not None:
            out.append(f"Stand-in model (not in either bill): {c(L['model_cost_usd'])} a run.")
        out.append('')
    return '\n'.join(out)


# ------------------------------------------------------------------ bill: Cost Explorer + the CUR export
def bill():
    st = state()
    first = min([r.get('t0_utc', '9') for r in (load(p, {}) for p in glob.glob(os.path.join(CAPTURES, '*', '*', 'run.json')))
                 if r] or [utc()])[:10]
    end = datetime.fromtimestamp(time.time() + 86400, timezone.utc).strftime('%Y-%m-%d')
    out = {'at': utc(), 'from': first, 'to': end}
    ce = client('ce', 'us-east-1')
    log(f'bill: Cost Explorer {first} to {end} (each call costs $0.01; this makes 1)')
    try:
        r = ce.get_cost_and_usage(TimePeriod={'Start': first, 'End': end}, Granularity='DAILY',
                                  Metrics=['UnblendedCost', 'NetUnblendedCost', 'UsageQuantity'],
                                  Filter={'And': [{'Dimensions': {'Key': 'REGION', 'Values': [REGION]}},
                                                  {'Dimensions': {'Key': 'SERVICE', 'Values': ['AWS Lambda', 'Amazon DynamoDB',
                                                                                                'AmazonCloudWatch']}}]},
                                  GroupBy=[{'Type': 'DIMENSION', 'Key': 'SERVICE'}, {'Type': 'DIMENSION', 'Key': 'USAGE_TYPE'}])
        rows = []
        for day in r.get('ResultsByTime', []):
            for g in day.get('Groups', []):
                m = g['Metrics']
                rows.append({'day': day['TimePeriod']['Start'], 'service': g['Keys'][0], 'usage_type': g['Keys'][1],
                             'usage': float(m['UsageQuantity']['Amount']), 'unit': m['UsageQuantity'].get('Unit'),
                             'cost': float(m['UnblendedCost']['Amount']), 'net': float(m['NetUnblendedCost']['Amount'])})
        out['cost_explorer'] = rows
        for x in rows:
            if x['cost'] or x['usage']:
                log(f"bill: {x['day']} {x['service'][:14]:14} {x['usage_type'][:40]:40} {x['usage']:>14,.3f} {x['unit'] or '':8} "
                    f"${x['cost']:.5f} (after credits ${x['net']:.5f})")
    except Exception as e:  # noqa: BLE001
        out['cost_explorer_error'] = short_err(e)
        log(f'bill: Cost Explorer: {short_err(e)}')
    out['cur'] = cur_lines(first)
    save(os.path.join(CAPTURES, 'bill', f'bill-{time.strftime("%Y%m%dT%H%M")}.json'), out)
    log('bill: saved in captures/bill/')


def cur_lines(first):
    bucket = os.environ.get('W38_CUR_BUCKET', 'lwf38-cur-CHANGE-ME')
    s3 = client('s3', 'us-east-1')
    period = first[:7]
    try:
        keys, token = [], None
        while True:
            kw = {'Bucket': bucket, 'Prefix': 'lwf38/'}
            if token:
                kw['ContinuationToken'] = token
            r = s3.list_objects_v2(**kw)
            keys += [o for o in r.get('Contents', []) if o['Key'].endswith('.parquet') and f'BILLING_PERIOD={period}' in o['Key']]
            token = r.get('NextContinuationToken')
            if not token:
                break
    except Exception as e:  # noqa: BLE001
        log(f'bill: CUR export not read: {short_err(e)}')
        return {'error': short_err(e)}
    if not keys:
        log(f'bill: no CUR files for {period} yet (the export lands up to a day late)')
        return {'files': 0}
    folders = {}
    for o in keys:
        folders.setdefault(o['Key'].rsplit('/', 1)[0], []).append(o)
    newest = max(folders.values(), key=lambda os_: max(o['LastModified'] for o in os_))
    import pyarrow.parquet as pq
    lines, cols = [], None
    for o in newest:
        data = s3.get_object(Bucket=bucket, Key=o['Key'])['Body'].read()
        t = pq.read_table(io.BytesIO(data))
        cols = t.column_names
        want = [c for c in ('line_item_usage_start_date', 'line_item_product_code', 'line_item_usage_type',
                            'line_item_operation', 'line_item_resource_id', 'line_item_usage_amount',
                            'line_item_unblended_cost', 'line_item_line_item_type', 'product_region_code') if c in cols]
        for row in t.select(want).to_pylist():
            if 'lwf38' in str(row.get('line_item_resource_id') or '') or \
                    (row.get('product_region_code') == REGION and row.get('line_item_product_code') == 'AWSLambda'):
                lines.append({k: (str(v) if not isinstance(v, (int, float)) else v) for k, v in row.items()})
    agg = {}
    for x in lines:
        k = (str(x.get('line_item_resource_id', '')).split(':')[-1] or '-', x.get('line_item_usage_type'),
             x.get('line_item_line_item_type'))
        a = agg.setdefault(k, [0.0, 0.0])
        a[0] += float(x.get('line_item_usage_amount') or 0)
        a[1] += float(x.get('line_item_unblended_cost') or 0)
    rows = [{'resource': k[0], 'usage_type': k[1], 'line_type': k[2], 'usage': round(v[0], 6), 'cost': round(v[1], 6)}
            for k, v in sorted(agg.items(), key=lambda kv: str(kv[0]))]
    for x in rows:
        log(f"bill: CUR {x['resource'][:28]:28} {str(x['usage_type'])[:36]:36} {x['line_type'] or '':10} "
            f"{x['usage']:>14,.3f} ${x['cost']:.5f}")
    save(os.path.join(CAPTURES, 'bill', f'cur-lines-{time.strftime("%Y%m%dT%H%M")}.json'), lines)
    return {'files': len(newest), 'folder': newest[0]['Key'].rsplit('/', 1)[0], 'columns_seen': len(cols or []),
            'rows': rows}


# ------------------------------------------------------------------ status, down, usage
def status():
    account()
    found = []
    try:
        for f in client('lambda').list_functions().get('Functions', []):
            if f['FunctionName'].startswith('lwf38-'):
                found.append(f"classic function {f['FunctionName']} ({f.get('Runtime')}, {f.get('MemorySize')} MB)")
    except Exception as e:  # noqa: BLE001
        found.append(f'(functions not listed: {short_err(e)[:100]})')
    try:
        for f in client('lambda-web').list_web_functions().get('functions', []):
            n = f.get('functionName')
            if str(n).startswith('lwf38-'):
                found.append(f'Web Function {n}')
    except Exception as e:  # noqa: BLE001
        found.append(f'(Web Functions not listed: {short_err(e)[:100]})')
    try:
        t = client('dynamodb').describe_table(TableName=TABLE)['Table']
        found.append(f"table {TABLE} ({t['TableStatus']}, {t.get('ItemCount')} items)")
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            found.append(f'(table: {short_err(e)[:100]})')
    try:
        for b in client('s3').list_buckets().get('Buckets', []):
            if b['Name'].startswith('lwf38-'):
                found.append(f"bucket {b['Name']}" + (' (CUR export: kept)' if b['Name'].startswith('lwf38-cur') else ''))
    except Exception as e:  # noqa: BLE001
        found.append(f'(buckets: {short_err(e)[:100]})')
    for pre in ('/aws/lambda/lwf38-', '/aws/lambda/web/lwf38-'):
        try:
            for g in client('logs').describe_log_groups(logGroupNamePrefix=pre).get('logGroups', []):
                found.append(f"log group {g['logGroupName']} ({g.get('storedBytes', 0) / 1e6:.1f} MB)")
        except Exception as e:  # noqa: BLE001
            found.append(f'(log groups: {short_err(e)[:100]})')
    log(f'status: {len(found)} lwf38 things in {REGION} (and the CUR bucket):')
    for x in found:
        log(f'  {x}')
    log(f'status: metered so far ${spent():.3f} (list price, cap ${CAP_USD:.0f})')
    return found


def down(logs=False):
    log(f'down: deleting the week 38 test setup in {REGION}')
    for n in (WEB, WEBQ, MODELFN):
        delete_web(n)
    for n in (EVENT, EVENTQ):
        delete_event(n)
    try:
        client('dynamodb').delete_table(TableName=TABLE)
        log(f'down: deleted table {TABLE}')
    except Exception as e:  # noqa: BLE001
        if code(e) != 'ResourceNotFoundException':
            log(f'down: table: {short_err(e)}')
    s3 = client('s3')
    for b in [x['Name'] for x in s3.list_buckets().get('Buckets', []) if x['Name'].startswith('lwf38-code-')]:
        try:
            for page in s3.get_paginator('list_object_versions').paginate(Bucket=b):
                objs = [{'Key': v['Key'], 'VersionId': v['VersionId']} for v in page.get('Versions', []) + page.get('DeleteMarkers', [])]
                if objs:
                    s3.delete_objects(Bucket=b, Delete={'Objects': objs, 'Quiet': True})
            s3.delete_bucket(Bucket=b)
            log(f'down: deleted bucket {b}')
        except Exception as e:  # noqa: BLE001
            log(f'down: bucket {b}: {short_err(e)}')
    if logs:
        for pre in ('/aws/lambda/lwf38-', '/aws/lambda/web/lwf38-'):
            for g in client('logs').describe_log_groups(logGroupNamePrefix=pre).get('logGroups', []):
                client('logs').delete_log_group(logGroupName=g['logGroupName'])
                log(f"down: deleted log group {g['logGroupName']}")
    else:
        log('down: log groups kept (30-day retention) so meter can read them again; down --yes --logs removes them')
    set_state('down', utc())
    status()
    log('down: the IAM user lwf38-agent, role lwf38-fn-role and the CUR export stay; remove them in the console '
        'when the video is out')


def usage():
    b = screen('/usage', 'usage')['bars']
    log(f'usage: {json.dumps(b)}')


# ------------------------------------------------------------------ main
def main():
    a = sys.argv[1:]
    if not a or a[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return
    cmd, rest = a[0], a[1:]
    again = '--again' in rest
    if cmd == 'setup':
        setup()
    elif cmd == 'up':
        up()
    elif cmd == 'build':
        sides = [x for x in rest if x in ('web', 'event')] or ['web', 'event']
        build(sides)
    elif cmd == 'deploy':
        what = (rest or ['?'])[0]
        if what not in ('web', 'event', 'model'):
            die('deploy web|event|model')
        deploy_only(what)
    elif cmd == 'check':
        what = (rest or ['web'])[0]
        check_side({'web': WEB, 'event': EVENT, 'model': MODELFN}.get(what, what),
                   os.path.join(CAPTURES, 'checks', time.strftime('%Y%m%dT%H%M%S')))
    elif cmd == 'probe':
        probe()
    elif cmd == 'runs':
        lanes = [x for x in rest if x in LANES]
        runs(again=again, lanes=lanes or None)
    elif cmd == 'quiet':
        need_deployed(EVENTQ, WEBQ)
        warm_clients()
        quiet_hour(again=again)
    elif cmd == 'meter':
        remeter((rest or ['runs'])[0] if (rest or ['runs'])[0] in ('probe', 'runs') else 'runs')
    elif cmd == 'summary':
        summary((rest or ['runs'])[0])
    elif cmd == 'bill':
        bill()
    elif cmd == 'status':
        status()
    elif cmd == 'down':
        if '--yes' not in rest:
            die('down deletes the functions, table and code bucket: run it as `down --yes`')
        down(logs='--logs' in rest)
    elif cmd == 'usage':
        usage()
    else:
        die(f'unknown command {cmd}; see bash w38.sh help')


if __name__ == '__main__':
    main()
