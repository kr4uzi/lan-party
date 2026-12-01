#!/usr/bin/env python3
"""Windows Live accounts in the DC container, for the portal (440-liveboot-directory.md).

  lanparty-aduser serve     one JSON request on stdin, one JSON answer on stdout

systemd's lanparty-aduser.socket starts this as root for every connection, and only the
group www-data (the portal, 220-portal.md) may connect. So it trusts nothing: names must
follow the boot service's rule, the built-in accounts (Administrator, Guest, krbtgt) are
out of reach, passwords only travel over the connection (never in a command line, which
every host user could read, container processes included), and the only groups it touches
are the boot service's.

Requests ({"do": ...}), answers {"ok": true, ...} or {"ok": false, "error": "..."}:

  list                                       -> users: [{name, user, admin}]
  create  name, password, admin              in winlive-users, with admin also winlive-admins
  edit    name, [password], [user], [admin]  user / admin: member of that group or not
  delete  name
"""
import json
import re
import subprocess
import sys

NAME = re.compile(r'^[a-z0-9][a-z0-9_.-]{0,31}$')   # as in winlive-boot.py

# Runs inside the container with Samba's own Python API; the request comes on stdin.
IN_DC = r'''
import json, sys
from samba.auth import system_session
from samba.param import LoadParm
from samba.samdb import SamDB

GROUPS = {'user': 'winlive-users', 'admin': 'winlive-admins'}
lp = LoadParm()
lp.load_default()
db = SamDB(url=lp.samdb_url(), session_info=system_session(), lp=lp)
USERS = '(&(objectClass=user)(!(objectClass=computer))(!(isCriticalSystemObject=TRUE)))'

def groups_of(entry):
    cns = {str(dn).split(',')[0][3:].lower() for dn in entry.get('memberOf', [])}
    return {key: group in cns for key, group in GROUPS.items()}

def find(name):
    # the name was checked on the host; built-in accounts are never found
    found = db.search(expression='(&%s(sAMAccountName=%s))' % (USERS, name), attrs=['memberOf'])
    if not found:
        raise LookupError('no such account')
    return found[0]

def set_groups(name, entry, wanted):
    have = groups_of(entry)
    for key, group in GROUPS.items():
        if key in wanted and bool(wanted[key]) != have[key]:
            db.add_remove_group_members(group, [name], add_members_operation=bool(wanted[key]))

def run(req):
    action, name = req.get('do'), req.get('name', '')
    if action == 'list':
        users = []
        for entry in db.search(expression=USERS, attrs=['sAMAccountName', 'memberOf']):
            users.append(dict(name=str(entry['sAMAccountName'][0]), **groups_of(entry)))
        return {'users': sorted(users, key=lambda u: u['name'])}
    if action == 'create':
        if db.search(expression='(sAMAccountName=%s)' % name):
            raise LookupError('the name exists already')
        db.newuser(name, req['password'])
        set_groups(name, find(name), {'user': True, 'admin': bool(req.get('admin'))})
        return {}
    entry = find(name)
    if action == 'edit':
        if req.get('password'):
            db.setpassword('(sAMAccountName=%s)' % name, req['password'])
        set_groups(name, entry, {k: req[k] for k in GROUPS if k in req})
        return {}
    if action == 'delete':
        db.deleteuser(name)
        return {}
    raise LookupError('unknown request')

try:
    answer = dict(ok=True, **run(json.loads(sys.stdin.readline())))
except LookupError as error:
    answer = {'ok': False, 'error': str(error)}
except Exception as error:
    # LdbError is (code, '0000052D: Constraint violation - check_password_restrictions: ...')
    text = str(error.args[-1] if error.args else error)
    answer = {'ok': False, 'error': text.split(' - ', 1)[-1]}
print(json.dumps(answer))
'''


def check(req):
    """The request with only the fields that are passed on, or a reason to refuse it."""
    if not isinstance(req, dict) or req.get('do') not in ('list', 'create', 'edit', 'delete'):
        return None, 'unknown request'
    out = {'do': req['do']}
    if req['do'] == 'list':
        return out, None
    if not isinstance(req.get('name'), str) or not NAME.fullmatch(req['name']):
        return None, 'a name has letters a-z, digits, ".", "_" and "-" (32 at most)'
    out['name'] = req['name']
    if req['do'] == 'delete':
        return out, None
    password = req.get('password')
    if password is not None and (not isinstance(password, str) or not password or '\n' in password):
        return None, 'no valid password'
    if req['do'] == 'create' and password is None:
        return None, 'a new account needs a password'
    if password is not None:
        out['password'] = password
    for key in ('user', 'admin'):
        if key in req:
            out[key] = bool(req[key])
    return out, None


def main(args):
    if args != ['serve']:
        print(__doc__.split('\n\n')[1].strip(), file=sys.stderr)
        return 1
    try:
        req, error = check(json.loads(sys.stdin.readline()))
    except ValueError:
        req, error = None, 'not JSON'
    if error:
        print(json.dumps({'ok': False, 'error': error}), flush=True)
        return 0
    answer = json.dumps({'ok': False, 'error': 'the DC container does not answer'})
    try:
        result = subprocess.run(['systemd-run', '-M', 'dc', '-q', '-P', '--wait', 'python3', '-c', IN_DC],
                                input=json.dumps(req) + '\n', capture_output=True, text=True, timeout=60)
        lines = result.stdout.strip().splitlines()
        if lines and isinstance(json.loads(lines[-1]), dict):
            answer = lines[-1]
        else:
            print(result.stderr.strip() or 'no answer from the container', file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(type(error).__name__, file=sys.stderr)   # to the journal, never to the portal
    print(answer, flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
