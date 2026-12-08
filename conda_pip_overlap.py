"""Flag selected conda/pip pairs in one unified v1 lock for one prefix."""
import argparse
from collections import defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import zlib

try:
    import yaml
    from jsonschema import Draft7Validator
except ImportError as exc:
    print(f"conda-pip-overlap requires PyYAML and jsonschema: {exc}", file=sys.stderr)
    sys.exit(3)


HERE = Path(__file__).resolve().parent
MAPPING_SHA256 = "ea004563fc87b7e7dad5b98ddcd0a81b6511c88fba1d84b18c24ce279ec4c718"


class InputParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: {message}\n")


class LockLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        # Check explicit keys before SafeLoader expands YAML merge overrides.
        if not isinstance(node, yaml.MappingNode):
            return super().construct_mapping(node, deep)
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise ValueError(f"invalid mapping key at line {key.start_mark.line + 1}")
            value = key.value if key.tag == "tag:yaml.org,2002:merge" else self.construct_object(key)
            if not isinstance(value, str):
                raise ValueError(f"expected string key at line {key.start_mark.line + 1}")
            if value in seen:
                raise ValueError(f"duplicate mapping key at line {key.start_mark.line + 1}")
            seen.add(value)
        return super().construct_mapping(node, deep)


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def reverse_mapping():
    raw = gzip.decompress((HERE / "grayskull_pypi_mapping.json.gz").read_bytes())
    if sha256(raw).hexdigest() != MAPPING_SHA256:
        raise ValueError("official mapping SHA-256 mismatch")
    by_conda = defaultdict(set)
    for entry in json.loads(raw).values():
        by_conda[normalize(entry["conda_name"])].add(normalize(entry["pypi_name"]))
    return by_conda


def read_lock(path, platform):
    lock = yaml.load(path.read_bytes(), Loader=LockLoader)
    if not isinstance(lock, dict) or type(lock.get("version")) is not int or lock["version"] != 1:
        raise ValueError("expected unified lock version 1")

    # The upstream v1 model also accepts a channel string as shorthand.
    metadata = lock.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("channels"), list):
        metadata["channels"] = [
            {"url": ch, "used_env_vars": []} if isinstance(ch, str) else ch
            for ch in metadata["channels"]
        ]
    schema_bytes = (HERE / "conda-lock-v1.schema.json").read_bytes()
    if sha256(schema_bytes).hexdigest() != "bbb37573225ee5239c1da37e3e50bfc47fe7669bf9cd0329043686cc2384d837":
        raise ValueError("upstream v1 schema SHA-256 mismatch")
    schema = json.loads(schema_bytes)
    error = next(Draft7Validator(schema).iter_errors(lock), None)
    if error:
        raise ValueError(f"invalid v1 lock at {error.json_path} ({error.validator})")
    platforms = metadata["platforms"]
    if platform not in platforms or platform not in metadata["content_hash"]:
        raise ValueError(f"missing platform in metadata: {platform}")

    present = False
    keys = set()
    selected = []
    for i, record in enumerate(lock["package"]):
        if record["platform"] not in platforms:
            raise ValueError(f"package[{i}].platform is undeclared")
        category = record.get("category", "main")
        key = (record["manager"], record["name"], record["platform"], category)
        if key in keys:
            raise ValueError(f"duplicate package and category in package[{i}]")
        keys.add(key)
        if not category.strip() or any(not record[k].strip() for k in ("name", "version", "platform", "url")):
            raise ValueError(f"empty field in package[{i}]")
        hashes = record["hash"]
        if record["manager"] == "conda" and not hashes.get("md5"):
            raise ValueError(f"missing conda md5 in package[{i}]")
        for key, width in (("md5", 32), ("sha256", 64)):
            value = hashes.get(key)
            if value is not None and not re.fullmatch(f"[0-9a-fA-F]{{{width}}}", value):
                raise ValueError(f"invalid {key} in package[{i}]")
        if record["platform"] == platform:
            present = True
            if category == "main" and not record["optional"]:
                selected.append(record)
    if not present:
        raise ValueError(f"no package records for platform: {platform}")
    return selected


def find_pairs(records, platform, mapping):
    pip_by_name = defaultdict(list)
    for p in records:
        if p["manager"] == "pip":
            pip_by_name[normalize(p["name"])].append({"name": p["name"], "version": p["version"]})

    pairs = []
    for c in records:
        if c["manager"] != "conda":
            continue
        name = normalize(c["name"])
        for mapped in sorted(mapping.get(name, (name,))):
            for p in pip_by_name.get(mapped, ()):
                pairs.append({"platform": platform, "conda": {"name": c["name"], "version": c["version"]},
                              "pip": p, "mapped_name": mapped})
    return pairs


def main():
    parser = InputParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("lock", type=Path)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--verify-files", action="store_true",
                        help="download matched artifacts, verify SHA-256 and compare regular files")
    args = parser.parse_args()
    try:
        records = read_lock(args.lock, args.platform)
        pairs = find_pairs(records, args.platform, reverse_mapping())
    except (OSError, ValueError, EOFError, zlib.error, yaml.YAMLError, RecursionError) as exc:
        print(f"conda-pip-overlap: {exc}", file=sys.stderr)
        return 3
    incomplete = False
    if args.verify_files:
        from artifacts import compare
        by_name = {(p["manager"], p["name"]): p for p in records}
        for pair in pairs:
            pair["files"] = compare(pair, by_name, records)
            incomplete |= pair["files"]["status"] == "undetermined"
    print(json.dumps({"platform": args.platform, "selected": len(records), "pairs": pairs}, ensure_ascii=False))
    if incomplete:
        return 3
    return 2 if pairs else 0


if __name__ == "__main__":
    sys.exit(main())
