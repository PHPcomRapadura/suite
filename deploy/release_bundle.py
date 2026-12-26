"""Render the release bundle of one published Suite image. Offline: nothing here signs, uploads or selects a release.

    python3 -B deploy/release_bundle.py --receipt image-release.json --output DIRECTORY

The receipt is the `image-release.json` the image job wrote. The bundle holds
one `rollout.yaml` (JSON) that names the revision, the source run, attempt and
archive, the runtime parent, the publishing run and attempt, and the image by
digest. The same receipt always gives the same bytes, so a retry of the
publication cannot give one release two bundles.

The consumer takes releases from the queue in main's order. The tag names the
run, the attempt and the revision, and is never a "newest" one.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.ci/suite'))
import app_ci as ci

ARTIFACT = 'application/vnd.rapadura.app.v1'
EMPTY = 'application/vnd.oci.empty.v1+json'
RECEIPT = {'format', 'result', 'request', 'image', 'image_id', 'tag', 'context', 'image_ci_run', 'image_ci_attempt',
           'image_ci_commit', 'production_state_used', 'deployed', 'repository_scripts_executed'}


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def receipt(blob):
    """The image job's receipt, whole and consistent with itself, or ValueError."""
    value = ci.decoded(blob, 65536)
    if (not isinstance(value, dict) or set(value) != RECEIPT or value['format'] != 'suite-application-ci-image/1'
            or value['result'] != 'published privately'
            or any(value[key] is not False for key in ('production_state_used', 'deployed', 'repository_scripts_executed'))
            or not all(ci.positive(value[key]) for key in ('image_ci_run', 'image_ci_attempt'))
            or not matches('[a-f0-9]{40}', value['image_ci_commit'])
            or not matches(re.escape(ci.IMAGE) + '@sha256:[a-f0-9]{64}', value['image'])
            or not matches('sha256:[a-f0-9]{64}', value['image_id'])):
        raise ValueError('complete Suite image receipt required')
    request, context = ci.checked(value['request']), value['context']
    ci.php(request['parent'])
    if (not isinstance(context, dict) or context.get('revision') != request['revision']
            or context.get('parent') != request['parent']['image']
            or context.get('artifact_sha256') != request['artifact_sha256']):
        raise ValueError('receipt describes another release')
    identity = ci.sha(json.dumps(context, sort_keys=True).encode())
    if value['tag'] != f"{ci.IMAGE}:ci-{value['image_ci_run']}-{value['image_ci_attempt']}-{identity[:16]}":
        raise ValueError('receipt tag differs')
    return value


def document(value):
    request = value['request']
    return {
        'contract': 'rapadura.app/v1', 'app': 'suite', 'mode': 'ordered',
        'revision': request['revision'], 'image': value['image'], 'parent': request['parent']['image'],
        'source': {'run': request['source_run'], 'attempt': request['source_attempt'],
                   'artifact': request['artifact_id'], 'sha256': request['artifact_sha256']},
        'publisher': {'commit': value['image_ci_commit'], 'run': value['image_ci_run'],
                      'attempt': value['image_ci_attempt']},
        'receipt_sha256': ci.sha(encoded(value)),
    }


def archive(name, payload):
    """One regular file in a plain USTAR stream that says nothing of the machine that wrote it."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.USTAR_FORMAT) as tar:
        info = tarfile.TarInfo(name)
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return out.getvalue()


def descriptor(media, payload):
    return {'mediaType': media, 'digest': 'sha256:' + hashlib.sha256(payload).hexdigest(), 'size': len(payload)}


def this_run(blob, value, env):
    request = value['request']
    run, attempt = ci.hosted(request, env, env.get('IMAGE_ATTEMPT', ''))
    expected = {'RECEIPT_SHA256': ci.sha(blob), 'PUBLISHED_IMAGE': value['image'],
                'GITHUB_SHA': value['image_ci_commit']}
    for field in ('revision', 'source_run', 'source_attempt', 'artifact_id', 'artifact_sha256'):
        expected['SUITE_' + field.upper()] = str(request[field])
    if ((run, attempt) != (value['image_ci_run'], value['image_ci_attempt'])
            or any(env.get(key) != text for key, text in expected.items())):
        raise ValueError('publication differs from this run')


def render(blob, *, environment=None):
    """(tag, {file name: bytes}): the OCI manifest and its two blobs."""
    value = receipt(blob)
    if environment is not None:
        this_run(blob, value, environment)
    layer = archive('rollout.yaml', encoded(document(value)))
    manifest = encoded({
        'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.manifest.v1+json', 'artifactType': ARTIFACT,
        'config': descriptor(EMPTY, b'{}'), 'layers': [descriptor(ARTIFACT + '.tar', layer)]})
    tag = f"release-{value['image_ci_run']}-{value['image_ci_attempt']}-{value['request']['revision']}"
    return tag, {'manifest.json': manifest, 'config.json': b'{}', 'bundle.tar': layer}


def main(argv):
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--this-run', action='store_true', help='require the hosted workflow and exact image job outputs')
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='a directory that does not exist yet')
    args = parser.parse_args(argv)
    try:
        if 'GITHUB_ACTIONS' in os.environ and not args.this_run:
            raise ValueError('workflow requires --this-run')
        with args.receipt.open('rb') as source:
            tag, files = render(source.read(65537), environment=os.environ if args.this_run else None)
        args.output.mkdir(mode=0o700)
        for name, payload in files.items():
            (args.output / name).write_bytes(payload)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        # Keep both inputs and workflow values out of diagnostics.
        print('release bundle refused', file=sys.stderr)
        return 1
    print(json.dumps({'tag': tag, 'digest': descriptor('', files['manifest.json'])['digest']}, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
