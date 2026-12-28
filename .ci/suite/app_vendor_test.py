"""Public builder copies and generated workflows, using a fixed public fixture."""
import base64
import hashlib
import json
import os
import shutil
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
sys.dont_write_bytecode=True
import app_vendor as v

JWT=b'fixture.payload.signature'
REQUEST='fixture-transport-credential'
ORIGIN='pipeline.actions.githubusercontent.com'
CMS=bool(shutil.which('openssl'))and subprocess.run(['openssl','version'],capture_output=True).stdout.startswith((b'OpenSSL 3.',b'OpenSSL 4.'))


class Endpoint:
    """GitHub's identity endpoint. It answers one audience, asked with the job's own credential."""
    status=200;payload=json.dumps({'value':JWT.decode()}).encode()
    def __init__(self,host,timeout):
        if host!=ORIGIN or timeout>10:raise ValueError()
    def request(self,method,path,headers):
        if (method!='GET'or path!='/token?api-version=2&audience=rapadura%3Arelease%3Asuite'
                or headers.get('Authorization')!='Bearer '+REQUEST):raise ValueError()
    def getresponse(self):return self
    def read(self,size):return self.payload[:size]
    def close(self):pass


class Identity(unittest.TestCase):
    def job(self):return v.workflow().split('  broker-identity:\n')

    def test_only_a_separate_opt_in_job_may_ask_for_an_identity(self):
        before,job=self.job()
        self.assertNotIn('id-token',before)
        self.assertEqual(job.count('id-token: write'),1)
        for text in ["needs: [publish, bundle]","vars.SUITE_BROKER_PIN != ''","github.repository_id == '"+str(v.ci.SOURCE_ID)+"'",
                "github.ref == 'refs/heads/main'",'environment: image-publication','timeout-minutes: 3',
                'name: broker-identity-${{ github.run_id }}-${{ github.run_attempt }}','retention-days: 1']:
            self.assertIn(text,job)
        for text in ['actions/checkout','secrets.','GH_TOKEN','contents:','actions: ','packages:','@v','continue-on-error']:
            self.assertNotIn(text,job)
        # The caller has to allow what the called workflow asks for, and only its image and identity jobs do.
        result=v.source_workflow(Path(__file__).with_name('source-ci-baseline.yaml').read_text())
        # GitHub checks that before it runs anything, so the image's call allows it too; its identity job is skipped.
        self.assertEqual(result.count('id-token: write'),2)
        for job in ['  build-image:','  broker-identity:']:
            start=result.index(job+'\n');self.assertEqual(result[start:result.index('\n    uses: ',start)].count('id-token: write'),1)

    def test_running_the_identity_again_repeats_no_other_job(self):
        result=v.source_workflow(Path(__file__).with_name('source-ci-baseline.yaml').read_text())
        for text in result,v.workflow():
            jobs=dict(re.findall(r'(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)',text[text.index('\njobs:\n')+7:]))
            self.assertIn('broker-identity',jobs)
            for name,job in jobs.items():
                needs=re.findall(r'(?m)^    needs: *(.*)$',job)
                self.assertNotIn('broker-identity',' '.join(needs),name)
        image,identity=(result[result.index('  '+a+':\n'):result.index('  '+b+':\n')]for a,b in[('build-image','broker-identity'),('broker-identity','deploy-production')])
        self.assertNotIn('identity:',image.split('    with:\n')[1].split('\n\n')[0])
        self.assertIn('      identity: only\n',identity);self.assertNotIn('secrets',identity)
        called=v.workflow()
        self.assertIn("identity: {type: string, required: false, default: 'separate'}",called[:called.index('  workflow_dispatch:')])
        self.assertNotIn('identity:',called[called.index('  workflow_dispatch:'):called.index('permissions:')])
        self.assertIn("  publish:\n    if: inputs.identity != 'only' && ",called)
        self.assertIn("inputs.identity != 'separate' &&",self.job()[1])

    def test_the_step_is_the_reviewed_program_and_nothing_else(self):
        body=self.job()[1].split("<<'PYTHON'\n")[1].split('          PYTHON\n')[0]
        self.assertEqual(textwrap.dedent(body),v.IDENTITY)

    def recipient(self,directory):
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=disposable',
            '-keyout','key','-out','cert'],cwd=directory,check=True,capture_output=True)
        cert=(directory/'cert').read_bytes()
        return {'PATH':os.environ['PATH'],'RUNNER_TEMP':str(directory),'BROKER_CERT':base64.b64encode(cert).decode(),
            'BROKER_PIN':hashlib.sha256(cert).hexdigest(),'ACTIONS_ID_TOKEN_REQUEST_URL':'https://'+ORIGIN+'/token?api-version=2',
            'ACTIONS_ID_TOKEN_REQUEST_TOKEN':REQUEST}

    def execute(self,env):
        with patch.dict(os.environ,env,clear=True),patch('http.client.HTTPSConnection',Endpoint),patch('builtins.print')as output:
            exec(compile(v.IDENTITY,'identity-step','exec'),{})
        output.assert_not_called()

    @unittest.skipUnless(CMS,'OpenSSL 3 or later required; the hosted runner has it')
    def test_only_the_encrypted_identity_leaves_the_step(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);self.execute(self.recipient(root));data=(root/'identity.cms').read_bytes()
            self.assertNotIn(JWT,data);self.assertNotIn(REQUEST.encode(),data)
            self.assertEqual({p.name for p in root.iterdir()},{'identity.cms','key','cert'})
            clear=subprocess.run(['openssl','cms','-decrypt','-inform','DER','-recip','cert','-inkey','key'],
                input=data,cwd=d,check=True,capture_output=True).stdout
            self.assertEqual(clear,JWT)

    def test_a_requested_build_is_named_by_its_request_and_refuses_another_commit_before_anything_else(self):
        text=v.workflow();call,dispatch=text.split('  workflow_dispatch:\n')
        self.assertIn("run-name: ${{ github.event.inputs.request && format('Build Suite image {0}', github.event.inputs.request) || '' }}\n",call)
        for name in ['request','builder']:
            self.assertNotIn(f'      {name}: ',call)
            self.assertIn(f"      {name}: {{type: string, required: false, default: ''}}\n",dispatch)
        first=text.split('    steps:\n')[1].split('      - ')[1]
        self.assertTrue(first.startswith('name: Refuse a request made for another commit of main\n'))
        self.assertIn("if: github.event.inputs.request != '' || github.event.inputs.builder != ''\n",first)
        command=re.search('run: (.*)',first)[1];self.assertNotIn('${{',command)
        for builder,code in [('a'*40,0),('b'*40,1),('',1)]:
            env={'PATH':os.environ['PATH'],'GITHUB_SHA':'a'*40,'REQUEST_BUILDER':builder}
            self.assertEqual(subprocess.run(['bash','-e','-c',command],env=env).returncode,code)

    @unittest.skipUnless(CMS,'OpenSSL 3 or later required; the hosted runner has it')
    def test_a_foreign_recipient_endpoint_or_answer_leaves_nothing(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);env=self.recipient(root)
            for change in [{'BROKER_PIN':'0'*64},{'BROKER_CERT':'malformed'},
                    {'ACTIONS_ID_TOKEN_REQUEST_URL':'https://foreign.invalid/token'},
                    {'ACTIONS_ID_TOKEN_REQUEST_URL':'http://'+ORIGIN+'/token'},
                    {'ACTIONS_ID_TOKEN_REQUEST_URL':'https://'+ORIGIN+'@foreign.invalid/token'},
                    {'ACTIONS_ID_TOKEN_REQUEST_URL':'https://'+ORIGIN+'/token?audience=foreign'}]:
                with self.subTest(change=change),self.assertRaisesRegex(SystemExit,'^Broker identity refused$'):
                    self.execute({**env,**change})
            for name,value in [('status',302),('payload',b'x'*65537),('payload',b'{"value":"wrong"}')]:
                with self.subTest(answer=name),patch.object(Endpoint,name,value),self.assertRaisesRegex(SystemExit,'^Broker identity refused$'):
                    self.execute(env)
            self.assertEqual({p.name for p in root.iterdir()},{'key','cert'})


