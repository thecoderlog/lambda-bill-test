#!/usr/bin/env python3
"""fakeaws38.py: a stand-in AWS for testing lwf38.py in the cloud only (W38_FAKE=1). Nothing here talks to AWS.

DynamoDB and S3 are moto (a moto server process on 127.0.0.1, so the deployed stand-in functions can reach the table
too). Lambda, Lambda Web Functions, CloudWatch Logs and metrics, Cost Explorer, STS and IAM are small fakes here; every
call to them is first checked against botocore's real request shape, so a wrong parameter name in lwf38.py fails here
the way it would on AWS. A deployed function is a real local process serving its zip:
  classic (Function URL)  node fakeurl.js  -> runs lambda.js's handler with awslambda.streamifyResponse, REPORT lines
  Web Function            python fakeweb38.py -> node index.js on AWS_LAMBDA_HTTP_ENDPOINT, platform.* JSON lines
Log lines go to $W38_WORK/fake-logs/*.jsonl, which filter_log_events reads.

Knobs (env): W38_FAKE_IDLE_S (12) Web idle seconds before spin-down · W38_FAKE_SUMMARY_S (5) seconds between
invokeSummary lines · W38_FAKE_NO_NODE26=1 classic create refuses nodejs26.x.
"""
import io, json, os, re, signal, socket, subprocess, sys, threading, time, urllib.request, uuid, zipfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get('W38_WORK', '/tmp/w38-work')
PATH = os.path.join(WORK, 'fake-aws.json')
LOGS = os.path.join(WORK, 'fake-logs')
ACCOUNT = '123456789012'
REGION = 'us-east-2'
FAKE_CREDS = {'AWS_ACCESS_KEY_ID': 'AKIAFAKEFAKEFAKE0038', 'AWS_SECRET_ACCESS_KEY': 'fake/secret/key/for/moto/only/w38'}
_lock = threading.RLock()


class FakeError(Exception):
    def __init__(self, code, msg):
        super().__init__(f'An error occurred ({code}): {msg}')
        self.response = {'Error': {'Code': code, 'Message': msg}}


def load():
    try:
        return json.load(open(PATH))
    except (OSError, ValueError):
        return {'functions': {}, 'web': {}, 'groups': {}, 'next_port': 18100, 'moto': None, 'calls': []}


def store(w):
    os.makedirs(WORK, exist_ok=True)
    tmp = PATH + '.tmp'
    json.dump(w, open(tmp, 'w'), indent=1, default=str)
    os.replace(tmp, PATH)


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(('127.0.0.1', port)) == 0


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def kill(pid):
    if not pid:
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def free_port(w):
    while True:
        p = w['next_port']
        w['next_port'] += 1
        if not port_open(p):
            return p


