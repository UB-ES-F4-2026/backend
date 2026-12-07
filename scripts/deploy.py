#!/usr/bin/env python3
"""Installed on the server; updates images and feature flags only, never Compose or the host.

    deploy.py <component> <image> <revision> <sequence> [--environment E]   (CI)
    deploy.py flag <name> <on|off|developers|0-100|default> [--environment E]
    deploy.py rollback <backend|frontend> [--restore-database] [--environment E]
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.request

KEYS = {'backend': 'BACKEND_IMAGE', 'frontend': 'WEB_IMAGE'}
# Cada entorn té la seva carpeta, projecte Compose, .env i fitxers Compose.
# Staging afegeix compose.staging.yaml com a override de compose.production.yaml.
ENVIRONMENTS = {
    'production': {'root': Path('/app/fintech'), 'project': 'fintech-prod', 'env': '.env.production',
                   'compose': ('compose.production.yaml',)},
    'staging': {'root': Path('/app/fintech-staging'), 'project': 'fintech-staging', 'env': '.env.staging',
                'compose': ('compose.production.yaml', 'compose.staging.yaml')},
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate(component, image, revision, sequence):
    require(component in KEYS, 'Unknown component')
    require(re.fullmatch(r'ghcr.io/ub-es-f4-2026/' + component + r'@sha256:[a-f0-9]{64}', image), 'Invalid image digest')
    require(re.fullmatch(r'[a-f0-9]{40}', revision), 'Invalid commit')
    require(sequence > 0, 'Invalid workflow sequence')


def images(text):
    result = {}
    for key in KEYS.values():
        matches = re.findall(r'^' + key + r'=(.+)$', text, re.M)
        require(len(matches) == 1, 'Expected exactly one ' + key)
        result[key] = matches[0]
    return result


def replace_image(text, component, image):
    images(text)
    return re.sub(r'^' + KEYS[component] + r'=.+$', KEYS[component] + '=' + image, text, flags=re.M)


def run(args, *, output=None, input_path=None, timeout=300):
    # Never echo subprocess output: configuration, migrations and DB tools may
    # include credentials or row contents in errors. Diagnose privately on host.
    with (open(input_path, 'rb') if input_path else open(os.devnull, 'rb')) as stdin:
        result = subprocess.run(args, stdin=stdin,
                                stdout=output or subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, check=False)
    require(result.returncode == 0, 'Command failed: ' + args[0] + ' (output withheld)')
    return result.stdout.decode() if output is None else ''


# Replaces the whole database with a dump in ONE transaction: if pg_restore or any statement
# fails, psql rolls everything back and the database stays as it was. Objects created after the
# dump (new tables of a newer migration) disappear with the schema, so the next deploy can
# migrate again. If pg_restore fails midway, the RAISE makes psql abort instead of committing
# a partial restore.
RESTORE_SCRIPT = (
    '{ printf "DROP SCHEMA public CASCADE;\\nCREATE SCHEMA public;\\n"; '
    'pg_restore --no-owner --no-privileges -f - '
    '|| printf "DO \\$\\$ BEGIN RAISE EXCEPTION \'pg_restore failed\'; END \\$\\$;\\n"; } '
    '| psql -X -q -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
)


def backup_database(dc, path):
    """Private custom-format dump of the project database, checked to be a readable archive."""
    with path.open('xb') as backup:
        run(dc + ['exec', '-T', 'db', 'sh', '-c',
                  'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'], output=backup)
    require(path.stat().st_size > 0, 'Empty database backup')
    check_archive(dc, path)


def check_archive(dc, path):
    # Check the archive structure, not a substitute for a restore drill.
    with path.open('rb') as backup:
        result = subprocess.run(dc + ['exec', '-T', 'db', 'pg_restore', '--list'],
                                stdin=backup, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        require(result.returncode == 0, 'Backup archive validation failed')


def restore_database(dc, path):
    run(dc + ['exec', '-T', 'db', 'sh', '-c', RESTORE_SCRIPT], input_path=path, timeout=1800)


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def http_checks(port):
    for route in ('/', '/api/health', '/api/opportunities'):
        with urllib.request.urlopen('http://127.0.0.1:' + port + route, timeout=10) as response:
            require(response.status == 200, 'HTTP check failed')
            if route == '/api/health':
                data = json.load(response)
                require(data.get('database') == 'ok' and data.get('status') == 'ok', 'Database health failed')


FLAG_NAME = re.compile(r'[a-z][a-z0-9_]{0,63}')
FLAG_VALUE = re.compile(r'on|off|developers|default|100|[1-9]?[0-9]')


def set_flag_value(text, name, value):
    """Return the env text with one FEATURE_FLAGS entry changed, and that entry's old value.

    `default` removes the entry, so the flag falls back to the default declared in code.
    """
    require(FLAG_NAME.fullmatch(name), 'Invalid flag name')
    require(FLAG_VALUE.fullmatch(value), 'Invalid flag value')
    lines = re.findall(r'^FEATURE_FLAGS=(.*)$', text, re.M)
    require(len(lines) <= 1, 'Expected at most one FEATURE_FLAGS')
    entries = {}
    for part in filter(None, (part.strip() for part in (lines[0] if lines else '').split(','))):
        key, separator, current = part.partition('=')
        require(separator and FLAG_NAME.fullmatch(key.strip()), 'Invalid FEATURE_FLAGS entry')
        entries[key.strip()] = current.strip()
    previous = entries.get(name)
    if value == 'default':
        entries.pop(name, None)
    else:
        entries[name] = value
    line = 'FEATURE_FLAGS=' + ','.join(key + '=' + current for key, current in entries.items())
    if lines:
        return re.sub(r'^FEATURE_FLAGS=.*$', lambda _: line, text, flags=re.M), previous
    return text + ('' if text.endswith('\n') or not text else '\n') + line + '\n', previous


def web_port(text):
    port = re.findall(r'^WEB_PORT=(\d+)$', text, re.M)
    require(len(port) == 1 and 1 <= int(port[0]) <= 65535, 'Invalid WEB_PORT')
    return port[0]


def compose_base(root, settings, env):
    command = ['docker', 'compose', '-p', settings['project'], '--env-file', str(env)]
    for name in settings['compose']:
        command += ['-f', str(root / name)]
    return command


def check_services(dc_base, project):
    for service in ('db', 'backend', 'caddy'):
        ids = run(dc_base + ['ps', '-q', service]).split()
        require(len(ids) == 1, 'Expected running project service: ' + service)
        info = json.loads(run(['docker', 'inspect', '--format', '{{json .Config.Labels}}', ids[0]]))
        require(info.get('com.docker.compose.project') == project and info.get('com.docker.compose.service') == service, 'Wrong project/service')
        health = run(['docker', 'inspect', '--format', '{{.State.OOMKilled}} {{.State.Health.Status}}', ids[0]]).strip()
        require(health == 'false healthy', 'Unhealthy/OOM service; diagnose before deploying: ' + service)


def start_and_check(dc, component, port):
    service = 'backend' if component == 'backend' else 'caddy'
    print('Starting ' + service, flush=True)
    run(dc + ['up', '-d', '--no-deps', '--wait', '--wait-timeout', '180', service])
    # Retry briefly while the proxy reconnects to a replaced backend.
    for attempt in range(12):
        try:
            http_checks(port)
            return
        except Exception:
            if attempt == 11:
                raise
            time.sleep(2)


def compose_sha256(root, files):
    digest = hashlib.sha256()
    for name in files:
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


def deploy(root, component, image, revision, sequence, environment='production'):
    validate(component, image, revision, sequence)
    require(environment in ENVIRONMENTS, 'Unknown environment')
    settings = ENVIRONMENTS[environment]
    project = settings['project']
    marker = root / 'DEPLOYMENT_BLOCKED.json'
    require(not marker.exists(), 'Previous deployment interrupted/failed; inspect DEPLOYMENT_BLOCKED.json before continuing')
    env = root / settings['env']
    text = env.read_text()
    previous = images(text)
    manifest = root / 'release-current.json'
    state = json.loads(manifest.read_text()) if manifest.exists() else {'sequences': {}}
    if sequence <= state['sequences'].get(component, 0):
        print('Skipped: this workflow is already deployed or older than the deployed release')
        return
    port = web_port(text)
    dc_base = compose_base(root, settings, env)
    run(dc_base + ['config', '--quiet'])
    check_services(dc_base, project)
    require(shutil.disk_usage(root).free > 1024**3, 'Less than 1 GiB free disk space')
    run(['docker', 'pull', image], timeout=600)
    label = run(['docker', 'image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.revision"}}', image]).strip()
    require(label == revision, 'Image revision does not match tested commit')
    candidate = root / '.env.candidate'
    candidate.write_text(replace_image(text, component, image))
    candidate.chmod(0o600)
    dc = dc_base.copy()
    dc[dc.index(str(env))] = str(candidate)
    run(dc + ['config', '--quiet'])
    release_id = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + component + '-' + str(sequence)
    archive = root / 'releases' / release_id
    archive.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(env, archive / 'previous.env')
    record = {'release': release_id, 'component': component, 'commit': revision,
              'previous': previous, 'images': images(candidate.read_text()),
              'compose_sha256': compose_sha256(root, settings['compose']),
              'sequences': {**state['sequences'], component: sequence}, 'status': 'in_progress'}
    write_json(archive / 'release.json', record)
    # Persist before any service mutation. A killed runner cannot silently unlock
    # an incomplete release for the next deployment.
    write_json(marker, record)
    try:
        if component == 'backend':
            print('Stopping backend; taking a private database backup', flush=True)
            run(dc_base + ['stop', 'backend'])
            backup_database(dc_base, archive / 'database.dump')
            print('Applying migrations', flush=True)
            run(dc + ['run', '--rm', '-T', '--interactive=false', '--no-deps', 'migrate'])
        start_and_check(dc, component, port)
        candidate.replace(env)
        record['status'] = 'success'
        write_json(archive / 'release.json', record)
        write_json(manifest, record)
        marker.unlink()
        print('Deployment healthy: ' + release_id)
    except BaseException:
        record['status'] = 'failed_or_interrupted'
        write_json(marker, record)
        write_json(archive / 'release.json', record)
        raise


def apply_env_change(root, settings, env, new_text, component, record, before_start=None):
    """Recreate one service with a changed .env; keep the old .env until checks pass.

    `before_start(archive, dc)` runs after the marker is written and before the service starts:
    a failure there also leaves the environment blocked.
    """
    port = web_port(new_text)
    candidate = root / '.env.candidate'
    candidate.write_text(new_text)
    candidate.chmod(0o600)
    dc = compose_base(root, settings, candidate)
    run(dc + ['config', '--quiet'])
    release_id = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + record['kind'] + '-' + component
    archive = root / 'releases' / release_id
    archive.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(env, archive / 'previous.env')
    record = {'release': release_id, 'component': component, **record, 'status': 'in_progress'}
    write_json(archive / 'release.json', record)
    marker = root / 'DEPLOYMENT_BLOCKED.json'
    write_json(marker, record)
    try:
        if before_start:
            before_start(archive, dc)
        start_and_check(dc, component, port)
        candidate.replace(env)
        record['status'] = 'success'
        write_json(archive / 'release.json', record)
        marker.unlink()
    except BaseException:
        record['status'] = 'failed_or_interrupted'
        write_json(marker, record)
        write_json(archive / 'release.json', record)
        raise
    return record


def set_flag(root, name, value, environment='production'):
    """Kill switch / rollout: change one feature flag and recreate the backend with the same image."""
    require(environment in ENVIRONMENTS, 'Unknown environment')
    settings = ENVIRONMENTS[environment]
    require(not (root / 'DEPLOYMENT_BLOCKED.json').exists(),
            'Previous operation interrupted/failed; inspect DEPLOYMENT_BLOCKED.json before continuing')
    env = root / settings['env']
    text = env.read_text()
    new_text, previous = set_flag_value(text, name, value)
    if new_text == text:
        print('Unchanged: ' + name + ' is already ' + value)
        return
    dc_base = compose_base(root, settings, env)
    run(dc_base + ['config', '--quiet'])
    check_services(dc_base, settings['project'])
    record = apply_env_change(root, settings, env, new_text, 'backend',
                              {'kind': 'flag', 'flag': name, 'value': value, 'previous_value': previous})
    print('Feature flag ' + name + ': ' + str(previous) + ' -> ' + value + ' (' + record['release'] + ')')


def last_image_change(root, component):
    """Last successful image change (deploy or rollback) of one component, from releases/."""
    records = []
    for path in sorted((root / 'releases').glob('*/release.json')):
        record = json.loads(path.read_text())
        if (record.get('component') == component and record.get('kind', 'deploy') in ('deploy', 'rollback')
                and record.get('status') == 'success'):
            records.append(record)
    require(records, 'No successful release recorded for ' + component + '; nothing to roll back')
    return records[-1]


def rollback(root, component, environment='production', restore_database_dump=False):
    """Put back the image that ran before the last change of one component (or before the failed one).

    By default only that component's image changes: migrations stay applied, so it relies on the
    previous image working with the current schema. Feature flags and secrets in the .env are kept.
    Running it twice undoes the first rollback.

    With `restore_database_dump` (backend only), the database also goes back to the dump taken just
    before the deployment being undone: everything written since then is lost. The current database
    is dumped first (`before-restore.dump` in the rollback's release folder) and the restore runs in
    one transaction.
    """
    require(environment in ENVIRONMENTS, 'Unknown environment')
    require(component in KEYS, 'Unknown component')
    settings = ENVIRONMENTS[environment]
    key = KEYS[component]
    marker = root / 'DEPLOYMENT_BLOCKED.json'
    manifest = root / 'release-current.json'
    env = root / settings['env']
    text = env.read_text()
    current = images(text)
    if marker.exists():
        # A failed operation keeps the old .env: put its previous image back. Only for the same
        # component and an image change; anything else must be inspected by hand first.
        last = json.loads(marker.read_text())
        require(last.get('kind', 'deploy') in ('deploy', 'rollback') and last.get('component') == component,
                'Environment blocked by another operation; inspect DEPLOYMENT_BLOCKED.json before continuing')
    else:
        last = last_image_change(root, component)
        # The .env must still hold what that release installed; otherwise someone changed it by hand.
        require(current.get(key) == last['images'][key],
                'Current ' + key + ' does not match the last recorded release; inspect it by hand')
    target = last['previous'][key]
    require(re.fullmatch(r'ghcr.io/ub-es-f4-2026/' + component + r'@sha256:[a-f0-9]{64}', target),
            'Recorded previous image is not a digest')
    details = {'kind': 'rollback', 'rolled_back': last['release'], 'previous': current,
               'images': {**current, key: target}}
    before_start = None
    if restore_database_dump:
        require(component == 'backend', 'Only the backend has a database to restore')
        # Only a deployment took a dump before changing the schema; undoing a rollback has none.
        require(last.get('kind', 'deploy') == 'deploy', 'The last backend change was not a deployment; no dump to restore')
        source = root / 'releases' / last['release'] / 'database.dump'
        require(source.is_file() and source.stat().st_size > 0, 'No database dump recorded for ' + last['release'])
        details['database_restored_from'] = last['release']
        details['safety_backup'] = 'before-restore.dump'
        print('Restoring the database to its state before ' + last['release'] +
              '; changes written since then are lost (kept in before-restore.dump).', flush=True)

        def before_start(archive, dc):
            run(dc + ['stop', 'backend'])
            backup_database(dc, archive / 'before-restore.dump')
            check_archive(dc, source)
            restore_database(dc, source)
    elif component == 'backend':
        print('Note: migrations are not reverted; the previous backend runs on the current schema.', flush=True)
    record = apply_env_change(root, settings, env, replace_image(text, component, target), component,
                              details, before_start)
    state = json.loads(manifest.read_text()) if manifest.exists() else {'sequences': {}}
    # Sequences stay: a newer CI run may still deploy over the rollback; an older one may not.
    write_json(manifest, {**record, 'sequences': state.get('sequences', {})})
    print('Rolled back ' + component + ' to ' + target + ' (' + record['release'] + ')')


def parse_args(argv):
    environment = {'choices': ENVIRONMENTS, 'default': 'production'}
    if argv[:1] == ['flag']:
        parser = argparse.ArgumentParser(prog='deploy.py flag')
        parser.add_argument('name')
        parser.add_argument('value')
        parser.add_argument('--environment', **environment)
        return 'flag', parser.parse_args(argv[1:])
    if argv[:1] == ['rollback']:
        parser = argparse.ArgumentParser(prog='deploy.py rollback')
        parser.add_argument('component', choices=KEYS)
        parser.add_argument('--restore-database', action='store_true',
                            help='also restore the dump taken before the deployment being undone (data loss)')
        parser.add_argument('--environment', **environment)
        return 'rollback', parser.parse_args(argv[1:])
    parser = argparse.ArgumentParser()
    parser.add_argument('component', choices=KEYS)
    parser.add_argument('image')
    parser.add_argument('revision')
    parser.add_argument('sequence', type=int)
    parser.add_argument('--environment', **environment)
    return 'deploy', parser.parse_args(argv)


def main():
    import fcntl  # Linux server; helpers remain testable on Windows.
    command, args = parse_args(sys.argv[1:])
    root = ENVIRONMENTS[args.environment]['root']
    os.umask(0o077)
    # Compose must not receive stale image overrides from the caller's shell.
    for key in ('BACKEND_IMAGE', 'WEB_IMAGE', 'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PASSWORD', 'WEB_PORT',
                'FEATURE_FLAGS', 'FEATURE_DEVELOPERS'):
        os.environ.pop(key, None)
    with (root / '.deploy.lock').open('a') as lock:
        deadline = time.monotonic() + 900
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < deadline, 'Timed out waiting for another deployment')
                time.sleep(2)
        if command == 'flag':
            set_flag(root, args.name, args.value, args.environment)
        elif command == 'rollback':
            rollback(root, args.component, args.environment, args.restore_database)
        else:
            deploy(root, args.component, args.image, args.revision, args.sequence, args.environment)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Operation stopped. Inspect project state and release records on server; '
              'to restore the previous image run: deploy.py rollback <component> --environment <env>', file=sys.stderr)
        sys.exit(1)
