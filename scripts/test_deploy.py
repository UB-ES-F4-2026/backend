"""Offline deployment tests. No Docker, SSH or production data is used."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('deploy', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
SHA = 'a' * 40


def image(component, char='b'):
    return 'ghcr.io/ub-es-f4-2026/' + component + '@sha256:' + char * 64


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.original = ('BACKEND_IMAGE=' + image('backend', 'a') + '\nWEB_IMAGE=' + image('frontend', 'a')
                         + '\nPOSTGRES_PASSWORD=test-only-secret\nWEB_PORT=8080\n')
        (self.root / '.env.production').write_text(self.original)
        (self.root / 'compose.production.yaml').write_text('name: fintech-prod\n')
        self.calls = []
        self.inputs = []
        self.failure = None
        self.project = 'fintech-prod'
        self.addCleanup(patch.stopall)
        patch.object(deploy, 'run', side_effect=self.run_command).start()
        patch.object(deploy, 'http_checks').start()
        # Release ids have one-second resolution; give each operation its own second.
        clock = iter(range(1, 10**6))
        patch.object(deploy.time, 'strftime', side_effect=lambda *_: '20260101T%06dZ' % next(clock)).start()
        patch.object(deploy.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)).start()
        patch.object(deploy.shutil, 'disk_usage', return_value=type('Disk', (), {'free': 10 * 1024**3})()).start()

    def run_command(self, args, **kwargs):
        self.calls.append(args)
        if kwargs.get('input_path'):
            self.inputs.append(Path(kwargs['input_path']))
        if self.failure and self.failure in args:
            raise RuntimeError('Simulated failure')
        if 'ps' in args:
            return args[-1] + '\n'
        if 'inspect' in args and '{{json .Config.Labels}}' in args:
            return json.dumps({'com.docker.compose.project': self.project, 'com.docker.compose.service': args[-1]})
        if '{{.State.OOMKilled}} {{.State.Health.Status}}' in args:
            return 'false healthy\n'
        if 'image' in args and 'inspect' in args:
            return SHA
        if kwargs.get('output'):
            kwargs['output'].write(b'PGDMP-test-archive')
        return ''

    def execute(self, component='backend', sequence=10, environment='production'):
        deploy.deploy(self.root, component, image(component), SHA, sequence, environment)

    def prepare_staging(self):
        (self.root / '.env.production').unlink()
        (self.root / '.env.staging').write_text(self.original.replace('WEB_PORT=8080', 'WEB_PORT=8082'))
        (self.root / 'compose.staging.yaml').write_text('services: {}\n')
        self.project = 'fintech-staging'

    def test_rejects_untrusted_arguments(self):
        for bad in ['latest', image('frontend'), image('backend') + '; echo bad']:
            with self.assertRaises(RuntimeError):
                deploy.validate('backend', bad, SHA, 10)
        with self.assertRaises(RuntimeError):
            deploy.validate('backend', image('backend'), 'bad', 10)

    def test_backend_backup_migration_and_preserves_frontend_and_secrets(self):
        self.execute()
        text = (self.root / '.env.production').read_text()
        self.assertIn('WEB_IMAGE=' + image('frontend', 'a'), text)
        self.assertIn('POSTGRES_PASSWORD=test-only-secret', text)
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        record = json.loads((self.root / 'release-current.json').read_text())
        self.assertEqual(record['images']['BACKEND_IMAGE'], image('backend'))
        self.assertNotIn('test-only-secret', json.dumps(record))
        self.assertEqual(len(list((self.root / 'releases').glob('*/database.dump'))), 1)
        stop = next(i for i, c in enumerate(self.calls) if 'stop' in c)
        backup = next(i for i, c in enumerate(self.calls) if any('pg_dump' in a for a in c))
        migration = next(i for i, c in enumerate(self.calls) if 'migrate' in c)
        start = next(i for i, c in enumerate(self.calls) if 'up' in c)
        self.assertLess(stop, backup)
        self.assertLess(backup, migration)
        self.assertLess(migration, start)
        self.assertIn('--no-deps', self.calls[start])

    def test_frontend_does_not_stop_or_migrate_backend(self):
        self.execute('frontend')
        self.assertFalse(any('stop' in c or 'migrate' in c for c in self.calls))
        self.assertIn('BACKEND_IMAGE=' + image('backend', 'a'), (self.root / '.env.production').read_text())
        self.assertEqual(next(c for c in self.calls if 'up' in c)[-1], 'caddy')

    def test_old_run_cannot_roll_back_new_release(self):
        self.execute()
        self.calls.clear()
        self.execute(sequence=9)
        self.assertEqual(self.calls, [])

    def test_front_and_back_preserve_each_others_sequence(self):
        self.execute()
        self.execute('frontend', 2)
        record = json.loads((self.root / 'release-current.json').read_text())
        self.assertEqual(record['sequences'], {'backend': 10, 'frontend': 2})
        self.assertEqual(record['images']['BACKEND_IMAGE'], image('backend'))

    def test_failed_migration_blocks_following_deployments(self):
        self.failure = 'migrate'
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertEqual((self.root / '.env.production').read_text(), self.original)
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        self.assertFalse(any('up' in c for c in self.calls))
        self.calls.clear()
        with self.assertRaises(RuntimeError):
            self.execute('frontend')
        self.assertEqual(self.calls, [])

    def test_failed_pull_does_not_stop_service(self):
        self.failure = 'pull'
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertFalse(any('stop' in c for c in self.calls))
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())

    def test_wrong_project_refused(self):
        self.project = 'another-project'
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_duplicate_env_key_refused(self):
        with self.assertRaises(RuntimeError):
            deploy.replace_image(self.original + 'BACKEND_IMAGE=bad\n', 'backend', image('backend'))

    def test_backup_failure_never_runs_migrations(self):
        self.failure = 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertFalse(any('migrate' in c for c in self.calls))
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())

    def test_http_failure_does_not_commit_release(self):
        with patch.object(deploy, 'http_checks', side_effect=RuntimeError('HTTP failure')), patch.object(deploy.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                self.execute('frontend')
        self.assertFalse((self.root / 'release-current.json').exists())
        self.assertEqual((self.root / '.env.production').read_text(), self.original)
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())

    def test_production_compose_command_unchanged(self):
        self.execute()
        base = ['docker', 'compose', '-p', 'fintech-prod', '--env-file', str(self.root / '.env.production'),
                '-f', str(self.root / 'compose.production.yaml')]
        self.assertEqual(self.calls[0], base + ['config', '--quiet'])
        record = json.loads((self.root / 'release-current.json').read_text())
        expected = hashlib.sha256((self.root / 'compose.production.yaml').read_bytes()).hexdigest()
        self.assertEqual(record['compose_sha256'], expected)

    def test_staging_uses_own_project_env_and_override(self):
        self.prepare_staging()
        self.execute(environment='staging')
        base = ['docker', 'compose', '-p', 'fintech-staging', '--env-file', str(self.root / '.env.staging'),
                '-f', str(self.root / 'compose.production.yaml'), '-f', str(self.root / 'compose.staging.yaml')]
        self.assertEqual(self.calls[0], base + ['config', '--quiet'])
        self.assertFalse(any('fintech-prod' in c for c in self.calls))
        self.assertFalse((self.root / '.env.production').exists())
        self.assertIn('BACKEND_IMAGE=' + image('backend'), (self.root / '.env.staging').read_text())
        record = json.loads((self.root / 'release-current.json').read_text())
        expected = hashlib.sha256((self.root / 'compose.production.yaml').read_bytes()
                                  + (self.root / 'compose.staging.yaml').read_bytes()).hexdigest()
        self.assertEqual(record['compose_sha256'], expected)

    def test_staging_refuses_production_containers(self):
        self.prepare_staging()
        self.project = 'fintech-prod'
        with self.assertRaises(RuntimeError):
            self.execute(environment='staging')
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_unknown_environment_refused(self):
        with self.assertRaises(RuntimeError):
            self.execute(environment='preproduction')
        self.assertEqual(self.calls, [])

    def test_wrong_image_revision_refused_before_mutation(self):
        with self.assertRaises(RuntimeError):
            deploy.deploy(self.root, 'backend', image('backend'), 'c' * 40, 10)
        self.assertFalse(any('stop' in c for c in self.calls))


class FlagValueTests(unittest.TestCase):
    def test_adds_updates_and_removes_entries_keeping_the_rest(self):
        text = 'WEB_PORT=8080\n'
        text, previous = deploy.set_flag_value(text, 'demo_banner', 'developers')
        self.assertEqual((text, previous), ('WEB_PORT=8080\nFEATURE_FLAGS=demo_banner=developers\n', None))
        text, _ = deploy.set_flag_value(text, 'other', '10')
        text, previous = deploy.set_flag_value(text, 'demo_banner', 'on')
        self.assertEqual(previous, 'developers')
        self.assertIn('FEATURE_FLAGS=demo_banner=on,other=10\n', text)
        text, previous = deploy.set_flag_value(text, 'other', 'default')
        self.assertEqual(previous, '10')
        self.assertIn('FEATURE_FLAGS=demo_banner=on\n', text)
        self.assertEqual(text.count('FEATURE_FLAGS='), 1)

    def test_rejects_untrusted_names_values_and_duplicates(self):
        for name, value in [('Demo', 'on'), ('demo;rm', 'on'), ('demo', '101'), ('demo', 'yes'), ('demo', 'on\nX=1')]:
            with self.subTest(name=name, value=value), self.assertRaises(RuntimeError):
                deploy.set_flag_value('', name, value)
        with self.assertRaises(RuntimeError):
            deploy.set_flag_value('FEATURE_FLAGS=a=on\nFEATURE_FLAGS=b=on\n', 'a', 'off')
        with self.assertRaises(RuntimeError):
            deploy.set_flag_value('FEATURE_FLAGS=a\n', 'a', 'off')


class FlagAndRollbackTests(DeploymentTests):
    def env(self):
        return (self.root / '.env.production').read_text()

    def test_flag_recreates_only_backend_with_same_images(self):
        deploy.set_flag(self.root, 'demo_banner', 'off')
        self.assertIn('FEATURE_FLAGS=demo_banner=off\n', self.env())
        self.assertIn('POSTGRES_PASSWORD=test-only-secret', self.env())
        self.assertIn('BACKEND_IMAGE=' + image('backend', 'a'), self.env())
        self.assertFalse(any(word in c for c in self.calls for word in ('stop', 'migrate', 'pull')))
        self.assertEqual(next(c for c in self.calls if 'up' in c)[-1], 'backend')
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        self.assertFalse((self.root / 'release-current.json').exists())
        record = json.loads(next((self.root / 'releases').glob('*-flag-backend/release.json')).read_text())
        self.assertEqual((record['flag'], record['value'], record['previous_value'], record['status']),
                         ('demo_banner', 'off', None, 'success'))
        self.assertNotIn('test-only-secret', json.dumps(record))

    def test_unchanged_flag_does_nothing(self):
        (self.root / '.env.production').write_text(self.original + 'FEATURE_FLAGS=demo_banner=on\n')
        deploy.set_flag(self.root, 'demo_banner', 'on')
        self.assertEqual(self.calls, [])

    def test_failed_flag_change_keeps_env_and_blocks(self):
        with patch.object(deploy, 'http_checks', side_effect=RuntimeError('HTTP failure')), patch.object(deploy.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                deploy.set_flag(self.root, 'demo_banner', 'on')
        self.assertEqual(self.env(), self.original)
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        with self.assertRaises(RuntimeError):
            deploy.set_flag(self.root, 'demo_banner', 'off')

    def test_rollback_restores_previous_image_and_keeps_flags(self):
        self.execute()
        deploy.set_flag(self.root, 'demo_banner', 'on')
        self.calls.clear()
        deploy.rollback(self.root, 'backend')
        self.assertIn('BACKEND_IMAGE=' + image('backend', 'a') + '\n', self.env())
        self.assertIn('FEATURE_FLAGS=demo_banner=on\n', self.env())
        self.assertFalse(any(word in c for c in self.calls for word in ('stop', 'migrate', 'pull')))
        self.assertFalse(any(any('pg_dump' in a for a in c) for c in self.calls))
        self.assertEqual(next(c for c in self.calls if 'up' in c)[-1], 'backend')
        current = json.loads((self.root / 'release-current.json').read_text())
        self.assertEqual(current['kind'], 'rollback')
        self.assertEqual(current['images']['BACKEND_IMAGE'], image('backend', 'a'))
        self.assertEqual(current['sequences'], {'backend': 10})
        # Una execució de CI més nova encara pot desplegar per sobre del rollback.
        self.execute(sequence=11)
        self.assertIn('BACKEND_IMAGE=' + image('backend') + '\n', self.env())

    def test_rollback_recovers_from_a_failed_deployment(self):
        with patch.object(deploy, 'http_checks', side_effect=[RuntimeError('HTTP failure')] * 12), patch.object(deploy.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                self.execute('frontend')
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        deploy.rollback(self.root, 'frontend')
        self.assertEqual(self.env(), self.original)
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        self.assertEqual([c for c in self.calls if 'up' in c][-1][-1], 'caddy')

    def test_rollback_without_release_or_after_failed_flag_is_refused(self):
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend')
        self.execute()
        with patch.object(deploy, 'http_checks', side_effect=RuntimeError('HTTP failure')), patch.object(deploy.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                deploy.set_flag(self.root, 'demo_banner', 'on')
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend')

    def test_rollback_targets_the_requested_component_not_the_last_deployed(self):
        self.execute('backend', sequence=10)
        self.execute('frontend', sequence=11)
        self.calls.clear()
        deploy.rollback(self.root, 'backend')
        self.assertIn('BACKEND_IMAGE=' + image('backend', 'a') + '\n', self.env())
        self.assertIn('WEB_IMAGE=' + image('frontend') + '\n', self.env())
        self.assertEqual([c[-1] for c in self.calls if 'up' in c], ['backend'])

    def test_second_rollback_undoes_the_first(self):
        self.execute()
        deploy.rollback(self.root, 'backend')
        deploy.rollback(self.root, 'backend')
        self.assertIn('BACKEND_IMAGE=' + image('backend') + '\n', self.env())

    def test_rollback_of_a_component_never_deployed_is_refused(self):
        self.execute('backend')
        before = self.env()
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'frontend')
        self.assertEqual(self.env(), before)

    def test_rollback_refuses_when_env_was_changed_by_hand(self):
        self.execute()
        edited = self.env().replace(image('backend'), image('backend', 'c'))
        (self.root / '.env.production').write_text(edited)
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend')
        self.assertEqual(self.env(), edited)

    def test_rollback_refuses_when_another_component_blocked_the_environment(self):
        self.execute('backend', sequence=10)
        with patch.object(deploy, 'http_checks', side_effect=[RuntimeError('HTTP failure')] * 12), patch.object(deploy.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                self.execute('frontend', sequence=11)
        before = self.env()
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend')
        self.assertEqual(self.env(), before)
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())

    def test_rollback_with_database_restore(self):
        self.execute()
        source = next((self.root / 'releases').glob('*-backend-10')) / 'database.dump'
        self.calls.clear()
        deploy.rollback(self.root, 'backend', 'production', True)
        self.assertIn('BACKEND_IMAGE=' + image('backend', 'a') + '\n', self.env())
        # Backend stopped, current DB dumped, then the pre-deploy dump restored, then the old image started.
        steps = [next(i for i, c in enumerate(self.calls) if match(c))
                 for match in (lambda c: 'stop' in c and 'backend' in c,
                               lambda c: any('pg_dump' in a for a in c),
                               lambda c: deploy.RESTORE_SCRIPT in c,
                               lambda c: 'up' in c)]
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(self.inputs, [source])
        rollback = json.loads((self.root / 'release-current.json').read_text())
        self.assertEqual(rollback['database_restored_from'], source.parent.name)
        self.assertTrue((self.root / 'releases' / rollback['release'] / 'before-restore.dump').stat().st_size > 0)
        self.assertFalse(any('migrate' in c for c in self.calls))

    def test_database_restore_is_refused_without_a_deployment_dump(self):
        self.execute('frontend')
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'frontend', 'production', True)
        self.execute('backend', sequence=11)
        next((self.root / 'releases').glob('*-backend-11')).joinpath('database.dump').unlink()
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend', 'production', True)
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        # Undoing a rollback has no dump of its own: only a deployment can be undone with a restore.
        self.execute('backend', sequence=12)
        deploy.rollback(self.root, 'backend')
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend', 'production', True)
        self.assertEqual(json.loads((self.root / 'release-current.json').read_text())['kind'], 'rollback')
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        self.assertFalse(any(deploy.RESTORE_SCRIPT in c for c in self.calls))

    def test_failed_restore_blocks_and_plain_rollback_recovers(self):
        self.execute()
        current = self.env()
        self.failure = deploy.RESTORE_SCRIPT
        with self.assertRaises(RuntimeError):
            deploy.rollback(self.root, 'backend', 'production', True)
        self.assertEqual(self.env(), current)
        self.assertTrue((self.root / 'DEPLOYMENT_BLOCKED.json').exists())
        with self.assertRaises(RuntimeError):
            deploy.set_flag(self.root, 'demo_banner', 'on')
        # The restore ran in one transaction, so the DB is untouched: restart the current image.
        self.failure = None
        deploy.rollback(self.root, 'backend')
        self.assertEqual(self.env(), current)
        self.assertFalse((self.root / 'DEPLOYMENT_BLOCKED.json').exists())

    def test_cli_keeps_the_ci_form_and_adds_subcommands(self):
        self.assertEqual(deploy.parse_args(['backend', image('backend'), SHA, '3'])[0], 'deploy')
        command, args = deploy.parse_args(['flag', 'demo_banner', 'off', '--environment', 'staging'])
        self.assertEqual((command, args.name, args.value, args.environment), ('flag', 'demo_banner', 'off', 'staging'))
        command, args = deploy.parse_args(['rollback', 'frontend'])
        self.assertEqual((command, args.component, args.environment), ('rollback', 'frontend', 'production'))
        self.assertFalse(args.restore_database)
        command, args = deploy.parse_args(['rollback', 'backend', '--restore-database', '--environment', 'staging'])
        self.assertEqual((args.component, args.restore_database, args.environment), ('backend', True, 'staging'))
        with patch('sys.stderr'), self.assertRaises(SystemExit):
            deploy.parse_args(['rollback'])


if __name__ == '__main__':
    unittest.main()