class Bundle(unittest.TestCase):
    def jobs(self,text):return dict(re.findall(r'(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)',text[text.index('\njobs:\n')+7:]))

    def test_only_the_reviewed_generation_on_protected_main_can_request_identity(self):
        source=v.source_workflow(Path(__file__).with_name('source-ci-baseline.yaml').read_text())
        gate=("vars.SUITE_BROKER_GENERATION == '2026-12-28.1' && vars.SUITE_BROKER_PIN != '' && "
              "github.repository_id == '1257563657' && github.ref == 'refs/heads/main' && "
              "format('{0}', github.ref_protected) == 'true' && github.sha != '' && github.workflow_sha == github.sha && ")
        caller=("github.workflow_ref == 'PHPcomRapadura/suite/.github/workflows/ci.yaml@refs/heads/main' && "
                "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')")
        direct=("github.workflow_ref == 'PHPcomRapadura/suite/.github/workflows/container-image.yml@refs/heads/main' && "
                "github.event_name == 'workflow_dispatch'")
        routes=("!cancelled() && inputs.identity != 'separate' && "
                f"(({caller} && inputs.identity == 'only' && needs.publish.result == 'skipped' && needs.bundle.result == 'skipped') || "
                f"({direct} && inputs.identity == '' && needs.publish.result == 'success' && needs.bundle.result == 'success'))")
        for workflow,condition in [(source,caller),(v.workflow(),routes)]:
            job=self.jobs(workflow)['broker-identity']
            self.assertEqual(job.count('    if:'),1)
            guard=re.search(r'(?m)^    if: >-\n((?:      .+\n)+)',job)
            self.assertEqual(' '.join(guard[1].split()),gate+condition)
            self.assertEqual(workflow.count('vars.SUITE_BROKER_GENERATION'),1)
            self.assertNotIn('SUITE_BROKER_REVIEWED_SHA',workflow)
        self.assertIn('    needs: [build, build-image]\n',self.jobs(source)['broker-identity'])
        self.assertEqual(source.count('-X PUT'),1)
        self.assertEqual(v.workflow().count('run: python3 -B .ci/suite/app_image.py '),1)

    def test_receipt_bindings_and_command_are_exact(self):
        jobs=self.jobs(v.workflow())
        self.assertIn('      image: ${{ steps.receipt.outputs.image }}\n',jobs['publish'])
        receipt=jobs['publish'].split('        id: receipt\n        run: |\n',1)[1].split('\n\n',1)[0]
        self.assertEqual(receipt.count('>> "$GITHUB_OUTPUT"'),1)
        self.assertTrue(receipt.endswith('} >> "$GITHUB_OUTPUT"'))
        job=jobs['bundle']
        step=job.split('      - name: Build the release bundle of the published image\n')[1].split('      - uses:')[0]
        fields={'IMAGE_ATTEMPT':'needs.publish.outputs.attempt','RECEIPT_SHA256':'needs.publish.outputs.receipt_sha256',
                'PUBLISHED_IMAGE':'needs.publish.outputs.image'}
        for name in ['revision','source_run','source_attempt','artifact_id','artifact_sha256']:
            fields['SUITE_'+name.upper()]='inputs.'+name
        expected='        env:\n'+''.join('          '+name+': ${{ '+source+' }}\n'for name,source in fields.items())
        self.assertEqual(step,expected+'        run: python3 -B deploy/release_bundle.py --this-run '
                         '--receipt "$RUNNER_TEMP/suite-receipt/image-release.json" --output "$RUNNER_TEMP/suite-bundle"\n')
        self.assertEqual(set(v.BUNDLE),{'release_bundle.py','release_bundle_test.py','testdata/expected.json','testdata/publication.json'})

    def test_the_bundle_is_built_after_every_image_by_a_job_that_can_only_read(self):
        jobs=self.jobs(v.workflow());job=jobs['bundle']
        self.assertEqual(list(jobs),['publish','bundle','broker-identity'])
        self.assertIn('    needs: publish\n',job)
        # No condition of its own: it runs whenever the image was published and never when it was not.
        self.assertNotIn('\n    if:','\n'+job);self.assertNotIn('continue-on-error',job)
        self.assertIn('    permissions:\n      contents: read\n    steps:\n',job);self.assertEqual(job.count('permissions:'),1)
        self.assertIn('persist-credentials: false',job)
        for text in ['secrets.','vars.','github.token','GH_TOKEN','id-token','environment:','docker','curl','gh ','DEPLOY','ghcr','oras']:
            self.assertNotIn(text,job)
        self.assertIn('test "$(sha256sum deploy/release_bundle.py | cut -d\' \' -f1)" = '+v.BUNDLE['release_bundle.py']+'\n',job)
        self.assertLess(job.index('sha256sum deploy/'),job.index('release_bundle.py --this-run'))
        self.assertTrue(all(v.ci.digest(digest)for digest in v.BUNDLE.values()))

    def test_a_retry_reads_the_attempt_that_published_and_never_collides_with_another(self):
        jobs=self.jobs(v.workflow());publish,job=jobs['publish'],jobs['bundle']
        self.assertIn('    outputs:\n      attempt: ${{ steps.receipt.outputs.attempt }}\n      receipt_sha256: ${{ steps.receipt.outputs.sha256 }}\n',publish)
        # The receipt is kept before anything that could fail after it.
        self.assertLess(publish.index('name: suite-image-${{ inputs.revision }}-${{ github.run_attempt }}'),publish.index('        id: receipt\n'))
        self.assertIn('name: suite-image-${{ inputs.revision }}-${{ needs.publish.outputs.attempt }}\n',job)
        self.assertIn('name: suite-bundle-${{ inputs.revision }}-${{ needs.publish.outputs.attempt }}-${{ github.run_attempt }}\n',job)
        # The consumer looks receipts up by this prefix, and only the image job may write one.
        self.assertEqual(job.count('name: suite-image-'),1);self.assertEqual(job.count('upload-artifact'),1)

    def test_quality_runs_both_contracts_first_and_before_anything_is_built(self):
        jobs=self.jobs(v.source_workflow(Path(__file__).with_name('source-ci-baseline.yaml').read_text()))
        step='      - name: Release contract\n        run: |\n          python3 -B .ci/builder_contract_test.py\n          python3 -B deploy/release_bundle_test.py\n'
        quality=jobs['quality'];self.assertEqual(quality.count(step),1)
        self.assertEqual(re.findall(r'(?m)^      - (.*)$',quality)[:2],['uses: actions/checkout@v4','name: Release contract'])
        self.assertIn('    needs: quality\n',jobs['build']);self.assertNotIn('Release contract',jobs['build'])
        self.assertIn('    needs: [build, build-image]\n',jobs['deploy-production'])


