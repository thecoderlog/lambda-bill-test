#!/usr/bin/env python3
"""keys-from-csv.py: turn the IAM console's access-key download (lwf38-agent_accessKeys.csv) into profile lwf38-agent
in ~/.config/coderlog/w38/ (credentials + config, folder 700, files 600, region us-east-2), then move the CSV in there
too. Prints no secret: only the key id's last 4 characters.

  python3 keys-from-csv.py            (looks for lwf38-agent_accessKeys*.csv in ~/Downloads)
  python3 keys-from-csv.py <csv>
"""
import configparser, csv, glob, os, shutil, sys
from io import StringIO

D = os.path.expanduser('~/.config/coderlog/w38')
USER = 'lwf38-agent'


def write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(text)
    os.chmod(path, 0o600)


def main():
    srcs = sys.argv[1:] or sorted(glob.glob(os.path.expanduser(f'~/Downloads/{USER}_accessKeys*.csv')))[-1:]
    if not srcs:
        sys.exit(f'no {USER}_accessKeys.csv in ~/Downloads')
    src = srcs[0]
    os.makedirs(D, mode=0o700, exist_ok=True)
    os.chmod(D, 0o700)
    with open(src, newline='', encoding='utf-8-sig') as f:
        row = next(csv.DictReader(f))
    row = {k.strip().lower(): (v or '').strip() for k, v in row.items() if k}
    kid, secret = row.get('access key id', ''), row.get('secret access key', '')
    if not kid.startswith('AKIA') or len(secret) < 30:
        sys.exit(f'{src} does not look like an access-key CSV (columns: {", ".join(row)})')
    cred, conf = configparser.RawConfigParser(), configparser.RawConfigParser()
    cred.read(os.path.join(D, 'credentials'))
    conf.read(os.path.join(D, 'config'))
    if not cred.has_section(USER):
        cred.add_section(USER)
    cred.set(USER, 'aws_access_key_id', kid)
    cred.set(USER, 'aws_secret_access_key', secret)
    sec = f'profile {USER}'
    if not conf.has_section(sec):
        conf.add_section(sec)
    conf.set(sec, 'region', 'us-east-2')
    conf.set(sec, 'output', 'json')
    for name, cp in (('credentials', cred), ('config', conf)):
        buf = StringIO()
        cp.write(buf)
        write(os.path.join(D, name), buf.getvalue())
    dest = os.path.join(D, os.path.basename(src))
    shutil.move(src, dest)
    os.chmod(dest, 0o600)
    print(f'saved profile {USER} (key id ...{kid[-4:]}) in {D}; the CSV moved there too')


if __name__ == '__main__':
    main()
