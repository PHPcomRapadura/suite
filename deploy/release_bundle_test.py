"""Run with python3 -B deploy/release_bundle_test.py. Offline: synthetic receipts only."""
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_bundle as bundle
import app_ci as ci
import app_ci_test as fixture
import app_image as image
import app_image_test as publication

FIXTURES = HERE / 'testdata'


def published(path, event):
    """A receipt as the image job writes it for one of the ways main publishes."""
    request, env = fixture.request(), publication.environment()
    env['GITHUB_EVENT_NAME'] = event
    if path == 'ci.yaml':
        # The called workflow keeps its caller's run and commit.
        env.update(GITHUB_SHA=request['revision'], GITHUB_RUN_ID=str(request['source_run']),
                   GITHUB_WORKFLOW_SHA=request['revision'],
                   GITHUB_WORKFLOW_REF=f'{ci.SOURCE}/.github/workflows/ci.yaml@refs/heads/main')
    run, attempt = image.environment(request, env)
    with tempfile.TemporaryDirectory() as directory:
        context = ci.prepare(request, fixture.archive(), Path(directory) / 'context')
    identity = ci.sha(json.dumps(context, sort_keys=True).encode())
    return {'format': 'suite-application-ci-image/1', 'result': 'published privately', 'request': request,
            'image': publication.DIGEST, 'image_id': 'sha256:' + '8' * 64, 'tag': f'{ci.IMAGE}:ci-{run}-{attempt}-{identity[:16]}',
            'context': context, 'image_ci_run': run, 'image_ci_attempt': attempt, 'image_ci_commit': env['GITHUB_SHA'],
            'production_state_used': False, 'deployed': False, 'repository_scripts_executed': False}


def contents(files):
    with tarfile.open(fileobj=io.BytesIO(files['bundle.tar'])) as archive:
        members = archive.getmembers()
        return [member.name for member in members], json.loads(archive.extractfile(members[0]).read())


