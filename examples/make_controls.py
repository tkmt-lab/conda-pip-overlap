"""Materialize two small distributions and one unified lock per prefix."""
import argparse
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import tarfile
import zipfile


def wheel(path, payload):
    stem = "demo_pkg-2.dist-info"
    members = {
        "demo/__init__.py": payload,
        f"{stem}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{stem}/METADATA": b"Metadata-Version: 2.1\nName: demo-pkg\nVersion: 2\n",
    }
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for member, data in members.items():
        checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        writer.writerow((member, "sha256=" + checksum, len(data)))
    writer.writerow((f"{stem}/RECORD", "", ""))
    members[f"{stem}/RECORD"] = record.getvalue().encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(zipfile.ZipInfo(name), data)


def conda(path, relative_path, payload):
    index = dict(name="Demo_Pkg", version="1", build="0", build_number=0, subdir="linux-64", depends=[])
    members = {relative_path: payload, "info/index.json": json.dumps(index).encode(),
               "info/files": (relative_path + "\n").encode()}
    with tarfile.open(path, "w:bz2") as archive:
        for name, data in members.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))


def generate(root):
    inputs = json.loads(Path(__file__).with_name("inputs.json").read_bytes())
    for case in inputs["controls"]["cases"]:
        case_id = case["id"]
        base = inputs["controls"]["positive"]
        pip_side = {**base["pip"], **case["pip_override"]}
        folder = root / case_id
        folder.mkdir(parents=True, exist_ok=True)
        for name, template in inputs["templates"].items():
            if name.split("/")[0] != case_id:
                continue
            for record in template["package"]:
                path = folder / record["url"].rsplit("/", 1)[1]
                if record["manager"] == "conda":
                    conda(path, base["conda"]["relative_path"], base["conda"]["utf8"].encode())
                else:
                    wheel(path, pip_side["utf8"].encode())
                raw = path.read_bytes()
                record.update(url=path.resolve().as_uri(), hash={"md5": hashlib.md5(raw).hexdigest(),
                                                                "sha256": hashlib.sha256(raw).hexdigest()})
            for target in template["metadata"]["platforms"]:
                # Supplies only the target layout, and is never a matched artifact.
                template["package"].append(dict(name="python", version="3.11.9", manager="conda",
                    platform=target, optional=False, url="https://example.invalid/python.conda",
                    hash={"md5": "0" * 32}))
            (root / name).write_text(json.dumps(template, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    generate(parser.parse_args().directory)
