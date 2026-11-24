"""Exercise stream-specific ACC packaging without an index or registry."""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from test_workflow_policy import evaluate

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("prepare_acc", ROOT / ".github/scripts/prepare-acc-package.py")
PACKAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGE)


class RehearsalPackaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = ROOT / ".github/workflows/acc-provision-rehearsal.yml"
        cls.jobs = yaml.safe_load(workflow.read_text())["jobs"]

    def test_package_build_and_publication_use_different_runners(self):
        prepare = self.jobs["prepare"]
        publish = self.jobs["publish"]
        self.assertNotIn("environment", prepare)
        self.assertNotIn("secrets.", str(prepare))
        self.assertNotIn("secrets.", str(self.jobs["resolve"]))
        self.assertEqual(publish["environment"], "gha-rehearsal")
        self.assertNotIn("setup.py", str(publish))
        self.assertNotIn("make -C", str(publish))
        checkouts = [step["with"] for step in publish["steps"] if step.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual([checkout["repository"] for checkout in checkouts], ["anmol372/cicd"])
        download = next(step for step in publish["steps"] if step.get("uses", "").startswith("actions/download-artifact@"))
        self.assertEqual(download["if"], "inputs.operation == 'publish-package'")
        self.assertEqual(download["with"]["name"], "${{ needs.prepare.outputs.artifact }}")
        for operation, result, publish_enabled, expected in [
            ("publish-package", "success", "true", True),
            ("publish-package", "success", "", False),
            ("publish-package", "failure", "true", False),
            ("refresh-image-status", "skipped", "true", True),
            ("refresh-image-status", "skipped", "false", False),
            ("refresh-image-status", "failure", "true", False),
        ]:
            with self.subTest(operation=operation, result=result, publish_enabled=publish_enabled):
                context = {"inputs": {"operation": operation},
                           "needs": {"resolve": {"result": "success", "outputs": {"publish-enabled": publish_enabled}},
                                     "prepare": {"result": result}}}
                self.assertEqual(evaluate(" ".join(publish["if"].split()), context), expected)

    def test_only_package_index_failure_enables_upload_continuation(self):
        upload = next(step for step in self.jobs["publish"]["steps"] if step.get("id") == "upload")
        route = next(step for step in self.jobs["publish"]["steps"] if step.get("id") == "status-route")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / "python3"
            python.write_text(f"#!{sys.executable}\nimport os, sys\nsys.exit(int(os.environ['UPLOAD_RESULT']))\n")
            python.chmod(0o755)
            for result, eligible in [(0, False), (1, False), (3, True)]:
                with self.subTest(result=result):
                    output = root / f"output-{result}"
                    env = {"PATH": directory + os.pathsep + os.environ["PATH"], "GITHUB_OUTPUT": str(output),
                           "CICD_DIR": directory, "CI_ARTIFACT_DIR": directory, "PACKAGE_ARTIFACT": str(root / "package"),
                           "UPLOAD_RESULT": str(result)}
                    completed = subprocess.run(["bash", "-c", upload["run"]], env=env, capture_output=True)
                    self.assertEqual(completed.returncode, result)
                    self.assertEqual(output.exists(), eligible)
                    if eligible:
                        self.assertEqual(output.read_text(), "refresh-eligible=true\n")
                    for stream in ("release", "z"):
                        context = {"inputs": {"operation": "publish-package", "stream": stream}, "steps": {
                            "evidence": {"outcome": "success"},
                            "upload": {"outcome": "success" if result == 0 else "failure",
                                       "outputs": {"refresh-eligible": "true" if eligible else ""}},
                        }}
                        self.assertEqual(evaluate(" ".join(route["if"].split()), context),
                                         result == 0 or (eligible and stream == "release"))

    def test_testpypi_destination_preserves_release_stream_pins(self):
        base, upstream = "0.0.20261124.1", "a378a7d"
        examples = [("z", ".dev31", ".z"), ("rc", "rc2", ".rc2"),
                    ("release", "", ""), ("post", ".post1", "")]
        for stream, package_suffix, image_suffix in examples:
            with self.subTest(stream=stream), tempfile.TemporaryDirectory() as directory:
                repo = Path(directory)
                provision = repo / "provision"
                package = provision / "acc_provision"
                package.mkdir(parents=True)
                for name in ("versions.yaml", "acc_provision.py"):
                    shutil.copyfile(ROOT / "provision/acc_provision" / name, package / name)
                shutil.copyfile(ROOT / "provision/setup.py", provision / "setup.py")
                pins_file = package / "versions.yaml"
                pins_file.write_text("# Keep other release settings\n" + pins_file.read_text())
                family = 6.1
                if stream == "post":
                    setup = provision / "setup.py"
                    setup.write_text(setup.read_text().replace("version='6.1.", "version='6.10."))
                    pins_file.write_text(pins_file.read_text().replace(
                        "  6.1:", '  6.1:\n    unaffected: keep\n  "6.10":'))
                    family = "6.10"
                version = base + package_suffix

                def make_archive(command, **_):
                    (Path(command[-1]) / f"acc_provision-{version}.tar.gz").write_bytes(b"test sdist")

                route = {"version": version, "stream": stream, "index": "testpypi", "rehearsal": True,
                         "mode": "preview" if stream == "z" else "production"}
                with patch.object(PACKAGE.subprocess, "run", side_effect=make_archive):
                    result = PACKAGE.prepare(repo, route, base, upstream, repo / "dist")
                self.assertEqual(result["version"], version)
                self.assertEqual(result["index"], "testpypi")
                self.assertTrue(pins_file.read_text().startswith("# Keep other release settings\n"))
                versions = yaml.safe_load(pins_file.read_text())["versions"]
                selected = versions[family]
                if stream == "post":
                    self.assertEqual(versions[6.1], {"unaffected": "keep"})
                pins = {selected[key] for key in PACKAGE.IMAGE_KEYS}
                self.assertEqual(pins, {f"{base}.{upstream}{image_suffix}"})
                self.assertIn('"image_prefix": "quay.io/anmrasto"', (package / "acc_provision.py").read_text())


if __name__ == "__main__":
    unittest.main()
