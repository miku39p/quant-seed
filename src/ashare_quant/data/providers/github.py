"""The fixed investment_data release source. No caller-supplied URLs or paths."""

import hashlib
import json
import re
import shutil
import tarfile
import time
from dataclasses import replace
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import Progress, Release

REPO = "chenditc/investment_data"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
ARCHIVE = "qlib_bin.tar.gz"
MANIFEST = "qlib_bin.manifest.json"
MIB = 1024**2
MAX_MANIFEST = 64 * 1024
MAX_BYTES = 2048 * MIB
MEMBER = re.compile(r"calendars/day(?:_future)?\.txt|instruments/[a-z0-9_]+\.txt|"
                    r"features/[a-z0-9]{1,20}/[a-z0-9_]+\.day\.bin")
DIRECTORY = re.compile(r"calendars|instruments|features(?:/[a-z0-9]{1,20})?")


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in {"github.com", "release-assets.githubusercontent.com",
                                                       "objects.githubusercontent.com"}:
            raise ValueError("GitHub 下载重定向地址无效")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    request = Request(url, headers={"User-Agent": "quant-seed-market", "Accept-Encoding": "identity"})
    for attempt in range(3):
        try:
            return build_opener(ReleaseRedirect).open(request, timeout=25)
        except HTTPError as exc:
            exc.close()
            if exc.code in (403, 429):
                raise ValueError("GitHub 拒绝访问或请求过于频繁，请稍后重试") from None
            if attempt == 2 or exc.code not in (500, 502, 503, 504):
                raise ValueError(f"GitHub 请求失败（HTTP {exc.code}）") from None
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise ValueError("无法连接 GitHub，请检查网络后重试") from None
        time.sleep(2**attempt)


def release_info(doc):
    try:
        tag = doc["tag_name"]
        if (date.fromisoformat(tag).isoformat() != tag or doc["draft"] or doc["prerelease"]):
            raise ValueError
        asset, = [a for a in doc["assets"] if a["name"] == ARCHIVE and a["state"] == "uploaded"]
        manifest, = [a for a in doc["assets"] if a["name"] == MANIFEST and a["state"] == "uploaded"]
        digest, size = asset["digest"], asset["size"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest) or type(size) is not int or not 0 < size <= MAX_BYTES:
            raise ValueError
        return Release(tag, size, digest[7:])
    except (KeyError, ValueError, TypeError):
        raise ValueError("GitHub 发布信息无效，请检查日期、行情包大小和 SHA-256") from None


def manifest_target(release, raw):
    """The release tag is the publication date; the manifest names the last trading day it covers."""
    try:
        doc = json.loads(raw)
        target = doc["target_trade_date"]
        if (doc["release_tag"] != release.version or doc["archive_sha256"] != "sha256:" + release.sha256
                or doc["archive_size_bytes"] != release.size or not isinstance(target, str)
                or date.fromisoformat(target).isoformat() != target or target > release.version):
            raise ValueError
        return target
    except (KeyError, ValueError, TypeError):
        raise ValueError("GitHub 发布的 manifest 与行情包不一致，请检查交易日和 SHA-256") from None


def space(path, required):
    if shutil.disk_usage(path).free < required:
        raise ValueError(f"磁盘空间不足，当前步骤至少需要 {(required+MIB-1)//MIB} MiB（含预留空间）")


def required_space(size, reserve):
    """Archive, extracted snapshot and headroom, plus the configured reserve."""
    return size + reserve + size * 3 // 2


def download(release, target, progress, reserve):
    space(target.parent, required_space(release.size, reserve))
    url = f"https://github.com/{REPO}/releases/download/{release.version}/{ARCHIVE}"
    received, digest = 0, hashlib.sha256()
    next_check = 16 * MIB
    deadline = time.monotonic() + 30 * 60
    with fetch(url) as response, target.open("xb") as stream:
        read = getattr(response, "read1", response.read)
        while chunk := read(MIB):
            if time.monotonic() > deadline:
                raise ValueError("行情包下载超时，请重试")
            received += len(chunk)
            if received > release.size:
                raise ValueError("下载数据超出发布文件大小")
            if received >= next_check:
                next_check += 16 * MIB
                space(target.parent, reserve + release.size - received + MIB)
            stream.write(chunk)
            digest.update(chunk)
            progress("下载行情包", received * 65 // release.size)
    progress("核对 SHA-256", 66)
    if received != release.size or digest.hexdigest() != release.sha256:
        raise ValueError("下载不完整或 SHA-256 不匹配，请重试")


def unpack(archive, root, progress, reserve):
    """Only copy Qlib files. Do not honor tar permissions, links, devices or absolute paths."""
    root.mkdir()
    size, pending = 0, 0
    with archive.open("rb") as stream, tarfile.open(fileobj=stream, mode="r|gz") as tar:
        for count, item in enumerate(tar, 1):
            if count > 120000 or item.size < 0 or item.size > 8*MIB or item.issparse():
                raise ValueError("行情包文件数量或文件大小异常")
            name = item.name.removeprefix("./")
            if name == "qlib_bin" and item.isdir():
                continue
            if not name.startswith("qlib_bin/"):
                raise ValueError("行情包顶层目录异常")
            name = name[len("qlib_bin/"):]
            path = root / name
            if item.isdir() and DIRECTORY.fullmatch(name):
                path.mkdir(parents=True, exist_ok=True)
                continue
            if not item.isreg() or not MEMBER.fullmatch(name):
                raise ValueError("行情包包含非预期的路径或文件类型")
            size += item.size
            if size > MAX_BYTES:
                raise ValueError("解压后数据超出大小限制")
            if pending < item.size:
                pending = 16*MIB
                space(root, reserve + pending + 8*MIB)
            pending -= item.size + 4096
            path.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(item) as source, path.open("xb") as out:
                shutil.copyfileobj(source, out, length=65536)
            if count % 256 == 0:
                progress("解压行情包", 67 + 24 * stream.tell() // archive.stat().st_size)
            tar.members.clear()
    space(root, reserve)


class GitHubProvider:
    key = "github"
    name = "GitHub · investment_data"
    mode = "full"

    def latest(self):
        with fetch(LATEST) as response:
            raw = response.read(MIB + 1)
        if len(raw) > MIB:
            raise ValueError("GitHub 发布信息过大")
        release = release_info(json.loads(raw))
        with fetch(f"https://github.com/{REPO}/releases/download/{release.version}/{MANIFEST}") as response:
            manifest = response.read(MAX_MANIFEST + 1)
        if len(manifest) > MAX_MANIFEST:
            raise ValueError("GitHub 发布的 manifest 过大")
        return replace(release, target=manifest_target(release, manifest))

    def prepare(self, release: Release, work: Path, progress: Progress, reserve: int) -> Path:
        archive, root = work / ARCHIVE, work / "snapshot"
        download(release, archive, progress, reserve)
        progress("解压行情包", 67)
        unpack(archive, root, progress, reserve)
        archive.unlink()
        return root
