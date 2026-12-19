#!/usr/bin/env python3
"""Fetch every file of a Synology shared folder, given its gofile.me link.

    python3 fetch_synology_share.py https://gofile.me/<server>/<share> DEST [--workers 8]

Standard library only (Python 3.9 or newer), so it runs on a cluster node as it
is. A file already at DEST with the listed size is kept, so a stopped run
resumes; a partial download is written beside its target and renamed when
whole. ``DEST/share-manifest.json`` lists every file with its size and
SHA-256, and ``DEST/share-layout.txt`` gives one line per folder.

The calls, in order (File Station's own page makes the same ones):

1. ``POST https://global.quickconnect.to/Serv.php`` with command
   ``get_server_info``, id ``file_sharing_https`` and the link's server id
   answers with the region's control host.
2. The same body with command ``request_tunnel`` to that control host answers
   with the relay region. The share is then served at
   ``https://gofile-<hex of the server id>.<region>.quickconnect.to``.
3. ``GET /sharing/<share>`` sets the ``sharing_sid`` cookie.
4. ``GET /sharing/webapi/entry.cgi?api=SYNO.Core.Sharing.Session&method=get``
   (with the header ``X-SYNO-SHARING: <share>``) returns the shared folder's
   name as ``filename``. Listing ``/`` is refused (407); the root is
   ``/<filename>``.
5. ``POST /sharing/webapi/entry.cgi`` with ``api=SYNO.FolderSharing.List``,
   ``folder_path="<path>"`` and ``_sharing_id="<share>"`` lists one folder.
6. ``GET /fsdownload/webapi/file_download.cgi/<name>`` with
   ``api=SYNO.FolderSharing.Download``, ``dlink="<hex of the path>"`` and
   ``_sharing_id`` returns one file.
"""

from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

LOOKUP = "https://global.quickconnect.to/Serv.php"
SERVICE = "file_sharing_https"
PAGE = 2000
ATTEMPTS = 6


class ShareError(RuntimeError):
    """The share could not be reached, listed or read."""


