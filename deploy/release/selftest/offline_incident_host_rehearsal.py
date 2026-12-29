#!/usr/bin/env python3
"""Disposable GitHub-hosted VM incident reproduction, NOT a deployment tool.

Uses the installed, unmodified V16/V17 gate with real systemd ExecCondition,
Unix privileges, local-only nginx, two fresh PostgreSQL clusters and synthetic
records. The real controller's preflight, close recovery, abort proof and resume
component run under their locks. A small fixture adapter scopes observations and
SQL to the private clusters and loopback edge; no external evidence, payment calls,
production Django migrations, live approvals or production restore are claimed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import time
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
BASE = Path('/srv/rastisi')
ETC = Path('/etc/rastisi')
LIB = Path('/usr/local/lib/rastisi')
POLICY = ETC / 'offline-fence'
STATE = BASE / 'state'
UNITDIR = Path('/etc/systemd/system')
WEB = 'rastisi-rc-20261111.service'
WORKERS = ('rastisi-inbox-delivery.service', 'rastisi-ops-worker.service')
EDGE = 'rastisi-v17-ci-edge.service'
UNITS = (WEB, *WORKERS, EDGE)
PG = Path('/usr/lib/postgresql/16/bin')
DB = 'rastisi_rc_20261111'
SOURCE = 'a' * 40
TARGET = 'b' * 40
SOURCE_ID = '20261228T120000Z-' + SOURCE[:12]
TARGET_ID = '20261228T120100Z-' + TARGET[:12]
RUN = '20261228T120100Z-' + 'e' * 32
JOURNAL = POLICY / 'runs' / RUN
GATE = LIB / 'offline_service_gate.py'
ROOTS = (BASE, ETC, LIB)


def require(value, message):
    if not value:
        raise AssertionError(message)


def cmd(*args, data=None, check=True, timeout=60):
    p = subprocess.run([str(x) for x in args], input=data, capture_output=True,
                       timeout=timeout, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'},
                       check=False)
    if check and p.returncode:
        raise RuntimeError(f'{args[:4]} exited {p.returncode}: {p.stderr.decode(errors="replace")[-2000:]}')
    return p


def refuse(call, error=ValueError):
    try:
        call()
    except error:
        return
    raise AssertionError('unsafe action unexpectedly succeeded')


def write(path, data, mode=0o644):
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)


def record(path, value, mode=0o644):
    write(path, json.dumps(value, sort_keys=True) + '\n', mode)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sc(*args, **kw):
    return cmd('/usr/bin/systemctl', *args, **kw)


def active(unit):
    return sc('is-active', '--quiet', unit, check=False).returncode == 0


def wait_for(test, desc):
    for _ in range(80):
        if test():
            return
        time.sleep(0.25)
    raise AssertionError(desc)


def status(port):
    result = cmd('/usr/bin/curl', '--noproxy', '*', '--silent', '--max-time', '2',
                 '-o', '/dev/null', '-w', '%{http_code}', f'http://127.0.0.1:{port}/', check=False)
    return result.stdout.decode()


def page(port):
    return cmd('/usr/bin/curl', '--noproxy', '*', '--fail', '--silent', '--max-time', '3',
               f'http://127.0.0.1:{port}/').stdout


def switch(release):
    nxt = BASE / 'current-new'
    nxt.symlink_to(BASE / 'releases' / release)
    os.replace(nxt, BASE / 'current')


def phase(value, release=TARGET_ID, run=RUN):
    record(STATE / 'in_progress.json', {'run_id': run, 'release': release, 'phase': value})


def active_record(release, sha, run):
    record(STATE / 'active.json', {'current': release, 'sha': sha, 'run_id': run})


def edge_config(closed):
    config = BASE / 'edge.conf'
    action = 'return 503;' if closed else 'proxy_pass http://127.0.0.1:18082;'
    write(config, f'''pid {BASE}/edge.pid;
error_log {BASE}/edge-error.log;
worker_processes 1;
events {{ worker_connections 128; }}
http {{ access_log off; server {{ listen 127.0.0.1:18083; location / {{ {action} }} }} }}
''')
    cmd('/usr/sbin/nginx', '-t', '-c', config)
    if active(EDGE):
        sc('reload', EDGE)
        wait_for(lambda: status(18083) == ('503' if closed else '200'), 'nginx did not switch')


class Cluster:
    def __init__(self, label, port):
        self.root = BASE / label
        self.data = self.root / 'data'
        self.socket = self.root / 'socket'
        self.port = str(port)
        self.started = False

    def as_postgres(self, *args, **kw):
        return cmd('/usr/sbin/runuser', '-u', 'postgres', '--', *args, **kw)

    def start(self):
        self.root.mkdir(mode=0o700)
        shutil.chown(self.root, user='postgres', group='postgres')
        self.socket.mkdir(mode=0o700)
        shutil.chown(self.socket, user='postgres', group='postgres')
        self.as_postgres(PG / 'initdb', '-D', self.data, '--auth=peer', '--no-locale')
        # No TCP or shared socket with the host PostgreSQL service.
        options = f"-c listen_addresses='' -k {self.socket} -p {self.port}"
        self.as_postgres(PG / 'pg_ctl', '-D', self.data, '-l', self.root / 'postgres.log',
                         '-o', options, '-w', 'start')
        self.started = True
        require(self.query('SELECT current_setting(\'data_directory\')', 'postgres') == str(self.data),
                'unexpected PostgreSQL instance')

    def sql(self, sql, db=DB):
        return self.as_postgres(PG / 'psql', '-XAtq', '-v', 'ON_ERROR_STOP=1',
                                '-h', self.socket, '-p', self.port, '-d', db, data=sql.encode())

    def query(self, sql, db=DB):
        return self.sql(sql, db).stdout.decode().strip()

    def stop(self):
        if self.started:
            self.as_postgres(PG / 'pg_ctl', '-D', self.data, '-m', 'fast', '-w', 'stop', check=False)

    def create_db(self):
        self.sql(f'CREATE ROLE {DB} LOGIN;', 'postgres')
        self.sql(f'CREATE DATABASE {DB} OWNER {DB};', 'postgres')

    def dump(self):
        return self.as_postgres(PG / 'pg_dump', '-Fc', '-h', self.socket, '-p', self.port, DB).stdout

    def restore(self, dump):
        self.as_postgres(PG / 'pg_restore', '--exit-on-error', '-h', self.socket, '-p', self.port,
                         '-d', DB, data=dump)


def fingerprint(cluster):
    return cluster.query('SELECT jsonb_agg(to_jsonb(d) ORDER BY id) FROM customer_data d;')


def prepare(v16_gate):
    for path in ROOTS:
        path.mkdir(mode=0o755)
    for path in (STATE, JOURNAL, POLICY / 'prepared' / RUN, BASE / 'shared/media', BASE / 'shared/private_media'):
        path.mkdir(parents=True, mode=0o755)
    JOURNAL.chmod(0o700)
    write(JOURNAL / 'private.json', '{}', 0o600)
    write(STATE / 'deploy.lock', '')
    write(ETC / 'deploy.conf', '# synthetic fixture only\n')
    for name in ('TOOLING_VERSION', 'rastisi_release.py', 'run_current_job.sh', 'offline_maintenance_guard.py', 'offline_service_gate.py'):
        shutil.copyfile(TOOLS / name, LIB / name)
        (LIB / name).chmod(0o644)
    # Run the controller from a genuinely trusted installed tree, just as on
    # the host. A checkout under /home/runner is intentionally untrusted.
    installed_controls = LIB / 'offline_controls'
    installed_controls.mkdir(mode=0o755)
    for name in ('maintenance_controller.py', 'maintenance_state.py', 'nginx_generation.py',
                 'verify_host_fence.py', 'close_database.sql', 'restore_database.sql'):
        shutil.copyfile(TOOLS / 'offline_controls' / name, installed_controls / name)
        (installed_controls / name).chmod(0o644)
    for release, sha in ((SOURCE_ID, SOURCE), (TARGET_ID, TARGET)):
        directory = BASE / 'releases' / release
        (directory / 'public').mkdir(parents=True)
        write(directory / 'public/index.html', sha)
        # Exact byte length from the incident, using synthetic JSON padding.
        empty = json.dumps({'sha': sha, 'migration_report': ''}).encode()
        metadata = json.dumps({'sha': sha, 'migration_report': 'x' * (42866 - len(empty))}).encode()
        require(len(metadata) == 42866, 'incorrect reproduction length')
        write(directory / 'release.json', metadata)
    write(BASE / 'shared/media/public.txt', b'public synthetic data')
    write(BASE / 'shared/private_media/private.txt', b'private synthetic data', 0o600)
    switch(SOURCE_ID)
    active_record(SOURCE_ID, SOURCE, 'fixture-source')
    for unit in (WEB, *WORKERS):
        start = '/usr/bin/python3 -m http.server 18082 --bind 127.0.0.1 --directory /srv/rastisi/current/public' if unit == WEB else '/usr/bin/sleep infinity'
        write(UNITDIR / unit, f'''[Unit]
Description=Synthetic V17 incident fixture {unit}
[Service]
Type=exec
User=rastisi
Group=rastisi
KillMode=control-group
ExecCondition=/usr/bin/python3 -I {GATE} {unit}
ExecStart={start}
''')
    write(UNITDIR / EDGE, f'''[Unit]
Description=Synthetic loopback nginx edge
[Service]
Type=exec
ExecStart=/usr/sbin/nginx -c {BASE}/edge.conf -g 'daemon off;'
ExecReload=/bin/kill -HUP $MAINPID
''')
    edge_config(False)
    sc('daemon-reload')
    sc('start', WEB, *WORKERS, EDGE)
    wait_for(lambda: status(18083) == '200', 'source not reachable')
    require(page(18083) == SOURCE.encode() and all(active(u) for u in UNITS), 'source services not active')
    require(v16_gate.is_file(), 'missing pinned V16 gate')


def rehearse(v16_gate, primary, scratch):
    # Import the real candidate controller; only external host observations and
    # connection endpoints below are fixture adapters, not fake successes.
    sys.path.insert(0, str(LIB / 'offline_controls'))
    import maintenance_controller as m
    primary.start()
    scratch.start()
    primary.create_db()
    scratch.create_db()
    primary.sql('''SET ROLE rastisi_rc_20261111;
CREATE TABLE django_migrations(id serial PRIMARY KEY, app text, name text, applied timestamptz DEFAULT now());
INSERT INTO django_migrations(app,name) VALUES ('stores','0020');
CREATE TABLE customer_data(id integer PRIMARY KEY, store_id integer, domain text, ownership text, payment text, cart text, order_ref text, legacy text);
INSERT INTO customer_data VALUES (1,1,'demo.invalid','proved','pending','cart-1','order-1','obsolete'),(2,2,'retired.invalid','retired','succeeded','cart-2',NULL,'obsolete');
RESET ROLE;''')
    original_rows = fingerprint(primary)
    preserved_rows = primary.query('SELECT jsonb_agg(jsonb_build_array(id,store_id,domain,ownership,payment,cart,order_ref) ORDER BY id) FROM customer_data;')
    media = {p: digest(p) for p in (BASE / 'shared/media/public.txt', BASE / 'shared/private_media/private.txt')}
    lock = STATE / 'deploy.lock'
    inv = {'run_id': RUN, 'source': SOURCE, 'target': TARGET, 'release': TARGET_ID,
           'lock_identity': m.state.identity(lock), 'tooling_version': (LIB / 'TOOLING_VERSION').read_text().strip(),
           'guard_digests': {n: digest(LIB / n) for n in ('rastisi_release.py', 'run_current_job.sh', 'offline_maintenance_guard.py', 'offline_service_gate.py')},
           'public_hosts': ['fixture.invalid']}
    c = m.Controller(inv, 'c' * 64)
    preflight_args = ('/usr/sbin/runuser', '-u', 'rastisi', '--', '/usr/bin/python3', '-I', GATE,
                      '--preflight', RUN, TARGET_ID, TARGET, SOURCE_ID, SOURCE)
    require(cmd(*preflight_args, check=False).returncode != 0, '0700 traversal unexpectedly allowed')
    # Actual controller preflight must repair traversal without leaking private files.
    c.preflight_service_access(SOURCE_ID)
    require(stat.S_IMODE(JOURNAL.stat().st_mode) == 0o711, 'journal not traverse-only')
    require(cmd('/usr/sbin/runuser', '-u', 'rastisi', '--', '/usr/bin/cat', JOURNAL / 'private.json', check=False).returncode != 0,
            'private journal leaked')
    require(cmd('/usr/sbin/runuser', '-u', 'rastisi', '--', '/usr/bin/ls', JOURNAL, check=False).returncode != 0,
            'journal directory became listable')
    meta = BASE / 'releases' / TARGET_ID / 'release.json'
    raw = meta.read_bytes()
    record(meta, {'sha': TARGET, 'padding': 'x' * 1048576})
    with c.lock():
        refuse(lambda: m.state.publish_marker_locked(POLICY, run=RUN, release=TARGET_ID, target=TARGET,
                   preconditions=lambda _: (c.preflight_service_access(SOURCE_ID) or True)), m.GatePreflightError)
    require(not (POLICY / 'closed.json').exists() and page(18083) == SOURCE.encode() and all(active(u) for u in UNITS),
            'failed preflight interrupted source')
    write(meta, raw)
    print('PASS real identity, 0700 traversal, private journal and oversized preflight refusal with source online')

    def sql_adapter(_self, sql):
        return json.loads(primary.query(sql))

    def physical_verify(run, digest_value, phase_name):
        require(run == RUN and digest_value == c.digest, 'fixture observation binding')
        require(status(18083) == '503' and all(not active(u) for u in WORKERS), 'writers/edge not fenced')
        require(active(WEB) == (phase_name == 'before-reopen'), 'incorrect web fence')
        require(c.database_acl() == 'closed', 'database ACL not fenced')
        require(primary.query('SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()') == '0',
                'database not idle')
        return {'run_id': run, 'inventory_sha256': digest_value, 'phase': phase_name,
                'edge_fenced': True, 'other_writers_fenced': True}

    real_command = m.command
    def command_adapter(*args, **kw):
        # Redirect only the controller's exact fixture database SQL invocation.
        if args[:5] == ('/usr/sbin/runuser', '-u', 'postgres', '--', '/usr/bin/psql'):
            require(args[5:] == ('-X', '-v', 'ON_ERROR_STOP=1', '-d', DB), 'unexpected SQL command')
            return primary.sql(kw['data'].decode()).stdout
        return real_command(*args, **kw)

    with patch.object(m.observe.Observer, 'sql', sql_adapter), patch.object(m, 'command', command_adapter):
        c.installed_guards()
        require(c.database_acl() == 'original', 'initial ACL differs')
        c.record('baseline', source_release=SOURCE_ID, migration_sha256=c.migration_fingerprint())
        with c.lock():
            m.state.publish_marker_locked(POLICY, run=RUN, release=TARGET_ID, target=TARGET,
                preconditions=lambda _: (c.preflight_service_access(SOURCE_ID) or True))
        c.record('closing')
        edge_config(True)
        sc('stop', *WORKERS, WEB)
        primary.sql((TOOLS / 'offline_controls/close_database.sql').read_text())
        require(c.database_acl() == 'closed', 'real ACL close failed')
        require(sc('start', *WORKERS, WEB).returncode == 0 and not any(active(u) for u in (WEB, *WORKERS)),
                'closed services not fenced')

        def timed_out(*_):
            # Genuine subprocess timeout injected at the read-only observer boundary.
            subprocess.run(['/usr/bin/sleep', '1'], timeout=0.05, check=True)

        with patch.object(m.observe, 'verify', side_effect=timed_out) as observe:
            refuse(c.verify_closed, subprocess.TimeoutExpired)
            require(observe.call_count == 2, 'observation retry unbounded')
        require(not (JOURNAL / 'fenced.json').exists() and status(18083) == '503', 'timeout incorrectly marked fenced')
        with patch.object(m.observe, 'verify', side_effect=physical_verify):
            c.recover_close()
            c.recover_close()  # idempotent journal milestone, no service replay
        require((JOURNAL / 'fenced.json').is_file(), 'close recovery milestone missing')
        print('PASS real nginx 503, service fence, PostgreSQL ACL, bounded timeout and locked close recovery')

        dump = primary.dump()
        scratch.restore(dump)
        require(fingerprint(scratch) == original_rows and scratch.query('SELECT count(*) FROM django_migrations') == '1',
                'independent restore mismatch')
        require(primary.data != scratch.data and primary.socket != scratch.socket, 'scratch not independent')
        # Commit an intentionally partial schema change in scratch, as with a
        # non-atomic migration. The primary is still the exact pre-window source.
        scratch.sql('ALTER TABLE customer_data DROP COLUMN legacy;')
        refuse(lambda: scratch.sql('SELECT missing_column FROM customer_data;'), RuntimeError)
        require(scratch.query('SELECT count(*) FROM django_migrations') == '1' and fingerprint(primary) == original_rows,
                'partial migration test crossed isolation boundary')
        # Verify the original dump again in a separate database on scratch only.
        scratch.sql('CREATE DATABASE restored_again OWNER rastisi_rc_20261111;', 'postgres')
        scratch.as_postgres(PG / 'pg_restore', '--exit-on-error', '-h', scratch.socket, '-p', scratch.port,
                            '-d', 'restored_again', data=dump)
        require(scratch.query('SELECT jsonb_agg(to_jsonb(d) ORDER BY id) FROM customer_data d;', 'restored_again') == original_rows,
                'recovery snapshot did not restore original schema/data')
        print('PASS exact dump and independent restore, partial schema failure and verified recovery copy')

        # Synthetic committed migration on the primary test cluster only. The
        # real release-engine tests in the workflow cover its approval/state machine.
        primary.sql("BEGIN; ALTER TABLE customer_data DROP COLUMN legacy; INSERT INTO django_migrations(app,name) VALUES ('stores','0035'); COMMIT;")
        refuse(c.abort_proof)  # real ledger differs: ordinary abort is no longer safe
        phase('offline-verify')
        switch(TARGET_ID)
        write(GATE, v16_gate.read_bytes())
        sc('start', WEB)
        require(not active(WEB) and status(18083) == '503', 'V16 incident was not reproduced')
        print('PASS reproduced V16 42,866-byte metadata refusal; systemctl success did not mean service active')
        write(GATE, (TOOLS / 'offline_service_gate.py').read_bytes())
        c.installed_guards()
        # Verify the successful-path fixture before reopening. V16's skip
        # was reproduced at the service boundary, not by running the engine.
        require(primary.query('SELECT jsonb_agg(jsonb_build_array(id,store_id,domain,ownership,payment,cart,order_ref) ORDER BY id) FROM customer_data;') == preserved_rows,
                'customer/payment/cart rows changed')
        require(primary.query('SELECT count(*) FROM django_migrations') == '2', 'migration ledger mismatch')
        require(all(digest(p) == expected for p, expected in media.items()), 'media changed')
        sc('start', WEB)
        wait_for(lambda: status(18082) == '200', 'corrected gate did not start new web')
        require(active(WEB) and page(18082) == TARGET.encode() and status(18083) == '503', 'wrong local target or edge open')
        sc('start', *WORKERS)
        require(not any(active(u) for u in WORKERS), 'workers started before resume')
        active_record(TARGET_ID, TARGET, RUN)
        (STATE / 'in_progress.json').unlink()
        # Run the real resume component with loopback-only probe/edge adapters.
        # It writes the real permit, starts actual units, restores real ACL and
        # clears its own marker only after all of these are proven.
        def probe(host):
            port = 18082 if host == 'rastisi.ir' else 18083
            require(page(port) == TARGET.encode(), 'resume probe returned wrong release')
        with c.lock(), patch.object(m.observe, 'verify', side_effect=physical_verify), \
             patch.object(c, 'probe_local', side_effect=probe), patch.object(c, 'restore_edge', side_effect=lambda: edge_config(False)):
            c.resume('reopen', c.idle_state(TARGET, TARGET_ID, RUN))
        require(not (POLICY / 'closed.json').exists() and c.database_acl() == 'original', 'resume did not restore fence state')
        require(page(18083) == TARGET.encode() and all(active(u) for u in UNITS), 'new services not publicly reachable on fixture edge')
        require(all(digest(p) == expected for p, expected in media.items()) and m.state.identity(lock) == inv['lock_identity'],
                'media or lock identity changed')
        require(primary.query('SELECT jsonb_agg(jsonb_build_array(id,store_id,domain,ownership,payment,cart,order_ref) ORDER BY id) FROM customer_data;') == preserved_rows,
                'data changed during resume')
        print('PASS V17 real service start, worker fence, resume permit, ACL restoration, nginx reopen and preserved fixture data')

        # A separate generation tests the post-migration incident. Never
        # clear INCIDENT, replay migrations, or reopen this failed generation.
        run2 = '20261228T120200Z-' + 'f' * 32
        sha2 = 'd' * 40
        release2 = '20261228T120200Z-' + sha2[:12]
        journal2 = POLICY / 'runs' / run2
        journal2.mkdir(mode=0o700)
        (POLICY / 'prepared' / run2).mkdir()
        dest2 = BASE / 'releases' / release2
        (dest2 / 'public').mkdir(parents=True)
        write(dest2 / 'public/index.html', sha2)
        record(dest2 / 'release.json', {'sha': sha2})
        c2 = m.Controller(inv | {'run_id': run2, 'source': TARGET, 'target': sha2, 'release': release2}, 'd' * 64)
        c2.record('baseline', source_release=TARGET_ID, migration_sha256=c2.migration_fingerprint())
        with c2.lock():
            m.state.publish_marker_locked(POLICY, run=run2, release=release2, target=sha2,
                preconditions=lambda _: (c2.preflight_service_access(TARGET_ID) or True))
        c2.record('closing')
        edge_config(True)
        sc('stop', *WORKERS, WEB)
        primary.sql((TOOLS / 'offline_controls/close_database.sql').read_text())
        # Non-atomic migration on the synthetic primary, with recorder intact.
        primary.sql('CREATE TABLE partial_change_fixture(id integer);')
        refuse(lambda: primary.sql('SELECT missing_column FROM partial_change_fixture;'), RuntimeError)
        require(primary.query('SELECT count(*) FROM django_migrations') == '2', 'failed migration incorrectly recorded')
        phase('offline-migrate', release2, run2)
        record(STATE / 'INCIDENT', {'run_id': run2, 'reason': 'synthetic partial migration failure'})
        refuse(c2.abort_proof)
        # Even with a target link, the actual guard refuses all starts.
        switch(release2)
        phase('offline-verify', release2, run2)
        sc('start', WEB, *WORKERS)
        require(not any(active(u) for u in (WEB, *WORKERS)) and status(18083) == '503'
                and (POLICY / 'closed.json').exists() and (STATE / 'INCIDENT').exists(),
                'incident did not retain the maintenance fence')
        require(primary.query('SELECT jsonb_agg(jsonb_build_array(id,store_id,domain,ownership,payment,cart,order_ref) ORDER BY id) FROM customer_data;') == preserved_rows,
                'failed-generation data changed')
        print('PASS separate real partial migration incident retains marker, blocks unsafe abort and every service start')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v16-gate', required=True, type=Path)
    args = parser.parse_args()
    require(os.geteuid() == 0 and os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and Path('/proc/1/comm').read_text().strip() == 'systemd',
            'only a disposable GitHub-hosted systemd VM may run this fixture')
    require(all(not p.exists() and not p.is_symlink() for p in ROOTS), 'existing RastiSi installation; refusing')
    require(all(sc('show', u, '-p', 'LoadState', '--value', check=False).stdout.strip() == b'not-found' for u in UNITS),
            'existing service; refusing')
    require(all(not (UNITDIR / u).exists() and not (UNITDIR / u).is_symlink() for u in UNITS), 'existing unit files; refusing')
    try:
        pwd.getpwnam('rastisi')
    except KeyError:
        pass
    else:
        raise AssertionError('existing application user; refusing')
    # The runner is disposable. Only stop units/clusters created by this test;
    # retain logs and synthetic evidence until the VM is discarded.
    primary, scratch = Cluster('primary-ci', 55432), Cluster('scratch-ci', 55433)
    cmd('/usr/sbin/useradd', '--system', '--user-group', '--no-create-home', 'rastisi')
    try:
        prepare(args.v16_gate)
        rehearse(args.v16_gate, primary, scratch)
        print('OFFLINE INCIDENT HOST REHEARSAL: PASS (synthetic fixture, not production approval)')
    finally:
        for unit in UNITS:
            sc('stop', unit, check=False)
        primary.stop()
        scratch.stop()


if __name__ == '__main__':
    main()
