"""Compare regular archive members in the target prefix without extracting them."""
import bz2
from email.parser import BytesParser
import hashlib
from http.client import HTTPException
import json
from pathlib import PurePosixPath
import re
import stat
import tarfile
import tempfile
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
import zipfile
import zlib

CHUNK = 1024 * 1024


def digest(stream, copy=None):
    h = hashlib.sha256()
    while chunk := stream.read(CHUNK):
        h.update(chunk)
        if copy is not None:
            copy.write(chunk)
    return h.hexdigest()


def relative(path):
    while path.startswith("./"):
        path = path[2:]
    if not path or any(p in {"", ".", ".."} for p in path.split("/")) or "\\" in path or ":" in path or "\0" in path:
        raise ValueError(f"ambiguous archive path {path!r}")
    return path


def placement(records, platform):
    versions = [p["version"] for p in records if p["manager"] == "conda" and p["name"] == "python"]
    if len(versions) != 1 or not (match := re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", versions[0])):
        raise ValueError("target needs one selected CPython major.minor version")
    if not platform.startswith(("linux-", "osx-", "win-")):
        raise ValueError(f"unsupported target platform {platform}")
    if any(p["name"] in {"pypy", "python-freethreading"} and p["manager"] == "conda"
           for p in records) or any("cp%st" % "".join(match.groups()) in p["url"] for p in records if p["name"] == "python"):
        raise ValueError("unsupported interpreter layout")
    windows = platform.startswith("win-")
    site = "Lib/site-packages" if windows else f"lib/python{'.'.join(match.groups())}/site-packages"
    return site, "Scripts" if windows else "bin"


def wheel_files(disk, site, scripts):
    files = {}
    with zipfile.ZipFile(disk) as archive:
        meta = [i for i in archive.infolist() if re.fullmatch(r"[^/]+\.dist-info/WHEEL", i.filename)]
        if len(meta) != 1 or meta[0].file_size > CHUNK:
            raise ValueError("missing or ambiguous wheel metadata")
        headers = BytesParser().parsebytes(archive.read(meta[0]))
        if headers.get("Wheel-Version") != "1.0" or headers.get("Root-Is-Purelib", "").lower() not in {"true", "false"}:
            raise ValueError("unsupported WHEEL layout")
        data = meta[0].filename.removesuffix(".dist-info/WHEEL") + ".data"
        schemes = {"purelib": site, "platlib": site, "scripts": scripts, "data": ""}
        for item in archive.infolist():
            if item.is_dir():
                continue
            path = relative(item.filename)
            mode = stat.S_IFMT(item.external_attr >> 16)
            if mode not in {0, stat.S_IFREG}:
                raise ValueError(f"unsupported wheel member type {path}")
            top, _, rest = path.partition("/")
            if top == data:
                scheme, _, rest = rest.partition("/")
                if scheme not in schemes or not rest:
                    raise ValueError(f"unsupported wheel data path {path}")
                dest = "/".join(filter(None, (schemes[scheme], rest)))
            else:
                dest = f"{site}/{path}"
            if dest in files:
                raise ValueError(f"duplicate wheel destination {dest}")
            with archive.open(item) as member:
                files[dest] = digest(member)
    return files


class StrictInfo(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        # tarfile normally treats some invalid subsequent headers as end-of-archive.
        try:
            return super().fromtarfile(archive)
        except (tarfile.InvalidHeaderError, tarfile.EmptyHeaderError, tarfile.TruncatedHeaderError) as exc:
            raise ValueError("incomplete or invalid tar header") from exc


def scan_tar(stream, files, links, metadata, component):
    with tarfile.open(fileobj=stream, mode="r|", bufsize=CHUNK, tarinfo=StrictInfo) as archive:
        for item in archive:
            if item.isdir():
                continue
            path = relative(item.name)
            info = path.startswith("info/")
            if component == "info" and not info:
                raise ValueError(f"unexpected {component} component member {path}")
            if info:
                if path in {"info/index.json", "info/link.json"}:
                    if path in metadata or not item.isfile() or item.size > CHUNK:
                        raise ValueError(f"invalid {path}")
                    metadata[path] = json.load(archive.extractfile(item))
                continue
            if path in files or path in links:
                raise ValueError(f"duplicate tar path {path}")
            if item.isfile():
                files[path] = digest(archive.extractfile(item))
            elif item.islnk():
                links[path] = relative(item.linkname)
            elif not item.issym():
                raise ValueError(f"unsupported tar member type {path}")
        # Consume the compressed frame and verify the tar end marker and padding.
        if archive.fileobj.read(512) != bytes(512):
            raise ValueError("missing tar end marker")
        while chunk := archive.fileobj.read(CHUNK):
            if chunk.strip(b"\x00"):
                raise ValueError("unexpected data after tar end")


def conda_files(disk, suffix, site, scripts):
    files, links, metadata = {}, {}, {}
    if suffix == ".conda":
        import zstandard
        with zipfile.ZipFile(disk) as archive:
            descriptors = [i for i in archive.infolist() if i.filename == "metadata.json"]
            if len(descriptors) != 1 or descriptors[0].file_size > CHUNK:
                raise ValueError("missing or ambiguous .conda metadata")
            descriptor = json.loads(archive.read(descriptors[0]))
            if not isinstance(descriptor, dict) or descriptor.get("conda_pkg_format_version") != 2:
                raise ValueError("unsupported .conda format version")
            for component in ("info", "pkg"):
                entries = [i for i in archive.infolist() if re.fullmatch(component + r"-[^/]+\.tar\.zst", i.filename)]
                if len(entries) != 1:
                    raise ValueError(f"expected one {component} component")
                with archive.open(entries[0]) as compressed, zstandard.ZstdDecompressor().stream_reader(compressed) as stream:
                    try:
                        scan_tar(stream, files, links, metadata, component)
                    except zstandard.ZstdError as exc:
                        raise ValueError("invalid zstd component") from exc
    else:
        with bz2.BZ2File(disk) as stream:
            scan_tar(stream, files, links, metadata, None)
    for path, target in links.items():
        visited = {path}
        while target in links:
            if target in visited:
                raise ValueError("cyclic tar hard link")
            visited.add(target)
            target = links[target]
        if target not in files:
            raise ValueError("tar hard link without regular target")
        files[path] = files[target]

    index = metadata.get("info/index.json")
    link = metadata.get("info/link.json", {})
    if not isinstance(index, dict) or not isinstance(link, dict):
        raise ValueError("invalid or missing conda metadata")
    kind = index.get("noarch")
    if "noarch" in link:
        desc = link["noarch"]
        if not isinstance(desc, dict) or "type" not in desc or kind not in (None, desc["type"]):
            raise ValueError("ambiguous conda noarch layout")
        kind = desc["type"]
    if kind not in (None, "generic", "python"):
        raise ValueError("unsupported conda noarch layout")
    if index.get("subdir") == "noarch" and kind is None:
        raise ValueError("unspecified noarch layout")
    if kind != "python":
        return files
    placed = {}
    for path, value in files.items():
        top, sep, rest = path.partition("/")
        dest = {"site-packages": site, "python-scripts": scripts}.get(top, top) + sep + rest
        if dest in placed:
            raise ValueError(f"duplicate conda destination {dest}")
        placed[dest] = value
    return placed


def inspect(record, records, platform, receipt):
    url, expected = receipt["url"], receipt["expected_sha256"]
    if not expected:
        raise ValueError("missing archive SHA-256")
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http", "file"} or parsed.username or parsed.password:
        raise ValueError("unsupported artifact URL")
    name = PurePosixPath(unquote(parsed.path)).name
    with tempfile.TemporaryFile() as disk:
        with urlopen(url, timeout=120) as response:
            receipt["retrieved_url"] = response.geturl()
            receipt["actual_sha256"] = digest(response, disk)
            receipt["bytes"] = disk.tell()
        if receipt["actual_sha256"] != expected.lower():
            raise ValueError("archive SHA-256 mismatch")
        disk.seek(0)
        site, scripts = placement(records, platform)
        if record["manager"] == "pip" and name.endswith(".whl"):
            files = wheel_files(disk, site, scripts)
        elif record["manager"] == "conda" and name.endswith((".conda", ".tar.bz2")):
            files = conda_files(disk, ".conda" if name.endswith(".conda") else ".tar.bz2", site, scripts)
        else:
            raise ValueError("unsupported distribution format")
    if platform.startswith("win-"):
        folded = {p.casefold(): v for p, v in files.items() if p.isascii() and not any(
            part.endswith((" ", ".")) for part in p.split("/"))}
        if len(folded) != len(files):
            raise ValueError("ambiguous Windows destination")
        files = folded
    receipt["regular_files"] = len(files)
    return files


def compare(pair, by_name, records):
    receipts, inventories = {}, {}
    result = {"status": "undetermined", "artifacts": receipts}
    for side in ("conda", "pip"):
        record = by_name[side, pair[side]["name"]]
        receipt = receipts[side] = {"url": record["url"], "expected_sha256": record["hash"].get("sha256")}
        try:
            inventories[side] = inspect(record, records, pair["platform"], receipt)
        except (OSError, EOFError, ValueError, RuntimeError, ImportError, HTTPException,
                tarfile.TarError, zipfile.BadZipFile, zlib.error) as exc:
            receipt["error"] = str(exc)
    if len(inventories) == 2:
        left, right = inventories["conda"], inventories["pip"]
        shared = sorted(left.keys() & right.keys())
        differences = [{"path": p, "conda_sha256": left[p], "pip_sha256": right[p]}
                       for p in shared if left[p] != right[p]]
        result.update(shared=len(shared), differences=differences,
                      status="different" if differences else "identical" if shared else "disjoint")
        if shared and not differences:
            path = shared[0]
            result["identical_example"] = {"path": path, "conda_sha256": left[path], "pip_sha256": right[path]}
    return result