def _post_json(url: str, body: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def relay_host(server_id: str) -> str:
    """The host a gofile.me link's share is served at, through Synology's relay."""
    body = {
        "version": 1,
        "command": "get_server_info",
        "stop_when_error": False,
        "stop_when_success": False,
        "id": SERVICE,
        "serverID": server_id,
        "is_gofile": True,
    }
    info = _post_json(LOOKUP, body)
    if info.get("errno"):
        raise ShareError(f"QuickConnect does not know the server {server_id!r}: {info}")
    control = info["env"]["control_host"]
    tunnel = _post_json(f"https://{control}/Serv.php", {**body, "command": "request_tunnel"})
    if tunnel.get("errno"):
        raise ShareError(f"QuickConnect gave no tunnel to {server_id!r}: {tunnel}")
    region = tunnel["env"]["relay_region"]
    return f"gofile-{server_id.encode().hex()}.{region}.quickconnect.to"


class Share:
    """One open sharing session. Every thread makes its requests through one opener."""

    def __init__(self, link: str) -> None:
        match = re.fullmatch(r"https?://gofile\.me/([A-Za-z0-9]+)/([A-Za-z0-9_-]+)/?", link.strip())
        if not match:
            raise ShareError(f"not a gofile.me link: {link!r} (https://gofile.me/<server>/<share>)")
        self.server_id, self.share_id = match.groups()
        self.host = relay_host(self.server_id)
        self.base = f"https://{self.host}"
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.opener.addheaders = [("X-SYNO-SHARING", self.share_id), ("User-Agent", "share-fetch")]
        self.root = ""
        self.open()

    def open(self) -> None:
        """Start (or start again) the session and read the shared folder's name."""
        with self.opener.open(f"{self.base}/sharing/{self.share_id}", timeout=90) as response:
            response.read()
        query = urllib.parse.urlencode(
            {
                "api": "SYNO.Core.Sharing.Session",
                "version": "1",
                "method": "get",
                "sharing_id": json.dumps(self.share_id),
                "sharing_status": '"none"',
            }
        )
        with self.opener.open(
            f"{self.base}/sharing/webapi/entry.cgi?{query}", timeout=90
        ) as response:
            text = response.read().decode("utf-8", "replace")
        found = re.search(r'"filename"\s*:\s*("(?:[^"\\]|\\.)*")', text)
        if not found:
            raise ShareError(
                "the sharing session names no shared folder (is the link still shared?)"
            )
        self.root = "/" + json.loads(found.group(1))

    def list(self, folder: str) -> list[dict[str, Any]]:
        """Every entry of one folder, with sizes."""
        entries: list[dict[str, Any]] = []
        while True:
            body = urllib.parse.urlencode(
                {
                    "api": "SYNO.FolderSharing.List",
                    "method": "list",
                    "version": "2",
                    "offset": str(len(entries)),
                    "limit": str(PAGE),
                    "sort_by": '"name"',
                    "sort_direction": '"ASC"',
                    "action": '"enum"',
                    "additional": '["size","time","type"]',
                    "filetype": '"all"',
                    "folder_path": json.dumps(folder),
                    "_sharing_id": json.dumps(self.share_id),
                }
            ).encode()
            with self.opener.open(
                f"{self.base}/sharing/webapi/entry.cgi", data=body, timeout=120
            ) as response:
                answer = json.loads(response.read())
            if not answer.get("success"):
                raise ShareError(f"listing {folder!r} was refused: {answer.get('error')}")
            page = answer["data"].get("files") or []
            entries += page
            if not page or len(entries) >= int(answer["data"].get("total") or 0):
                return entries

    def walk(self) -> list[dict[str, Any]]:
        """Every file under the shared folder: path below it, path on the share, size."""
        files: list[dict[str, Any]] = []
        pending = [self.root]
        while pending:
            folder = pending.pop()
            for entry in self.list(folder):
                if entry.get("isdir"):
                    pending.append(entry["path"])
                else:
                    files.append(
                        {
                            "path": entry["path"][len(self.root) + 1 :],
                            "remote": entry["path"],
                            "size": int((entry.get("additional") or {}).get("size") or 0),
                            "modified": ((entry.get("additional") or {}).get("time") or {}).get(
                                "mtime"
                            ),
                        }
                    )
        return sorted(files, key=lambda item: item["path"])

    def download(self, remote: str, target: Path, size: int) -> str:
        """Write one file to ``target`` and return its SHA-256."""
        name = urllib.parse.quote(remote.rsplit("/", 1)[-1])
        query = urllib.parse.urlencode(
            {
                "dlink": json.dumps(remote.encode().hex()),
                "noCache": str(int(time.time() * 1000)),
                "_sharing_id": json.dumps(self.share_id),
                "api": "SYNO.FolderSharing.Download",
                "version": "2",
                "method": "download",
                "mode": "download",
                "stdhtml": "false",
            }
        )
        url = f"{self.base}/fsdownload/webapi/file_download.cgi/{name}?{query}"
        partial = target.with_name(target.name + ".part")
        digest = hashlib.sha256()
        written = 0
        with self.opener.open(url, timeout=300) as response, open(partial, "wb") as out:
            kind = response.headers.get("Content-Type", "")
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                written += len(chunk)
        if written != size:
            head = partial.read_bytes()[:200] if written < 4096 else b""
            partial.unlink(missing_ok=True)
            raise ShareError(f"{remote}: {written} bytes of {size} ({kind}) {head!r}")
        os.replace(partial, target)
        return digest.hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def layout(files: list[dict[str, Any]]) -> list[str]:
    """One line per folder: file count, bytes and the kinds of file in it."""
    folders: dict[str, dict[str, Any]] = {}
    for item in files:
        folder = item["path"].rpartition("/")[0] or "."
        entry = folders.setdefault(folder, {"count": 0, "bytes": 0, "kinds": {}})
        entry["count"] += 1
        entry["bytes"] += item["size"]
        kind = (
            item["path"].rpartition(".")[2].lower()
            if "." in item["path"].rsplit("/", 1)[-1]
            else "(none)"
        )
        entry["kinds"][kind] = entry["kinds"].get(kind, 0) + 1
    lines = []
    for folder in sorted(folders):
        entry = folders[folder]
        kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(entry["kinds"].items()))
        lines.append(f"{folder}\t{entry['count']} files\t{entry['bytes']} bytes\t{kinds}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("link", help="https://gofile.me/<server>/<share>")
    parser.add_argument("dest", type=Path, help="Directory the shared folder's contents go into")
    parser.add_argument("--workers", type=int, default=8, help="Files downloaded at once")
    parser.add_argument(
        "--list", action="store_true", help="Write the layout and stop; download nothing"
    )
    args = parser.parse_args(argv)

    share = Share(args.link)
    files = share.walk()
    total = sum(item["size"] for item in files)
    args.dest.mkdir(parents=True, exist_ok=True)
    lines = layout(files)
    (args.dest / "share-layout.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"share {share.root} at {share.host}: {len(files)} files, {total} bytes", flush=True)
    for line in lines:
        print("  " + line, flush=True)
    if args.list:
        return 0

    done_bytes = 0
    failed: list[str] = []
    lock = threading.Lock()
    began = time.monotonic()

    def fetch(item: dict[str, Any]) -> None:
        nonlocal done_bytes
        target = args.dest / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size == item["size"]:
            item["sha256"] = file_sha256(target)
            item["fetched"] = False
        else:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    item["sha256"] = share.download(item["remote"], target, item["size"])
                    item["fetched"] = True
                    break
                except (ShareError, urllib.error.URLError, OSError) as error:
                    if attempt == ATTEMPTS:
                        raise
                    print(f"retry {attempt} of {item['path']}: {error}", flush=True)
                    time.sleep(min(60, 3 * 2**attempt))
                    if attempt >= 2:
                        with lock:
                            try:
                                share.open()
                            except (ShareError, urllib.error.URLError, OSError):
                                pass
        with lock:
            done_bytes += item["size"]

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        jobs = {pool.submit(fetch, item): item for item in files}
        last = time.monotonic()
        for count, job in enumerate(as_completed(jobs), 1):
            item = jobs[job]
            try:
                job.result()
            except Exception as error:  # noqa: BLE001 - every failure is listed and fails the run
                failed.append(f"{item['path']}: {error}")
                print(f"FAILED {item['path']}: {error}", flush=True)
            if time.monotonic() - last >= 30 or count == len(files):
                last = time.monotonic()
                rate = done_bytes / max(1e-6, time.monotonic() - began) / 1e6
                print(
                    f"{count} of {len(files)} files, {done_bytes} of {total} bytes, {rate:.2f} MB/s",
                    flush=True,
                )

    manifest = {
        "schema": "clio.share-manifest.v1",
        "link": args.link,
        "host": share.host,
        "root": share.root,
        "files": [
            {key: item.get(key) for key in ("path", "size", "sha256", "modified", "fetched")}
            for item in files
        ],
        "total_bytes": total,
        "failed": failed,
        "seconds": round(time.monotonic() - began, 1),
    }
    (args.dest / "share-manifest.json").write_text(
        json.dumps(manifest, indent=1) + "\n", encoding="utf-8"
    )
    missing = [item["path"] for item in files if not (args.dest / item["path"]).is_file()]
    print(
        f"done: {len(files) - len(missing)} of {len(files)} files at {args.dest}; "
        f"{len(failed)} failed; {manifest['seconds']} s",
        flush=True,
    )
    return 1 if failed or missing else 0


if __name__ == "__main__":
    sys.exit(main())
