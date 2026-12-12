#!/usr/bin/env python3
"""fakeclaude38.py: a stand-in `claude` for cloud tests of lwf38.py only (it never calls a model).

  --version · auth status --json · -p <prompt> --output-format stream-json ... (--session-id S | --resume S)
For PROMPT-web it writes the reference web app (package.json, app.js, index.js) from $W38_FAKE_REF/web; for the port
it adds lambda.js from $W38_FAKE_REF/event. W38_FAKE_BUG=web|event: round 1 of that side ships a /health that says
ok:false, and the resumed session fixes it.
"""
import json, os, shutil, sys, time, uuid

a = sys.argv[1:]
if a[:1] == ['--version']:
    print('2.1.337 (Claude Code)')
    sys.exit(0)
if a[:2] == ['auth', 'status']:
    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'email': 'x@example.com'}))
    sys.exit(0)
prompt = a[a.index('-p') + 1]
sid = a[a.index('--resume') + 1] if '--resume' in a else a[a.index('--session-id') + 1]
resume = '--resume' in a
REF = os.environ.get('W38_FAKE_REF', '/tmp/w38/ref')
cwd = os.getcwd()


def out(e):
    print(json.dumps(e), flush=True)


out({'type': 'system', 'subtype': 'init', 'session_id': sid, 'model': 'claude-opus-5-5', 'claude_code_version': '2.1.337',
     'permissionMode': 'default', 'apiKeySource': 'none', 'cwd': cwd})
side = 'event' if ('classic' in prompt.lower() or os.path.exists(os.path.join(cwd, 'lambda.js'))) else 'web'
files = (['lambda.js'] + (['app.js'] if resume else [])) if side == 'event' else ['package.json', 'app.js', 'index.js']
n = 0
for f in files:
    n += 1
    tid = f'toolu_{uuid.uuid4().hex[:12]}'
    src = os.path.join(REF, side, f)
    out({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': tid, 'name': 'Write',
                                                       'input': {'file_path': os.path.join(cwd, f)}}]}})
    shutil.copy(src, os.path.join(cwd, f))
    out({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': tid, 'content': 'ok'}]}})
bug = os.environ.get('W38_FAKE_BUG') == side and not resume
target = os.path.join(cwd, 'app.js')
if bug:
    s = open(target).read()
    open(target, 'w').write(s.replace("ok: true", "ok: false", 1))
tid = f'toolu_{uuid.uuid4().hex[:12]}'
out({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': tid, 'name': 'Bash',
                                                   'input': {'command': 'npm install && node --test'}}]}})
time.sleep(0.5)
out({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': tid, 'content': 'tests pass'}]}})
out({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': f'Done: the {side} build is ready.'}]}})
out({'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': sid, 'num_turns': n + 3, 'duration_ms': 900,
     'total_cost_usd': 1.23, 'usage': {'input_tokens': 1000, 'output_tokens': 500}, 'result': f'Done ({side}).'})
