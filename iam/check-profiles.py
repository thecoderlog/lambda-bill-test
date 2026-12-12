#!/usr/bin/env python3
"""check-profiles.py: profile lwf38-agent answers as the right user and can see what the kit needs in us-east-2.
Prints names and numbers only (no account id, no keys). Run with the kit's venv: .venv/bin/python iam/check-profiles.py"""
import os, sys
D = os.path.expanduser('~/.config/coderlog/w38')
os.environ['AWS_CONFIG_FILE'] = os.path.join(D, 'config')
os.environ['AWS_SHARED_CREDENTIALS_FILE'] = os.path.join(D, 'credentials')
for k in ('AWS_PROFILE', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'AWS_DEFAULT_REGION'):
    os.environ.pop(k, None)
import boto3  # noqa: E402

ok = True
s = boto3.Session(profile_name='lwf38-agent', region_name='us-east-2')


def step(name, fn):
    global ok
    try:
        print(f'{name}: {fn()}')
    except Exception as e:  # noqa: BLE001
        msg = getattr(e, 'response', {}).get('Error', {})
        print(f'{name}: FAILED {msg.get("Code") or type(e).__name__}: {(msg.get("Message") or str(e))[:200]}')
        ok = False


def me():
    user = s.client('sts').get_caller_identity()['Arn'].split('/')[-1]
    if user != 'lwf38-agent':
        raise RuntimeError(f'signs in as {user}, not lwf38-agent')
    return f'signs in as user {user}'


step('identity', me)
step('function role', lambda: 'lwf38-fn-role found, trusted by ' + ', '.join(
    st['Principal'].get('Service', '?') for st in
    s.client('iam').get_role(RoleName='lwf38-fn-role')['Role']['AssumeRolePolicyDocument']['Statement']))
step('classic Lambda in us-east-2', lambda: 'concurrent executions quota {}'.format(
    s.client('lambda').get_account_settings()['AccountLimit']['ConcurrentExecutions']))
step('Web Functions in us-east-2', lambda: 'Arm vCPU quota {maxTotalArmVCpus}, functions now {n}'.format(
    n=(w := s.client('lambda-web').get_web_account_settings())['accountUsage']['functionCount'], **w['accountQuotas']))
print('PROFILES OK' if ok else 'PROFILES NOT OK')
sys.exit(0 if ok else 1)