class Vendor(unittest.TestCase):
    def test_copy_is_complete_public_python_only_and_verifies_every_hash(self):
        with tempfile.TemporaryDirectory()as d:
            dest=Path(d)/'builder';value=v.install(dest)
            self.assertEqual(set(value['files']),v.FILES)
            self.assertTrue(all(name.endswith(('.py','.yaml'))for name in v.FILES))
            self.assertEqual(v.verify(dest),value)
            self.assertEqual({p.name for p in dest.iterdir()},v.FILES|{'manifest.json'})
            for name,digest in value['files'].items():
                self.assertEqual(hashlib.sha256((dest/name).read_bytes()).hexdigest(),digest)
                self.assertEqual((dest/name).stat().st_mode&0o777,0o644)
            with self.assertRaises(ValueError):v.install(dest)
            (dest/'app_image.py').write_text('changed')
            with self.assertRaises(ValueError):v.verify(dest)

    def test_extra_missing_symlink_and_manifest_changes_refuse(self):
        for mode in ['extra','missing','symlink','manifest']:
            with self.subTest(mode=mode),tempfile.TemporaryDirectory()as d:
                dest=Path(d)/'builder';v.install(dest)
                if mode=='extra':(dest/'secret.env').write_text('PRIVATE_FIXTURE')
                elif mode=='missing':(dest/'app_image.py').unlink()
                elif mode=='symlink':
                    (dest/'app_image.py').unlink();(dest/'app_image.py').symlink_to(dest/'app_ci.py')
                else:
                    value=json.loads((dest/'manifest.json').read_text());value['files'].pop('app_image.py')
                    (dest/'manifest.json').write_text(json.dumps(value))
                with self.assertRaises(ValueError):v.verify(dest)

    def test_copy_runs_its_tests_standalone_without_the_private_operator_checkout(self):
        with tempfile.TemporaryDirectory()as d:
            dest=Path(d)/'builder';v.install(dest)
            result=subprocess.run([sys.executable,'-B',str(dest/'app_ci_test.py')],cwd=d,capture_output=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr.decode())

    def test_source_patch_binds_release_outputs_and_image_dependency_preserving_other_jobs(self):
        baseline=(Path(__file__).with_name('source-ci-baseline.yaml')).read_text()
        result=v.source_workflow(baseline)
        self.assertIn('name: suite-${{ github.sha }}-${{ github.run_attempt }}',result)
        self.assertIn('needs: [build, build-image]',result)
        self.assertIn('  build-image:\n    name: Build CI image\n    permissions:\n      contents: read\n      actions: read\n      id-token: write\n',result)
        self.assertIn('source_attempt: '+chr(36)+'{{ needs.build.outputs.source_attempt }}',result)
        self.assertIn('name: suite-'+chr(36)+'{{ github.sha }}-'+chr(36)+'{{ needs.build.outputs.source_attempt }}',result)
        self.assertIn('artifact_id: ${{ needs.build.outputs.artifact_id }}',result)
        self.assertIn('artifact_sha256: ${{ needs.build.outputs.artifact_sha256 }}',result)
        self.assertIn('--exclude=./.ci',result)
        self.assertEqual(result[result.index('  deploy-staging:'):],baseline[baseline.index('  deploy-staging:'):])
        # Production still uses its existing signed feed until the operator cutover.
        upload,wait='      # The receiver checks:','      - name: Wait for the release to go live\n'
        self.assertEqual(result[result.index(upload):result.index('\n  # Apart from the upload:')],baseline[baseline.index(upload):baseline.index('\n'+wait)])
        ends=lambda text:text[text.index(wait):text.index('            sleep 10\n')]
        self.assertEqual(ends(result),ends(baseline))
        with self.assertRaises(ValueError):v.source_workflow(result)
        with self.assertRaises(ValueError):v.source_workflow(baseline+'# foreign change\n')

    def test_no_release_can_cancel_the_upload_of_another_and_a_wait_repeated_uploads_nothing(self):
        result=v.source_workflow((Path(__file__).with_name('source-ci-baseline.yaml')).read_text())
        jobs=dict(re.findall(r'(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)',result[result.index('\njobs:\n')+7:]))
        upload,wait=jobs['deploy-production'],jobs['production-live']
        for job in upload,wait:
            self.assertNotIn('concurrency:',job)
            self.assertIn('if: github.ref == \'refs/heads/main\' && github.event_name != \'pull_request\'',job)
            self.assertIn('environment:\n      name: production\n',job)
        self.assertNotIn('group: deploy-production',result)
        self.assertIn('needs: [build, build-image]',upload)
        self.assertIn('needs: deploy-production\n',wait)
        self.assertEqual((upload.count('-X PUT'),wait.count('-X PUT'),wait.count('download-artifact')),(1,0,0))
        self.assertNotIn('sleep 10',upload)

    def test_the_wait_says_what_to_do_and_ends_as_the_consumer_ended_the_release(self):
        result=v.source_workflow((Path(__file__).with_name('source-ci-baseline.yaml')).read_text())
        script=textwrap.dedent(result[result.index('      - name: Wait for the release to go live\n'):result.index('\n  # William')].split('        run: |\n',1)[1])
        for state,code,words in [('live',0,'log line'),('superseded',0,'newer commit'),('failed',1,'previous release is still serving'),('queued',1,'run only this job again')]:
            with self.subTest(state=state),tempfile.TemporaryDirectory()as d:
                tools=Path(d);bodies={'curl':'echo "$*" >> "$CALLS"; echo \'{"state":"'+state+'","log":"log line"}\'','sleep':':',
                    'sha256sum':'cat >/dev/null; echo 0  -','openssl':'cat >/dev/null; echo 0  -',
                    'jq':'case "$2" in .state*) k=state;; *) k=log;; esac; sed -n "s/.*\\"$k\\":\\"\\([^\\"]*\\)\\".*/\\1/p"'}
                for name,body in bodies.items():(tools/name).write_text('#!/bin/sh\n'+body+'\n');(tools/name).chmod(0o755)
                done=subprocess.run(['/bin/bash','-eu','-c',script],capture_output=True,text=True,timeout=60,env={'PATH':d+os.pathsep+os.environ['PATH'],
                    'CALLS':d+'/calls','DEPLOY_URL':'https://receiver.invalid','DEPLOY_SECRET':'fixture','RELEASE_PATH':'/v1/apps/suite/releases/'+'b'*40})
                self.assertEqual((done.returncode,words in done.stdout),(code,True),done.stdout+done.stderr)
                self.assertNotIn('PUT',(tools/'calls').read_text())

    def test_generated_package_script_reports_actual_checksum_and_excludes_builder(self):
        baseline=Path(__file__).with_name('source-ci-baseline.yaml').read_text();result=v.source_workflow(baseline)
        start=result.index('      - name: Package release\n');end=result.index('\n      - uses: actions/upload-artifact@v4',start)
        script=textwrap.dedent(result[start:end].split('        run: |\n',1)[1])
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);tools=root/'bin';tools.mkdir();out=root/'outputs';tar_args=root/'tar-args.json'
            tar=tools/'tar';tar.write_text('#!'+sys.executable+'\nimport json,os,sys\nfrom pathlib import Path\n'
                'Path(os.environ["TAR_ARGS"]).write_text(json.dumps(sys.argv[1:]))\n'
                'Path(sys.argv[sys.argv.index("-cf")+1]).write_bytes(b"release-fixture")\n');tar.chmod(0o755)
            digest=tools/'sha256sum';digest.write_text('#!'+sys.executable+'\nimport hashlib,sys\nfrom pathlib import Path\n'
                'print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest()+"  "+sys.argv[1])\n');digest.chmod(0o755)
            env=os.environ.copy();env.update({'PATH':str(tools)+os.pathsep+env['PATH'],'RUNNER_TEMP':d,
                'GITHUB_SHA':'b'*40,'GITHUB_RUN_ATTEMPT':'2','GITHUB_OUTPUT':str(out),'TAR_ARGS':str(tar_args)})
            proc=subprocess.run(['/bin/bash','-eu','-c',script],cwd=d,env=env,capture_output=True,timeout=10)
            self.assertEqual(proc.returncode,0,proc.stderr.decode())
            self.assertEqual(out.read_text(),'sha256='+hashlib.sha256(b'release-fixture').hexdigest()+'\nattempt=2\n')
            args=json.loads(tar_args.read_text());self.assertIn('--exclude=./.ci',args);self.assertIn('--exclude=./.env',args)


if __name__=='__main__':unittest.main()
