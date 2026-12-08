"""Check the three issue examples against their public sources and distribution bytes."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent


def fetch(url):
    with urlopen(url, timeout=120) as response:
        return response.read()


def extract(example):
    post = json.loads(fetch(example["issue_api"]))
    body = post["body"].replace("\r\n", "\n")
    if example["attachment"]:
        assert example["attachment"] in body
        return fetch(example["attachment"])
    blocks = re.findall(r"^`{3}[^\n]*\n(.*?)^`{3}", body, re.M | re.S)
    block, = [text for text in blocks if re.search("^version: 1$", text, re.M)]
    if block.startswith("$"):
        block = block[block.index("\nversion: 1") + 1:]
    return block.encode()


def check(example, folder):
    lock = folder / "conda-lock.yml"
    source = extract(example)
    sha = hashlib.sha256(source).hexdigest()
    assert sha == example["lock_sha256"], (example["name"], "lock SHA-256", sha)
    lock.write_bytes(source)
    for flags in ([], ["--verify-files"]):
        result = subprocess.run([sys.executable, "-B", str(HERE / "conda_pip_overlap.py"), str(lock),
                                 "--platform", "linux-64", *flags], capture_output=True)
        if result.returncode != 2:
            raise ValueError((example["name"], result.returncode, result.stderr, result.stdout[:4000]))
        pair, = json.loads(result.stdout)["pairs"]
        assert pair["platform"] == "linux-64" and all(pair[k] == example[k] for k in ("conda","pip"))
        if flags:
            files = pair["files"]
            assert files["status"] == "different" and files["shared"] == example["shared"]
            assert len(files["differences"]) == example["different"] and example["witness"] in files["differences"]
            for side, receipt in files["artifacts"].items():
                assert receipt["actual_sha256"] == receipt["expected_sha256"] == example["archive_sha256"][side]
            print(example["name"], sha, pair["conda"], pair["pip"], files["status"], files["shared"], len(files["differences"]), flush=True)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run without Python optimization so assertions are enabled.")
    for entry in json.loads((HERE / "originals.json").read_bytes()):
        with tempfile.TemporaryDirectory() as work:
            check(entry, Path(work))
