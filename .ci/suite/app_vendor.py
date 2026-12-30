"""Copy only reviewed Python builder sources into the public Suite repository."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import textwrap
sys.dont_write_bytecode=True
import app_ci as ci

FILES={'app_ci.py','app_ci_test.py','app_image.py','app_image_test.py','app_vendor.py','app_vendor_test.py','runtime_publish.py','runtime_build.py','source-ci-baseline.yaml'}
FORMAT='suite-application-ci-vendor/1'
# The app's own renderer (deploy/ in the Suite) and the fixture both repositories test it with. The workflow runs no other
# renderer, and this file is the same in both repositories, so neither copy of the fixture can change alone.
BUNDLE={
    'release_bundle.py':'44b8059468ff9369efaea89805cc2962cb4dd1ea4bec7307a78b32b054545d27',
    'release_bundle_test.py':'fe952c5273e99dd17f4ab1aedae6090c22280ec3db139e7aad2c5e4de9cab600',
    'testdata/expected.json':'005d3b402510c295b5e129b3f72769f860f2f8ec7b82aab0ee23a7a87988030f',
    'testdata/publication.json':'ea9ba2c274cac0bd56463a27bd6e81b30a3a46aad9d3b08a4f8b6e56440eb349',
}

# Rotate this nonsecret repository variable only for a new coordinated builder review.
# The private updater pins the complete inventory independently of this label.
BROKER_GATE=f"""vars.SUITE_BROKER_GENERATION == '2026-12-28.1' &&
      vars.SUITE_BROKER_PIN != '' &&
      github.repository_id == '{ci.SOURCE_ID}' &&
      github.ref == 'refs/heads/main' &&
      format('{{0}}', github.ref_protected) == 'true' &&
      github.sha != '' && github.workflow_sha == github.sha &&"""
# A local reusable workflow sees its caller's workflow_ref and event.
SOURCE_RUN=f"""github.workflow_ref == '{ci.SOURCE}/.github/workflows/ci.yaml@refs/heads/main' &&
      (github.event_name == 'push' || github.event_name == 'workflow_dispatch')"""
DIRECT_RUN=f"""github.workflow_ref == '{ci.SOURCE}/.github/workflows/container-image.yml@refs/heads/main' &&
      github.event_name == 'workflow_dispatch'"""

# The whole of the broker-identity step. It prints nothing and leaves only the
# encrypted token, which anyone may download from a public repository's run.
IDENTITY=r'''import base64, hashlib, http.client, json, os, re, shutil, subprocess, tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

def exchange():
    directory = Path(os.environ['RUNNER_TEMP'])
    cert = base64.b64decode(os.environ['BROKER_CERT'], validate=True)
    if hashlib.sha256(cert).hexdigest() != os.environ['BROKER_PIN']:
        raise ValueError()
    target = urlsplit(os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'])
    if (target.scheme != 'https' or target.netloc != target.hostname or target.fragment
            or not re.fullmatch(r'[a-z0-9.-]+[.]actions[.]githubusercontent[.]com', target.hostname)):
        raise ValueError()
    params = parse_qsl(target.query, keep_blank_values=True)
    if any(k.lower() == 'audience' for k, _ in params):
        raise ValueError()
    params.append(('audience', 'rapadura:release:suite'))
    conn = http.client.HTTPSConnection(target.hostname, timeout=10)
    try:
        conn.request('GET', target.path + '?' + urlencode(params), headers={
            'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        token = json.loads(raw)['value']
        if not re.fullmatch(r'[A-Za-z0-9_-]+[.][A-Za-z0-9_-]+[.][A-Za-z0-9_-]+', token) or len(token) > 16384:
            raise ValueError()
    finally:
        conn.close()
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / 'recipient.pem'
        path.write_bytes(cert)
        def openssl(*args, data=b''):
            return subprocess.run([shutil.which('openssl'), *args], input=data, env={},
                                  timeout=10, capture_output=True, check=True).stdout
        if not openssl('version').startswith((b'OpenSSL 3.', b'OpenSSL 4.')):
            raise ValueError()
        openssl('x509', '-in', str(path), '-noout', '-checkend', '600')
        sealed = openssl('cms', '-encrypt', '-binary', '-outform', 'DER', '-aes-256-gcm',
                         '-recip', str(path), '-keyopt', 'rsa_padding_mode:oaep',
                         '-keyopt', 'rsa_oaep_md:sha256', data=token.encode('ascii'))
        if not 0 < len(sealed) <= 32768:
            raise ValueError()
    with (directory / 'identity.cms').open('xb') as out:
        out.write(sealed)

try:
    exchange()
except Exception:
    raise SystemExit('Broker identity refused') from None
'''


def verify(directory):
    path=directory/'manifest.json'
    if directory.is_symlink()or not directory.is_dir()or path.is_symlink()or not path.is_file()or path.stat().st_size>65536:
        raise ValueError('regular bounded Suite builder manifest required')
    value=ci.decoded(path.read_bytes(),65536)
    if (not isinstance(value,dict)or set(value)!={'format','files'}or value['format']!=FORMAT
            or not isinstance(value['files'],dict)or set(value['files'])!=FILES
            or {p.name for p in directory.iterdir()}!=FILES|{'manifest.json'}):
        raise ValueError('complete reviewed Suite builder required')
    for name,digest in value['files'].items():
        path=directory/name
        if path.is_symlink()or not path.is_file()or path.stat().st_size>1024**2 or not ci.digest(digest)or ci.sha(path.read_bytes())!=digest:
            raise ValueError('Suite builder copy changed')
    return value


def install(directory,base=None):
    base=base or Path(__file__).resolve().parent
    if directory.exists()or directory.is_symlink():raise ValueError('fresh builder destination required')
    files={}
    for name in sorted(FILES):
        path=base/name
        if path.is_symlink()or not path.is_file()or path.stat().st_size>1024**2:raise ValueError('regular bounded builder source required')
        files[name]=path.read_bytes()
    directory.mkdir(parents=True,mode=0o755)
    for name,payload in files.items():(directory/name).write_bytes(payload);(directory/name).chmod(0o644)
    value={'format':FORMAT,'files':{name:ci.sha(payload)for name,payload in files.items()}}
    (directory/'manifest.json').write_text(json.dumps(value,sort_keys=True,indent=2)+'\n')
    return verify(directory)


def workflow():
    return '''name: Build Suite image
run-name: ${{ github.event.inputs.request && format('Build Suite image {0}', github.event.inputs.request) || '' }}
on:
  workflow_call:
    secrets:
      # Only the image needs it. The caller for the identity has none to give.
      IMAGE_PUBLISH_TOKEN:
        required: false
    inputs:
      revision: {type: string, required: true}
      source_run: {type: string, required: true}
      source_attempt: {type: string, required: true}
      artifact_id: {type: string, required: true}
      artifact_sha256: {type: string, required: true}
      parent_metadata: {type: string, required: false, default: ''}
      # `separate`: the image alone. `only`: the identity alone. Direct dispatch publishes the image and unsigned bundle.
      identity: {type: string, required: false, default: 'separate'}
  workflow_dispatch:
    inputs:
      revision: {type: string, required: true}
      source_run: {type: string, required: true}
      source_attempt: {type: string, required: true}
      artifact_id: {type: string, required: true}
      artifact_sha256: {type: string, required: true}
      parent_metadata: {type: string, required: false, default: ''}
      # Given together by the image requester: the name its request is found by, and the commit of main it was made for.
      request: {type: string, required: false, default: ''}
      builder: {type: string, required: false, default: ''}
permissions:
  contents: read
  actions: read
concurrency:
  group: suite-image-${{ github.run_id }}
  cancel-in-progress: false
jobs:
  publish:
    if: inputs.identity != 'only' && github.ref == 'refs/heads/main' && (github.event_name == 'push' || github.event_name == 'workflow_dispatch')
    outputs:
      attempt: ${{ steps.receipt.outputs.attempt }}
      receipt_sha256: ${{ steps.receipt.outputs.sha256 }}
      image: ${{ steps.receipt.outputs.image }}
    runs-on: ubuntu-24.04
    timeout-minutes: 20
    environment: image-publication
    env:
      GH_TOKEN: ${{ github.token }}
      SUITE_REVISION: ${{ inputs.revision }}
      SUITE_SOURCE_RUN: ${{ inputs.source_run }}
      SUITE_SOURCE_ATTEMPT: ${{ inputs.source_attempt }}
      SUITE_ARTIFACT_ID: ${{ inputs.artifact_id }}
      SUITE_ARTIFACT_SHA256: ${{ inputs.artifact_sha256 }}
      SUITE_PARENT_METADATA: ${{ inputs.parent_metadata || vars.SUITE_PARENT_METADATA }}
    steps:
      - name: Refuse a request made for another commit of main
        if: github.event.inputs.request != '' || github.event.inputs.builder != ''
        env:
          REQUEST_BUILDER: ${{ github.event.inputs.builder }}
        run: test "$GITHUB_SHA" = "$REQUEST_BUILDER"
      - uses: actions/checkout@v4
      - name: Prepare bounded archive tooling
        run: |
          sudo apt-get update
          sudo apt-get install -y zstd
          command -v docker
          command -v gh
      - name: Verify reviewed builder copy
        run: python3 -B .ci/suite/app_vendor.py verify --directory .ci/suite
      - name: Check application publication boundaries
        run: |
          python3 -B .ci/suite/app_ci_test.py
          python3 -B .ci/suite/app_image_test.py
          python3 -B .ci/suite/app_vendor_test.py
      - name: Build and publish exact tested release
        env:
          SUITE_IMAGE_TOKEN: ${{ secrets.IMAGE_PUBLISH_TOKEN }}
        run: python3 -B .ci/suite/app_image.py --directory "$RUNNER_TEMP/suite-image"
      - name: Preserve bounded private failure diagnostics
        if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: suite-image-diagnostic-${{ github.run_id }}-${{ github.run_attempt }}
          path: ${{ runner.temp }}/suite-image/*-diagnostic.json
          if-no-files-found: ignore
      - uses: actions/upload-artifact@v4
        with:
          name: suite-image-${{ inputs.revision }}-${{ github.run_attempt }}
          path: ${{ runner.temp }}/suite-image/image-release.json
          if-no-files-found: error
      - name: Name the receipt for the bundle job
        id: receipt
        run: |
          set -euo pipefail
          receipt="$RUNNER_TEMP/suite-image/image-release.json"
          image=$(jq -er '.image' "$receipt")
          checksum=$(sha256sum "$receipt" | cut -d' ' -f1)
          {
            echo "attempt=$GITHUB_RUN_ATTEMPT"
            echo "sha256=$checksum"
            echo "image=$image"
          } >> "$GITHUB_OUTPUT"

  # The release bundle of the image just published and verified, made from its receipt by the app's own renderer.
  # It has no secret, no registry and no way to deploy: the bundle stays an artifact of this run, unsigned.
  # A job of its own, so a failure here never fails the job that published the image. The release is then not
  # queued: retry the failed jobs only. The image is not built again, and one receipt always gives one bundle.
  bundle:
    needs: publish
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - name: Verify reviewed builder copy and renderer
        run: |
          python3 -B .ci/suite/app_vendor.py verify --directory .ci/suite
          test "$(sha256sum deploy/release_bundle.py | cut -d' ' -f1)" = '''+BUNDLE['release_bundle.py']+'''
      - uses: actions/download-artifact@v4
        with:
          name: suite-image-${{ inputs.revision }}-${{ needs.publish.outputs.attempt }}
          path: ${{ runner.temp }}/suite-receipt
      - name: Build the release bundle of the published image
        env:
          IMAGE_ATTEMPT: ${{ needs.publish.outputs.attempt }}
          RECEIPT_SHA256: ${{ needs.publish.outputs.receipt_sha256 }}
          PUBLISHED_IMAGE: ${{ needs.publish.outputs.image }}
          SUITE_REVISION: ${{ inputs.revision }}
          SUITE_SOURCE_RUN: ${{ inputs.source_run }}
          SUITE_SOURCE_ATTEMPT: ${{ inputs.source_attempt }}
          SUITE_ARTIFACT_ID: ${{ inputs.artifact_id }}
          SUITE_ARTIFACT_SHA256: ${{ inputs.artifact_sha256 }}
        run: python3 -B deploy/release_bundle.py --this-run --receipt "$RUNNER_TEMP/suite-receipt/image-release.json" --output "$RUNNER_TEMP/suite-bundle"
      - uses: actions/upload-artifact@v4
        with:
          name: suite-bundle-${{ inputs.revision }}-${{ needs.publish.outputs.attempt }}-${{ github.run_attempt }}
          path: ${{ runner.temp }}/suite-bundle
          if-no-files-found: error
          retention-days: 30

  # Require the reviewed generation on protected main for either entry point.
  # No checkout, no build input and no secret: only this job can ask for an identity.
  # Nothing depends on it, in this file or in ci.yaml, so running it again repeats no build and no upload.
  # Retry failed jobs only: rerunning all of them makes a second image for one release.
  # The identity lives minutes and its artifact a day. One that ran out unused: run this job alone again.
  broker-identity:
    needs: [publish, bundle]
    if: >-
      '''+BROKER_GATE+'''
      !cancelled() && inputs.identity != 'separate' &&
      (('''+SOURCE_RUN+''' &&
      inputs.identity == 'only' && needs.publish.result == 'skipped' && needs.bundle.result == 'skipped') ||
      ('''+DIRECT_RUN+''' &&
      inputs.identity == '' && needs.publish.result == 'success' && needs.bundle.result == 'success'))
    environment: image-publication
    runs-on: ubuntu-24.04
    timeout-minutes: 3
    permissions:
      id-token: write
    steps:
      - name: Encrypt a short-lived publisher identity for the private broker
        shell: bash
        env:
          BROKER_PIN: ${{ vars.SUITE_BROKER_PIN }}
          BROKER_CERT: ${{ vars.SUITE_BROKER_CERT }}
        run: |
          python3 -I -B - <<'PYTHON'
'''+textwrap.indent(IDENTITY,'          ',lambda line:line!='\n')+'''          PYTHON
      - name: Preserve only the encrypted identity for this attempt
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          name: broker-identity-${{ github.run_id }}-${{ github.run_attempt }}
          path: ${{ runner.temp }}/identity.cms
          if-no-files-found: error
          retention-days: 1
'''


def source_workflow(text):
    """The reviewed old workflow must match before changing its artifact contract."""
    blob=hashlib.sha1(b'blob '+str(len(text.encode())).encode()+b'\0'+text.encode()).hexdigest()
    if blob!='225513cc88f173e0e7a5ccd14839d264f34ad392':raise ValueError('Suite workflow baseline changed; review required')
    def once(before,after):
        nonlocal text
        if text.count(before)!=1:raise ValueError('reviewed workflow anchor differs')
        text=text.replace(before,after,1)
    # First of all, so nothing is installed or built for a builder, a workflow or a bundle that does not match.
    once('          --health-retries=30\n    steps:\n      - uses: actions/checkout@v4\n','''          --health-retries=30
    steps:
      - uses: actions/checkout@v4

      - name: Release contract
        run: |
          python3 -B .ci/builder_contract_test.py
          python3 -B deploy/release_bundle_test.py
''')
    once('  build:\n    name: Build release\n    needs: quality',
        '  build:\n    name: Build release\n    outputs:\n      artifact_id: ${{ steps.release.outputs.artifact-id }}\n      artifact_sha256: ${{ steps.archive.outputs.sha256 }}\n      source_attempt: ${{ steps.archive.outputs.attempt }}\n    needs: quality')
    once('      - name: Package release\n        run:', '      - name: Package release\n        id: archive\n        run:')
    once('--exclude=./.git --exclude=./.github --exclude=./node_modules',
        '--exclude=./.git --exclude=./.github --exclude=./.ci --exclude=./deploy --exclude=./node_modules')
    once('          sha256sum "$RUNNER_TEMP/suite-$GITHUB_SHA.tar.zst"',
        '          sha256sum "$RUNNER_TEMP/suite-$GITHUB_SHA.tar.zst"\n          echo "sha256=$(sha256sum "$RUNNER_TEMP/suite-$GITHUB_SHA.tar.zst" | cut -d\' \' -f1)" >> "$GITHUB_OUTPUT"\n          echo "attempt=$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"')
    once('      - uses: actions/upload-artifact@v4\n', '      - uses: actions/upload-artifact@v4\n        id: release\n')
    name='name: suite-${{ github.sha }}'
    if text.count(name)!=2:raise ValueError('source release artifact consumers differ')
    text=text.replace(name,name+'-${{ github.run_attempt }}')
    once('      - uses: actions/download-artifact@v4\n        with:\n          name: suite-${{ github.sha }}-${{ github.run_attempt }}',
        '      - uses: actions/download-artifact@v4\n        with:\n          name: suite-${{ github.sha }}-${{ needs.build.outputs.source_attempt }}')
    once('  deploy-production:\n    name: Deploy production (VM)\n    needs: build',
        '''  build-image:
    name: Build CI image
    permissions:
      contents: read
      actions: read
      id-token: write
    needs: build
    if: github.ref == 'refs/heads/main' && github.event_name != 'pull_request'
    uses: ./.github/workflows/container-image.yml
    secrets:
      IMAGE_PUBLISH_TOKEN: ${{ secrets.IMAGE_PUBLISH_TOKEN }}
    with:
      revision: ${{ github.sha }}
      source_run: ${{ github.run_id }}
      source_attempt: ${{ needs.build.outputs.source_attempt }}
      artifact_id: ${{ needs.build.outputs.artifact_id }}
      artifact_sha256: ${{ needs.build.outputs.artifact_sha256 }}

  # No job may depend on this identity request.
  # GitHub repeats dependent jobs when an expired identity is requested again.
  broker-identity:
    name: Broker identity
    permissions:
      contents: read
      actions: read
      id-token: write
    needs: [build, build-image]
    if: >-
      '''+BROKER_GATE+'''
      '''+SOURCE_RUN+'''
    uses: ./.github/workflows/container-image.yml
    with:
      identity: only
      revision: ${{ github.sha }}
      source_run: ${{ github.run_id }}
      source_attempt: ${{ needs.build.outputs.source_attempt }}
      artifact_id: ${{ needs.build.outputs.artifact_id }}
      artifact_sha256: ${{ needs.build.outputs.artifact_sha256 }}

  deploy-production:
    name: Upload the release
    needs: [build, build-image]''')
    # GitHub keeps one waiting job of a concurrency group and cancels the one before it, so of three releases close
    # together the middle one was never uploaded. The receiver takes uploads side by side, and the consumer orders them.
    group='    concurrency:\n      group: deploy-production\n      cancel-in-progress: false\n'
    once(group,'')
    once('      - name: Wait for the release to go live\n','''  # Apart from the upload: a wait that failed or was cancelled is run again without uploading anything.
  production-live:
    name: Deploy production (VM)
    needs: deploy-production
    if: github.ref == 'refs/heads/main' && github.event_name != 'pull_request'
    runs-on: ubuntu-latest
    timeout-minutes: 20
    environment:
      name: production
      url: https://phpcomrapadura.org
    env:
      DEPLOY_URL: ${{ vars.DEPLOY_URL }}
      DEPLOY_SECRET: ${{ secrets.DEPLOY_HOOK_SECRET }}
      RELEASE_PATH: /v1/apps/suite/releases/${{ github.sha }}
    steps:
      - name: Wait for the release to go live
''')
    once('echo "::error::Timed out waiting for the VM."; exit 1',
        'echo "::error::Not live yet. The release stays queued and is deployed in its turn: run only this job again, never the upload."; exit 1')
    return text


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=['install','verify','workflow','source-workflow'])
    parser.add_argument('--directory',type=Path);parser.add_argument('--source',type=Path);args=parser.parse_args()
    if args.action=='workflow':print(workflow(),end='');return
    if args.action=='source-workflow':
        if args.source is None:parser.error('--source required')
        print(source_workflow(args.source.read_text()),end='');return
    if args.directory is None:parser.error('--directory required')
    value=install(args.directory)if args.action=='install'else verify(args.directory)
    print(json.dumps({'result':'verified','files':len(value['files'])}))


if __name__=='__main__':main()
