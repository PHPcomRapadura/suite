"""Run with python3 -B .ci/builder_contract_test.py on Linux with tar and zstd."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
import zipfile

BUILDER = Path(__file__).resolve().parent / "suite"
WORKFLOWS = BUILDER.parents[1] / ".github/workflows"
# Review the builder and its generated workflows together before updating this pin.
MANIFEST_SHA256 = "a76baaa548564eaed5a41b80ea3e722fa338ac709ed6789c96f5dae5d9df3ea0"

sys.dont_write_bytecode = True
sys.path.insert(0, str(BUILDER))
import app_ci as ci
import app_ci_test as fixture
import app_image as image
import app_image_test as publication
import app_vendor as vendor


CODE = ["artisan", "composer.lock", "public/index.php", "vendor/autoload.php"]


def package(root):
    source = root / "source"
    excluded = [".env", "deploy/release_bundle.py", ".ci/builder_contract_test.py", ".github/workflows/ci.yaml", "storage/log"]
    for name in CODE + excluded:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)

    # Run only the reviewed packaging step, with no inherited credentials.
    baseline = (BUILDER / "source-ci-baseline.yaml").read_text()
    workflow = vendor.source_workflow(baseline)
    step = workflow.split("        id: archive\n        run: |\n", 1)[1]
    script = textwrap.dedent(step.split("\n      - uses:", 1)[0])
    outputs = root / "outputs"
    env = {
        "PATH": os.environ["PATH"], "RUNNER_TEMP": str(root),
        "GITHUB_SHA": fixture.REV, "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_OUTPUT": str(outputs),
        "COPYFILE_DISABLE": "1",  # Keep macOS archive metadata out of the Linux fixture.
    }
    subprocess.run(["/bin/bash", "-eu", "-c", script], check=True, timeout=15,
                   cwd=source, stdout=subprocess.PIPE, env=env)
    result = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
    return root / f"suite-{fixture.REV}.tar.zst", result


class BuilderContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        vendor.verify(BUILDER)
        if hashlib.sha256((BUILDER / "manifest.json").read_bytes()).hexdigest() != MANIFEST_SHA256:
            raise AssertionError("Review the Suite builder update before changing the manifest pin")

    def test_checked_in_workflows_match_the_reviewed_builder(self):
        baseline = (BUILDER / "source-ci-baseline.yaml").read_text()
        self.assertEqual((WORKFLOWS / "ci.yaml").read_bytes(), vendor.source_workflow(baseline).encode())
        self.assertEqual((WORKFLOWS / "container-image.yml").read_bytes(), vendor.workflow().encode())

    def test_application_inputs_match_reviewed_hashes(self):
        deploy = BUILDER.parents[1] / "deploy"
        self.assertFalse(deploy.is_symlink())
        files = {}
        for path in deploy.rglob("*"):
            self.assertFalse(path.is_symlink())
            if not path.is_dir():
                self.assertTrue(path.is_file() and path.stat().st_size <= 1024 ** 2)
                files[path.relative_to(deploy).as_posix()] = ci.sha(path.read_bytes())
        self.assertEqual(files, vendor.BUNDLE)

    def test_generated_receipt_and_bundle_commands_agree_on_a_retry(self):
        app = BUILDER.parents[1]
        workflow = vendor.workflow()
        receipt_step = workflow.split("        id: receipt\n        run: |\n")[1].split("\n\n")[0]
        command = workflow.split("      - name: Build the release bundle of the published image\n")[1]
        command = command.split("        run: ")[1].splitlines()[0]
        data = app / "deploy/testdata"
        raw = (data / "publication.json").read_bytes()
        value = json.loads(raw)
        expected = json.loads((data / "expected.json").read_bytes())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for folder in ("suite-image", "suite-receipt"):
                (root / folder).mkdir()
                (root / folder / "image-release.json").write_bytes(raw)
            env = {k: v for k, v in publication.environment().items()
                   if k.startswith(("GITHUB_", "RUNNER_")) and not k.endswith("TOKEN")}
            outputs = root / "outputs"
            env.update(PATH=os.environ["PATH"], RUNNER_TEMP=directory, GITHUB_OUTPUT=str(outputs))
            subprocess.run(["/bin/bash", "-eu", "-c", textwrap.dedent(receipt_step)],
                           cwd=app, env=env, timeout=10, check=True)
            result = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
            self.assertEqual(result, {"attempt": "2", "sha256": ci.sha(raw), "image": value["image"]})
            env.update(GITHUB_RUN_ATTEMPT="3", IMAGE_ATTEMPT=result["attempt"],
                       RECEIPT_SHA256=result["sha256"], PUBLISHED_IMAGE=result["image"])
            for key in ("revision", "source_run", "source_attempt", "artifact_id", "artifact_sha256"):
                env["SUITE_" + key.upper()] = str(value["request"][key])
            done = subprocess.run(["/bin/bash", "-eu", "-c", command], cwd=app, env=env,
                                  timeout=10, capture_output=True, check=True)
            self.assertEqual(json.loads(done.stdout), {"tag": expected["tag"], "digest": expected["manifest"]})
            for name, field in (("manifest.json", "manifest"), ("bundle.tar", "bundle")):
                self.assertEqual("sha256:" + ci.sha((root / "suite-bundle" / name).read_bytes()), expected[field])

    def test_main_push_and_manual_build_keep_the_source_attempt(self):
        request = fixture.request()
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                env = publication.environment()
                env["GITHUB_EVENT_NAME"] = event
                if event == "push":
                    env["GITHUB_SHA"] = env["GITHUB_WORKFLOW_SHA"] = request["revision"]
                    env["GITHUB_WORKFLOW_REF"] = ci.SOURCE + "/.github/workflows/ci.yaml@refs/heads/main"
                    env["GITHUB_RUN_ID"] = str(request["source_run"])
                for key in ("revision", "source_run", "source_attempt", "artifact_id", "artifact_sha256"):
                    env["SUITE_" + key.upper()] = str(request[key])
                env["SUITE_PARENT_METADATA"] = json.dumps(request["parent"])
                parsed = image.from_environment(env)
                self.assertEqual(parsed, request)
                self.assertEqual(image.environment(parsed, env), (int(env["GITHUB_RUN_ID"]), 2))
                rows = fixture.source_api()
                rows["actions/runs/20"]["event"] = event
                if event == "push":
                    # A retry of the image job reuses the original successful archive.
                    rows["actions/runs/20"]["run_attempt"] = 2
                    rows["actions/runs/20/attempts/2/jobs?per_page=100"] = {
                        "total_count": 1, "jobs": [{"name": "Build CI image"}],
                    }
                self.assertEqual(ci.source(parsed, rows.__getitem__)["attempt"], 1)
                with self.assertRaises(ValueError):
                    ci.source(dict(parsed, source_attempt=2), rows.__getitem__)

    def test_unqualified_or_mutable_parent_is_refused(self):
        parent = fixture.request()["parent"]
        with self.assertRaises(ValueError):
            ci.parent(dict(parent, image=ci.PARENT + ":latest"))
        parent["context_files"]["Dockerfile"] = ci.sha(b"unreviewed recipe")
        with self.assertRaises(ValueError):
            ci.php(parent)

    def test_release_archive_builds_on_the_qualified_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release, result = package(root)
            request = fixture.request()
            self.assertEqual(result["attempt"], str(request["source_attempt"]))
            request["artifact_sha256"] = result["sha256"]
            artifact = io.BytesIO()
            with zipfile.ZipFile(artifact, "w") as archive:
                archive.write(release, release.name)
            payload = ci.envelope(request, artifact.getvalue())
            with self.assertRaises(ValueError):
                ci.envelope(dict(request, artifact_sha256=ci.sha(artifact.getvalue())), artifact.getvalue())
            tar = ci.decompress(payload)
            with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
                self.assertEqual({f.name for f in archive if f.isfile()}, {"./" + n for n in CODE + ["REVISION"]})

            self.assertEqual(ci.php(request["parent"]), "8.4.28")
            context = root / "context"
            receipt = ci.prepare(request, tar, context)
            self.assertEqual(receipt["parent"], request["parent"]["image"])
            self.assertEqual(receipt["artifact_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual((context / "Dockerfile").read_text().splitlines()[0], "FROM " + receipt["parent"])
            self.assertEqual((context / "seed/REVISION").read_text(), fixture.REV + "\n")
            for name in CODE:
                self.assertEqual((context / "seed" / name).read_text(), name)
            with self.assertRaises(ValueError):
                ci.prepare(dict(request, revision="a" * 40), tar, root / "wrong-revision")


if __name__ == "__main__":
    unittest.main()