def moto_url():
    with _lock:
        w = load()
        m = w.get('moto')
        if m and alive(m['pid']) and port_open(m['port']):
            return f"http://127.0.0.1:{m['port']}"
        port = 18050
        while port_open(port):
            port += 1
        exe = os.path.join(os.path.dirname(sys.executable), 'moto_server')
        os.makedirs(WORK, exist_ok=True)
        p = subprocess.Popen([exe, '-p', str(port)], stdout=open(os.path.join(WORK, 'moto.log'), 'a'),
                             stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(100):
            if port_open(port):
                break
            time.sleep(0.1)
        w['moto'] = {'pid': p.pid, 'port': port}
        store(w)
        url = f'http://127.0.0.1:{port}'
        seed_cur(url)
        return url


def seed_cur(url):
    """The CUR 2.0 export bucket the Gate 1 check made (us-east-1), with one parquet file."""
    import boto3
    import pyarrow as pa
    import pyarrow.parquet as pq
    s3 = boto3.client('s3', region_name='us-east-1', endpoint_url=url, **lower(FAKE_CREDS))
    b = 'lwf38-cur-CHANGE-ME'
    try:
        s3.create_bucket(Bucket=b)
    except Exception:  # noqa: BLE001
        pass
    rows = {'line_item_usage_start_date': ['2026-12-10T13:00:00Z'] * 3,
            'line_item_product_code': ['AWSLambda'] * 3,
            'line_item_usage_type': ['USE2-Lambda-GB-Second-ARM', 'USE2-Lambda-Web-vCPU-Second-ARM', 'USE2-Request'],
            'line_item_operation': ['Invoke'] * 3,
            'line_item_resource_id': [f'arn:aws:lambda:us-east-2:{ACCOUNT}:function:lwf38-event',
                                      f'arn:aws:lambda:us-east-2:{ACCOUNT}:web-function:lwf38-web', ''],
            'line_item_usage_amount': [123.4, 5.6, 1000.0], 'line_item_unblended_cost': [0.00165, 0.000155, 0.0002],
            'line_item_line_item_type': ['Usage'] * 3, 'product_region_code': ['us-east-2'] * 3}
    buf = io.BytesIO()
    pq.write_table(pa.table(rows), buf)
    s3.put_object(Bucket=b, Key='lwf38/lwf38-cur/data/BILLING_PERIOD=2026-12/lwf38-cur-00001.snappy.parquet',
                  Body=buf.getvalue())


def lower(d):
    return {'aws_access_key_id': d['AWS_ACCESS_KEY_ID'], 'aws_secret_access_key': d['AWS_SECRET_ACCESS_KEY']}


def group_file(group):
    os.makedirs(LOGS, exist_ok=True)
    return os.path.join(LOGS, re.sub(r'[^A-Za-z0-9_.-]', '_', group.strip('/')) + '.jsonl')


def dt(t):
    return datetime.fromtimestamp(t, timezone.utc)


# ------------------------------------------------------------------ function processes
def fetch_zip(code):
    import boto3
    s3 = boto3.client('s3', region_name=REGION, endpoint_url=moto_url(), **lower(FAKE_CREDS))
    kw = {'Bucket': code['bucket'], 'Key': code['key']}
    if code.get('versionId'):
        kw['VersionId'] = code['versionId']
    return s3.get_object(**kw)['Body'].read()


def unpack(name, rev, data):
    d = os.path.join(WORK, 'fake-fn', name, rev)
    if os.path.isdir(d):
        subprocess.run(['rm', '-rf', d])
    os.makedirs(d)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(d)
    return d


def fn_env(variables, extra):
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'TMPDIR') if k in os.environ}
    env.update(FAKE_CREDS)
    env.update({'AWS_REGION': REGION, 'AWS_DEFAULT_REGION': REGION, 'DDB_ENDPOINT': moto_url(),
                'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'})
    env.update(variables or {})
    env.update(extra)
    return env


