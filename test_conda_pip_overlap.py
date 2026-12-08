import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

import zstandard

from examples.make_controls import generate

HERE = Path(__file__).resolve().parent


class CommandTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        generate(self.root)
        self.input = self.root / "positive/base.yml"
        self.lock = json.loads(self.input.read_bytes())

    def invoke(self, code, verify=True, lock=None, platform="linux-64"):
        if lock is None:
            self.input.write_text(json.dumps(self.lock))
            lock = self.input
        args = [sys.executable, "-B", str(HERE / "conda_pip_overlap.py"), str(lock), "--platform", platform]
        if verify:
            args.append("--verify-files")
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout[:2000])
        return json.loads(result.stdout)["pairs"] if result.stdout else None

    def test_name_and_content_controls(self):
        for case, status in (("positive", "different"), ("a", "identical")):
            lock = self.root / case / "base.yml"
            pair, = self.invoke(2, False, lock)
            self.assertEqual(pair["mapped_name"], "demo-pkg")
            checked, = self.invoke(2, lock=lock)
            files = checked.pop("files")
            self.assertEqual(checked, pair)
            self.assertEqual((files["status"], files["shared"]), (status, 1))
            if status == "different":
                row, = files["differences"]
                self.assertEqual(row["pip_sha256"], hashlib.sha256(b"two\n").hexdigest())
                self.assertEqual(row["conda_sha256"], hashlib.sha256(b"one\n").hexdigest())
            else:
                self.assertEqual(files["differences"], [])
                example = files["identical_example"]
                self.assertEqual(example["conda_sha256"], hashlib.sha256(b"one\n").hexdigest())
                self.assertEqual(example["conda_sha256"], example["pip_sha256"])

    def test_mapped_aliases(self):
        conda, pip = self.lock["package"][:2]
        for conda_name, pip_name, mapped in (
            ("boruta_py", "boruta", "boruta"),
            ("BORUTA_PY", "Boruta", "boruta"),
            ("pytorch", "torch", "torch"),
            ("Demo_Pkg", "demo..pkg", "demo-pkg"),
        ):
            with self.subTest(conda=conda_name, pip=pip_name):
                self.lock["package"] = [dict(conda, name=conda_name), dict(pip, name=pip_name)]
                pair, = self.invoke(2, verify=False)
                self.assertEqual(pair, {
                    "platform": "linux-64",
                    "conda": {"name": conda_name, "version": conda["version"]},
                    "pip": {"name": pip_name, "version": pip["version"]},
                    "mapped_name": mapped,
                })

    def test_multiple_mapped_names(self):
        conda, pip = self.lock["package"][:2]
        regular = "opencv-python"
        headless = "opencv-python-headless"
        for selected, expected in (
            ([regular], [regular]),
            ([headless], [headless]),
            ([headless, "unrelated", regular], [regular, headless]),
            (["unrelated", "opencv"], []),
        ):
            with self.subTest(selected=selected):
                self.lock["package"] = [dict(conda, name="opencv")] + [
                    dict(pip, name=name) for name in selected
                ]
                pairs = self.invoke(2 if expected else 0, verify=False)
                self.assertEqual(
                    [(p["conda"]["name"], p["pip"]["name"], p["mapped_name"]) for p in pairs],
                    [("opencv", name, name) for name in expected],
                )

    def test_separate_environments(self):
        for name, platform in (("b/base", "linux-64"), ("b/base", "linux-aarch64"),
                               ("c/base", "linux-64"), ("c/other", "linux-64")):
            for verify in (False, True):
                self.assertEqual(self.invoke(0, verify, self.root / (name + ".yml"), platform), [])

    def test_archive_errors_retain_pair(self):
        record = self.lock["package"][1]
        old = record["url"]
        for case in ("missing hash", "mismatch", "unavailable", "unsupported"):
            with self.subTest(case=case):
                path = self.root / "source.tgz"
                path.write_bytes(b"sample")
                expected = hashlib.sha256(path.read_bytes()).hexdigest()
                record["url"] = old if case in ("missing hash", "mismatch") else path.as_uri()
                record["hash"]["sha256"] = None if case == "missing hash" else expected
                if case == "unavailable":
                    path.unlink()
                self.invoke(2, False)
                files = self.invoke(3)[0]["files"]
                self.assertEqual(files["status"], "undetermined")
                self.assertNotIn("shared", files)
                self.assertIn("error", files["artifacts"]["pip"])

    def test_missing_url_is_invalid_v1(self):
        del self.lock["package"][1]["url"]
        self.assertIsNone(self.invoke(3))

    def test_unknown_target_python(self):
        self.lock["package"].pop()
        self.assertEqual(self.invoke(3)[0]["files"]["status"], "undetermined")

    def replace_archive(self, side, path):
        self.lock["package"][side].update(url=path.as_uri(), hash={
            "md5": hashlib.md5(path.read_bytes()).hexdigest(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    def test_wheel_spread_and_complete_comparison(self):
        path = self.root / "demo_pkg-2-py3-none-any.whl"
        def wheel(scheme, content=b"sample"):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("demo_pkg-2.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
                archive.writestr("demo_pkg-2.data/" + scheme, content)
            self.replace_archive(1, path)
        wheel("purelib/demo/__init__.py", b"one\n")
        self.assertEqual(self.invoke(2)[0]["files"]["status"], "identical")
        wheel("data/share/other")
        self.assertEqual(self.invoke(2)[0]["files"]["status"], "disjoint")
        wheel("unknown/demo")
        self.assertEqual(self.invoke(3)[0]["files"]["status"], "undetermined")
        wheel("data/../demo")
        self.assertEqual(self.invoke(3)[0]["files"]["status"], "undetermined")

    def test_conda_v2_noarch_and_target_version(self):
        path = self.root / "demo.conda"
        with zipfile.ZipFile(path, "w") as outer:
            outer.writestr("metadata.json", '{"conda_pkg_format_version":2}')
            for component, members in (
                ("info", {"info/index.json": b'{"noarch":"python","subdir":"noarch"}'}),
                ("pkg", {"site-packages/demo/__init__.py": b"content", "info/licenses/LICENSE": b"example"})):
                data = io.BytesIO()
                with tarfile.open(fileobj=data, mode="w") as archive:
                    for name, payload in members.items():
                        member = tarfile.TarInfo(name)
                        member.size = len(payload)
                        archive.addfile(member, io.BytesIO(payload))
                outer.writestr(component + "-demo.tar.zst", zstandard.ZstdCompressor().compress(data.getvalue()))
        self.replace_archive(0, path)
        self.lock["package"][-1]["version"] = "3.10.7"
        row, = self.invoke(2)[0]["files"]["differences"]
        self.assertEqual(row["path"], "lib/python3.10/site-packages/demo/__init__.py")

    def test_damaged_payload_after_valid_member(self):
        path = self.root / "broken.whl"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("demo-1.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
            archive.writestr("demo/__init__.py", b"one\n")
            archive.writestr("last.txt", b"payload-with-stored-crc")
        path.write_bytes(path.read_bytes().replace(b"payload-with-stored-crc", b"payload-with-broken-crc"))
        self.replace_archive(1, path)
        files = self.invoke(3)[0]["files"]
        self.assertEqual(files["status"], "undetermined")
        self.assertNotIn("identical_example", files)

    def test_selection_and_version(self):
        self.lock["package"][1]["version"] = self.lock["package"][0]["version"]
        self.lock["package"][0].pop("category")
        self.assertEqual(len(self.invoke(2, False)), 1)
        for key, value in (("optional", True), ("category", "dev")):
            self.lock["package"][1][key] = value
            self.assertEqual(self.invoke(0), [])
            self.lock["package"][1][key] = False if key == "optional" else "main"


if __name__ == "__main__":
    unittest.main()