class Bundle(unittest.TestCase):
    def invoke(self, value, path, event, change=None, raw=None):
        blob = json.dumps(value, indent=2).encode() if raw is None else raw
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'suite-receipt/image-release.json'
            source.parent.mkdir()
            source.write_bytes(blob)
            env = {key: text for key, text in publication.environment().items()
                   if key.startswith(('GITHUB_', 'RUNNER_')) and not key.endswith('TOKEN')}
            env.update(PATH=os.environ['PATH'], RUNNER_TEMP=directory, GITHUB_EVENT_NAME=event,
                       GITHUB_SHA=value['image_ci_commit'], GITHUB_WORKFLOW_SHA=value['image_ci_commit'],
                       GITHUB_WORKFLOW_REF=f'{ci.SOURCE}/.github/workflows/{path}@refs/heads/main',
                       GITHUB_RUN_ID=str(value['image_ci_run']), GITHUB_RUN_ATTEMPT='3',
                       IMAGE_ATTEMPT=str(value['image_ci_attempt']), RECEIPT_SHA256=ci.sha(blob),
                       PUBLISHED_IMAGE=value['image'])
            for field in ('revision', 'source_run', 'source_attempt', 'artifact_id', 'artifact_sha256'):
                env['SUITE_' + field.upper()] = str(value['request'][field])
            env.update(change or {})
            output = root / 'suite-bundle'
            result = subprocess.run([sys.executable, '-B', str(HERE / 'release_bundle.py'), '--this-run',
                                     '--receipt', str(source), '--output', str(output)],
                                    env=env, timeout=10, capture_output=True)
            if change is not None:
                self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b'', b'release bundle refused\n'))
                self.assertFalse(output.exists())
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            tag, files = bundle.render(blob)
            self.assertEqual(json.loads(result.stdout), {'tag': tag, 'digest': 'sha256:' + ci.sha(files['manifest.json'])})
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, files)

    def test_this_run_retries_keep_the_image_attempt_and_original_source(self):
        for path, event in (('ci.yaml', 'push'), ('ci.yaml', 'workflow_dispatch'),
                            ('container-image.yml', 'workflow_dispatch')):
            with self.subTest(path=path, event=event):
                self.invoke(published(path, event), path, event)

    def test_this_run_refuses_drift_before_writing_or_echoing_input(self):
        path, event = 'container-image.yml', 'workflow_dispatch'
        value = published(path, event)
        for name, text in {
                'GITHUB_ACTIONS': 'false', 'RUNNER_ENVIRONMENT': 'self-hosted',
                'GITHUB_REPOSITORY': 'other/repo', 'GITHUB_REPOSITORY_ID': '1',
                'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/other',
                'GITHUB_WORKFLOW_REF': f'{ci.SOURCE}/.github/workflows/other.yml@refs/heads/main',
                'GITHUB_WORKFLOW_SHA': 'a' * 40, 'GITHUB_SHA': 'a' * 40, 'GITHUB_RUN_ID': '51',
                'GITHUB_RUN_ATTEMPT': '1', 'IMAGE_ATTEMPT': '3', 'PUBLISHED_IMAGE': ci.IMAGE + '@sha256:' + '3' * 64,
                'RECEIPT_SHA256': ci.sha(bundle.encoded(value)), 'SUITE_REVISION': 'a' * 40,
                'SUITE_SOURCE_RUN': '21', 'SUITE_SOURCE_ATTEMPT': '2', 'SUITE_ARTIFACT_ID': '31',
                'SUITE_ARTIFACT_SHA256': '0' * 64}.items():
            with self.subTest(field=name):
                self.invoke(value, path, event, {name: text})
        for name, text in [('GITHUB_RUN_ATTEMPT', '03'), ('IMAGE_ATTEMPT', '02'),
                           ('GITHUB_RUN_ID', '050'), ('SUITE_ARTIFACT_ID', '030')]:
            self.invoke(value, path, event, {name: text})
        for name in ('GITHUB_WORKFLOW_REF', 'IMAGE_ATTEMPT', 'RECEIPT_SHA256', 'PUBLISHED_IMAGE'):
            self.invoke(value, path, event, {name: ''})
        self.invoke(value, path, event, {}, b'PRIVATE_FIXTURE')
        self.invoke(value, path, event, {}, b' ' * 65537)
        # Even a matching receipt and matching inputs cannot switch caller or precede the source build.
        self.invoke(value, 'ci.yaml', 'workflow_dispatch', {})
        for field, wrong in [('source_run', 51), ('source_attempt', 3)]:
            other = published('ci.yaml', 'push')
            other['request'][field] = wrong
            self.invoke(other, 'ci.yaml', 'push', {})
        self.invoke(published('ci.yaml', 'push'), path, event, {})
        self.invoke(dict(value, image=ci.IMAGE + ':latest'), path, event, {})

    def test_the_shared_fixture_gives_the_bytes_the_consumer_expects(self):
        expected = json.loads((FIXTURES / 'expected.json').read_text())
        tag, files = bundle.render((FIXTURES / 'publication.json').read_bytes())
        digest = lambda name: bundle.descriptor('', files[name])['digest']
        self.assertEqual({'tag': tag, 'manifest': digest('manifest.json'), 'bundle': digest('bundle.tar'),
                          'rollout.yaml': contents(files)[1]}, expected)

    def test_each_trigger_binds_its_own_run_to_the_same_source(self):
        seen = set()
        for path, event in (('ci.yaml', 'push'), ('ci.yaml', 'workflow_dispatch'), ('container-image.yml', 'workflow_dispatch')):
            with self.subTest(path=path, event=event):
                value = published(path, event)
                tag, files = bundle.render(json.dumps(value).encode())
                names, document = contents(files)
                self.assertEqual(names, ['rollout.yaml'])
                request = value['request']
                self.assertEqual(document['revision'], request['revision'])
                self.assertEqual(document['parent'], request['parent']['image'])
                self.assertEqual(document['image'], value['image'])
                self.assertEqual(document['source'], {'run': 20, 'attempt': 1, 'artifact': 30, 'sha256': request['artifact_sha256']})
                run = 20 if path == 'ci.yaml' else 50
                self.assertEqual(document['publisher'], {'commit': value['image_ci_commit'], 'run': run, 'attempt': 2})
                self.assertEqual(tag, f"release-{run}-2-{request['revision']}")
                self.assertEqual(bundle.render(json.dumps(value, indent=3).encode()), (tag, files))
                seen.add(tag)
        self.assertEqual(len(seen), 2)

    def test_a_changed_parent_or_attempt_is_another_bundle(self):
        value = published('container-image.yml', 'workflow_dispatch')
        first = bundle.render(json.dumps(value).encode())
        retried = copy.deepcopy(value)
        retried['image_ci_attempt'] = 3
        retried['tag'] = value['tag'].replace('-50-2-', '-50-3-')
        second = bundle.render(json.dumps(retried).encode())
        self.assertNotEqual(first[0], second[0])
        self.assertNotEqual(first[1]['manifest.json'], second[1]['manifest.json'])

    def test_a_receipt_that_is_not_whole_is_refused(self):
        good = published('ci.yaml', 'push')
        parent = copy.deepcopy(good['request'])
        parent['parent']['image'] = ci.PARENT + '@sha256:' + '1' * 64
        recipe = copy.deepcopy(good['request'])
        recipe['parent']['context_files']['Dockerfile'] = '1' * 64
        for change in ({'deployed': True}, {'image': ci.IMAGE + ':latest'}, {'image_ci_run': True}, {'image_ci_attempt': 0},
                       {'image_ci_commit': 'main'}, {'tag': 'latest'}, {'request': parent}, {'request': recipe}, {'context': {}},
                       {'context': dict(good['context'], revision='a' * 40)}, {'extra': 1}, {'result': 'failed'}):
            with self.subTest(change=sorted(change)), self.assertRaises(ValueError):
                bundle.render(json.dumps(dict(good, **change)).encode())
        for blob in (b'', b'[]', b'{"a":1,"a":2}', b' ' * 65537):
            with self.assertRaises(ValueError):
                bundle.render(blob)

    def test_the_command_writes_an_oci_manifest_and_its_blobs_and_never_over_another(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'bundle'
            command = [sys.executable, '-B', str(HERE / 'release_bundle.py'), '--receipt', str(FIXTURES / 'publication.json'), '--output', str(output)]
            # No token and no credential reaches it: it has an empty environment.
            result = subprocess.run(command, capture_output=True, env={}, check=True)
            expected = json.loads((FIXTURES / 'expected.json').read_text())
            self.assertEqual(json.loads(result.stdout), {'tag': expected['tag'], 'digest': expected['manifest']})
            manifest = json.loads((output / 'manifest.json').read_bytes())
            for entry, name in ((manifest['config'], 'config.json'), (manifest['layers'][0], 'bundle.tar')):
                blob = (output / name).read_bytes()
                self.assertEqual((entry['digest'], entry['size']), ('sha256:' + ci.sha(blob), len(blob)))
            again = subprocess.run(command, capture_output=True, env={})
            self.assertEqual((again.returncode, again.stdout, again.stderr), (1, b'', b'release bundle refused\n'))

    def test_actions_cannot_fall_back_to_offline_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'bundle'
            command = [sys.executable, '-B', str(HERE / 'release_bundle.py'),
                       '--receipt', str(FIXTURES / 'publication.json'), '--output', str(output)]
            result = subprocess.run(command, capture_output=True, env={'GITHUB_ACTIONS': 'true'}, timeout=10)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b'', b'release bundle refused\n'))
            self.assertFalse(output.exists())

    def test_the_renderer_never_enters_the_application_image(self):
        blob = fixture.archive({'deploy/release_bundle.py': b'not runtime'})
        self.assertNotIn('deploy/release_bundle.py', ci.unpack(blob, fixture.REV))


if __name__ == '__main__':
    unittest.main()