def start(kind, name, d, port, variables, rev, mem=512):
    group = f'/aws/lambda/{name}' if kind == 'event' else f'/aws/lambda/web/{name}'
    logf = group_file(group)
    out = open(os.path.join(WORK, f'fake-{name}.out'), 'a')
    if kind == 'event':
        args = ['node', os.path.join(HERE, 'fakeurl.js'), d, str(port), logf, str(mem), name]
    else:
        args = [sys.executable, os.path.join(HERE, 'fakeweb38.py'), d, str(port), logf, name, rev]
    p = subprocess.Popen(args, cwd=d, env=fn_env(variables, {'W38_FAKE_FN': name, **{k: v for k, v in os.environ.items()
                                                                                      if k.startswith('W38_FAKE_')}}),
                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(100):
        if port_open(port):
            break
        if p.poll() is not None:
            raise RuntimeError(f'fake {kind} {name} exited: see {out.name}')
        time.sleep(0.1)
    return p.pid


# ------------------------------------------------------------------ clients
class Client:
    def __init__(self, name):
        self.name = name
        import botocore.session
        from botocore import xform_name
        self._model = botocore.session.get_session().get_service_model(name)
        self._ops = {xform_name(op): op for op in self._model.operation_names}

    def get_waiter(self, name):
        class Waiter:
            def wait(self_, **kw):
                return None
        return Waiter()

    def __getattr__(self, op):
        if op.startswith('_') or op.startswith('h_'):
            raise AttributeError(op)
        h = getattr(self, f'h_{op}', None)
        if h is None:
            raise NotImplementedError(f'fakeaws38: {self.name}.{op} is not faked')
        if op not in self._ops:
            raise AssertionError(f'fakeaws38: {self.name} has no operation {op}')

        def call(*a, **kw):
            from botocore.validate import ParamValidator
            r = ParamValidator().validate(kw, self._model.operation_model(self._ops[op]).input_shape)
            if r.has_errors():
                raise AssertionError(f'fakeaws38: bad parameters for {self.name}.{op}: {r.generate_report()}')
            with _lock:
                w = load()
                out = h(w, *a, **kw)
                store(w)
            return out
        return call


class STS(Client):
    def h_get_caller_identity(self, w):
        return {'Account': ACCOUNT, 'Arn': f'arn:aws:iam::{ACCOUNT}:user/lwf38-agent', 'UserId': 'AIDAFAKE38'}


class IAM(Client):
    def h_get_role(self, w, RoleName):
        if RoleName != 'lwf38-fn-role':
            raise FakeError('AccessDenied', f'not allowed: {RoleName}')
        return {'Role': {'RoleName': RoleName, 'Arn': f'arn:aws:iam::{ACCOUNT}:role/{RoleName}', 'Path': '/',
                         'RoleId': 'AROAFAKE', 'CreateDate': dt(time.time())}}


class Lambda(Client):
    def h_get_account_settings(self, w):
        return {'AccountLimit': {'ConcurrentExecutions': int(os.environ.get('W38_FAKE_CONC', '10')),
                                 'UnreservedConcurrentExecutions': 10}, 'AccountUsage': {'FunctionCount': 0}}

    def _fn(self, w, name):
        f = w['functions'].get(name)
        if not f:
            raise FakeError('ResourceNotFoundException', f'Function not found: arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}')
        return f

    def h_get_function(self, w, FunctionName):
        f = self._fn(w, FunctionName)
        return {'Configuration': {'FunctionName': FunctionName, 'Runtime': f['runtime'], 'State': 'Active',
                                  'LastUpdateStatus': 'Successful', 'MemorySize': f['mem']}}

    def h_list_functions(self, w, **kw):
        return {'Functions': [{'FunctionName': n, 'Runtime': f['runtime'], 'MemorySize': f['mem']}
                              for n, f in w['functions'].items()]}

    def _run(self, w, name):
        f = w['functions'][name]
        kill(f.get('pid'))
        time.sleep(0.2)
        d = unpack(name, uuid.uuid4().hex[:8], fetch_zip({'bucket': f['code']['S3Bucket'], 'key': f['code']['S3Key'],
                                                           'versionId': f['code'].get('S3ObjectVersion')}))
        assert os.path.exists(os.path.join(d, f['handler'].split('.')[0] + '.js')), f'no {f["handler"]} file in the zip'
        f['pid'] = start('event', name, d, f['port'], f['env'], None, f['mem'])

    def h_create_function(self, w, FunctionName, Runtime, Role, Handler, Code, **kw):
        if FunctionName in w['functions']:
            raise FakeError('ResourceConflictException', 'Function already exist')
        if Runtime == 'nodejs26.x' and os.environ.get('W38_FAKE_NO_NODE26'):
            raise FakeError('InvalidParameterValueException', 'The runtime parameter of nodejs26.x is not supported')
        assert kw.get('Architectures') == ['arm64'] and kw.get('MemorySize') and Role.endswith('role/lwf38-fn-role')
        w['functions'][FunctionName] = {'runtime': Runtime, 'handler': Handler, 'code': Code, 'mem': kw['MemorySize'],
                                        'env': (kw.get('Environment') or {}).get('Variables', {}), 'port': free_port(w),
                                        'url': None, 'perms': []}
        self._run(w, FunctionName)
        return {'FunctionName': FunctionName, 'State': 'Pending'}

    def h_update_function_code(self, w, FunctionName, **kw):
        f = self._fn(w, FunctionName)
        f['code'] = {k: kw[k] for k in ('S3Bucket', 'S3Key', 'S3ObjectVersion') if k in kw}
        self._run(w, FunctionName)
        return {'FunctionName': FunctionName}

    def h_update_function_configuration(self, w, FunctionName, **kw):
        f = self._fn(w, FunctionName)
        f['env'] = (kw.get('Environment') or {}).get('Variables', f['env'])
        f['mem'] = kw.get('MemorySize', f['mem'])
        self._run(w, FunctionName)
        return {'FunctionName': FunctionName}

    def h_get_function_url_config(self, w, FunctionName):
        f = self._fn(w, FunctionName)
        if not f.get('url'):
            raise FakeError('ResourceNotFoundException', 'The resource you requested does not exist.')
        return {'FunctionUrl': f['url'], 'AuthType': 'NONE', 'InvokeMode': 'RESPONSE_STREAM'}

    def h_create_function_url_config(self, w, FunctionName, AuthType, InvokeMode=None, **kw):
        f = self._fn(w, FunctionName)
        assert AuthType == 'NONE' and InvokeMode == 'RESPONSE_STREAM'
        f['url'] = f"https://127.0.0.1:{f['port']}/"
        return {'FunctionUrl': f['url'], 'AuthType': AuthType, 'InvokeMode': InvokeMode}

    def h_add_permission(self, w, FunctionName, StatementId, Action, Principal, **kw):
        self._fn(w, FunctionName)['perms'].append(StatementId)
        return {'Statement': '{}'}

    def h_delete_function(self, w, FunctionName):
        f = self._fn(w, FunctionName)
        kill(f.get('pid'))
        del w['functions'][FunctionName]


class LambdaWeb(Client):
    def h_get_web_account_settings(self, w):
        return {'accountQuotas': {'maxTotalArmVCpus': 2000}, 'accountUsage': {'functionCount': len(w['web'])}}

    def _fn(self, w, name):
        f = w['web'].get(name)
        if not f:
            raise FakeError('ResourceNotFoundException', f'Web function {name} not found')
        return f

    def h_get_web_function(self, w, functionName):
        self._fn(w, functionName)
        return {'functionName': functionName, 'state': 'Active',
                'functionArn': f'arn:aws:lambda:{REGION}:{ACCOUNT}:web-function/{functionName}'}

    def h_list_web_functions(self, w, **kw):
        return {'functions': [{'functionName': n, 'state': 'Active'} for n in w['web']]}

    def _revision(self, w, name, build, svc, desc):
        f = w['web'][name]
        rev = 'rev-' + uuid.uuid4().hex[:5]
        code = build['codeConfig']['s3Object']
        assert build['runtimeConfig']['runtime'] == 'nodejs26.x'
        assert svc['executionRoleArn'].endswith('role/lwf38-fn-role')
        d = unpack(name, rev, fetch_zip(code))
        if not os.path.exists(os.path.join(d, 'index.js')):
            f['revs'][rev] = {'state': 'Failed', 'stateReason': 'index.js not found at the root of the code'}
            return rev
        kill(f.get('pid'))
        time.sleep(0.2)
        f['pid'] = start('web', name, d, f['port'], svc.get('environmentVariables'), rev)
        f['revs'][rev] = {'state': 'Active', 'description': desc}
        f['live'] = rev
        return rev

    def h_create_web_function(self, w, functionName, revisionConfig, endpointConfig, tags=None, **kw):
        if functionName in w['web']:
            raise FakeError('ConflictException', 'exists')
        assert endpointConfig['endpointName'] == f'{functionName}-endpoint'
        w['web'][functionName] = {'port': free_port(w), 'revs': {}, 'endpoint': endpointConfig['endpointName']}
        rev = self._revision(w, functionName, revisionConfig['buildConfig'], revisionConfig['serviceConfig'],
                             revisionConfig.get('description', ''))
        return {'functionName': functionName, 'revision': {'revisionId': rev, 'state': 'Pending'},
                'endpoint': {'domainName': f"127.0.0.1:{w['web'][functionName]['port']}", 'state': 'Pending'}}

    def h_create_web_function_revision(self, w, functionName, buildConfig, serviceConfig, description='', **kw):
        self._fn(w, functionName)
        return {'revisionId': self._revision(w, functionName, buildConfig, serviceConfig, description), 'state': 'Pending'}

    def h_get_web_function_revision(self, w, functionName, revisionId):
        r = self._fn(w, functionName)['revs'][revisionId]
        return {'revisionId': revisionId, 'state': r['state'], 'stateReason': r.get('stateReason', '')}

    def h_get_web_function_endpoint(self, w, functionName, endpointName):
        f = self._fn(w, functionName)
        assert endpointName == f['endpoint']
        return {'endpointName': endpointName, 'domainName': f"127.0.0.1:{f['port']}", 'state': 'Active',
                'updateStatus': 'Successful', 'revisionWeights': [{'revisionId': f.get('live'), 'weight': 100}]}

    def h_delete_web_function_endpoint(self, w, functionName, endpointName):
        self._fn(w, functionName)['endpoint_deleted'] = True

    def h_delete_web_function(self, w, functionName):
        f = self._fn(w, functionName)
        kill(f.get('pid'))
        del w['web'][functionName]


class Logs(Client):
    def h_create_log_group(self, w, logGroupName, **kw):
        if logGroupName in w['groups']:
            raise FakeError('ResourceAlreadyExistsException', 'The specified log group already exists')
        w['groups'][logGroupName] = {'retention': None}

    def h_put_retention_policy(self, w, logGroupName, retentionInDays):
        w['groups'].setdefault(logGroupName, {})['retention'] = retentionInDays

    def h_describe_log_groups(self, w, logGroupNamePrefix='', **kw):
        out = []
        for g in w['groups']:
            if g.startswith(logGroupNamePrefix):
                p = group_file(g)
                out.append({'logGroupName': g, 'storedBytes': os.path.getsize(p) if os.path.exists(p) else 0})
        return {'logGroups': out}

    def h_delete_log_group(self, w, logGroupName):
        w['groups'].pop(logGroupName, None)
        p = group_file(logGroupName)
        if os.path.exists(p):
            os.remove(p)

    def h_filter_log_events(self, w, logGroupName, startTime=0, endTime=None, filterPattern='', limit=10000,
                            nextToken=None, **kw):
        if logGroupName not in w['groups']:
            raise FakeError('ResourceNotFoundException', 'The specified log group does not exist.')
        terms = re.findall(r'"([^"]+)"|(\S+)', filterPattern or '')
        terms = [a or b for a, b in terms]
        evs = []
        p = group_file(logGroupName)
        if os.path.exists(p):
            for line in open(p):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e['timestamp'] < startTime or (endTime is not None and e['timestamp'] > endTime):
                    continue
                if all(t in e['message'] for t in terms):
                    evs.append(e)
        evs.sort(key=lambda e: e['timestamp'])
        off = int(nextToken or 0)
        page = evs[off:off + limit]
        out = {'events': [{'timestamp': e['timestamp'], 'message': e['message'], 'logStreamName': 'fake'} for e in page]}
        if off + limit < len(evs):
            out['nextToken'] = str(off + limit)
        return out


class CloudWatch(Client):
    def h_get_metric_data(self, w, MetricDataQueries, StartTime, EndTime, **kw):
        res = []
        for q in MetricDataQueries:
            n = q['MetricStat']['Metric']['MetricName']
            res.append({'Id': q['Id'], 'Values': [3.0, 4.0] if n == 'ConcurrentExecutions' else [0.0], 'StatusCode': 'Complete'})
        return {'MetricDataResults': res}


class CE(Client):
    def h_get_cost_and_usage(self, w, TimePeriod, Granularity, Metrics, **kw):
        g = [{'Keys': ['AWS Lambda', 'USE2-Lambda-GB-Second-ARM'], 'Metrics': {
            'UnblendedCost': {'Amount': '0.0123', 'Unit': 'USD'}, 'NetUnblendedCost': {'Amount': '0', 'Unit': 'USD'},
            'UsageQuantity': {'Amount': '922.5', 'Unit': 'Second'}}}]
        return {'ResultsByTime': [{'TimePeriod': {'Start': TimePeriod['Start'], 'End': TimePeriod['End']}, 'Groups': g}]}


FAKES = {'sts': STS, 'iam': IAM, 'lambda': Lambda, 'lambda-web': LambdaWeb, 'logs': Logs, 'cloudwatch': CloudWatch,
         'ce': CE}


class Session:
    def client(self, name, region_name=None, **kw):
        if name in FAKES:
            return FAKES[name](name)
        if name in ('dynamodb', 's3'):
            import boto3
            return boto3.client(name, region_name=region_name or REGION, endpoint_url=moto_url(), **lower(FAKE_CREDS))
        raise NotImplementedError(f'fakeaws38: no fake for {name}')
