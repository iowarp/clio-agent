"""The documents corpus: files from public bodies and the PDFs Microsoft Office made of them.

``tests/fixtures/documents/corpus.json`` is the manifest. Each entry has where its files came
from, their SHA-256, their licence and what Office wrote into the PDF. ``SOURCES.md`` beside it is
the same as a table for a person. Small files are in ``corpus/`` beside it; the others are in one
archive that ``corpus.json`` pins by URL and SHA-256.

    uv run --no-project --python 3.14 --with pymupdf --with olefile \
        python scripts/documents_corpus.py COMMAND

    add      fetch one new pair or workbook, check it, and write its manifest entry
    fetch    fetch the files of the manifest again from where they came from
    unpack   lay out the archive, from its URL or from a file
    verify   check every file's SHA-256 and every pair's rules
    pack     build the archive from the files fetched
    sources  write SOURCES.md again

The files are data from the internet. This program reads them with libraries and opens them with no
application, and text inside them is only ever compared. Nothing is fetched that has no row in
``SOURCES.md``, except by ``add``, which writes the row.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import time
import unicodedata
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "documents"
MANIFEST = FIXTURES / "corpus.json"
SOURCES = FIXTURES / "SOURCES.md"
#: The committed files.
SMALL = FIXTURES / "corpus"
#: Where ``fetch`` and ``unpack`` put the files that are not committed. Git ignores it.
LARGE = ROOT / ".cloud-run" / "documents-corpus"
#: The archive or the folder it was unpacked to, until its URL answers.
ARCHIVE_VARIABLE = "CLIO_DOCUMENTS_CORPUS"
ARCHIVE_NAME = "documents-corpus.tar.gz"

#: A file is committed when it and its PDF are at most this large.
SMALL_BYTES = 300_000
#: One response, far above the largest file of the corpus.
MAX_BYTES = 64 * 1024 * 1024
#: Seconds between two requests, and for a site that asks for more in its robots.txt.
PAUSE_S = 2.0
PAUSES_S = {"zenodo.org": 10.0}
USER_AGENT = "document-fetch/1.0"

#: The words of the first and the last page that have to be in the source. Not all of them: a
#: chart's axis labels and a number as its cell shows it are in no source as text.
PAIR_WORDS = 0.9
#: How long after its PDF a source may have been saved, in days. A person exports, then saves
#: and closes; a source saved later than this was edited after the export.
PAIR_DAYS = 3.0

OFFICE_SUFFIXES = (".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".pptx", ".ppt")
_OLE = b"\xd0\xcf\x11\xe0"
_OFFICE = re.compile(r"Microsoft\W*(?:Office\s+)?(Word|Excel|PowerPoint)\W*(.*)")
#: Acrobat's add-in: Office lays the pages out and prints them to Adobe's printer.
_PDFMAKER = re.compile(r"Acrobat PDFMaker (\d+)")
#: Scripts whose words a PDF does not keep: they are compared letter by letter.
_LETTERWISE = r"\u0590-\u08ff\u0e00-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
#: What is not compared as text. The Indic scripts, because Office's own PDFs name the wrong
#: letters for the shapes that join several; and the phonetic letters, which are what it names some
#: of those shapes.
_UNREADABLE = re.compile(r"[\u0180-\u02ff\u0900-\u0dff]+")
_WORD = re.compile(rf"[{_LETTERWISE}]|[^\W_{_LETTERWISE}]+")


class CorpusError(Exception):
    """The corpus is not what its manifest says, or a file may not join it."""


class CorpusKind(StrEnum):
    """What an entry is the reference for."""

    #: A source and Office's PDF of it.
    PAIR = "pair"
    #: A workbook with the values Excel calculated.
    WORKBOOK = "workbook"


class CorpusStore(StrEnum):
    """Where an entry's files are."""

    REPOSITORY = "repository"
    ARCHIVE = "archive"


@dataclass(frozen=True, slots=True)
class CorpusFile:
    """One file as it was fetched."""

    name: str
    url: str
    sha256: str
    bytes: int


@dataclass(frozen=True, slots=True)
class OfficeExport:
    """What says that Office made a file.

    Attributes:
        application: Word, Excel or PowerPoint.
        version: The version it names itself by.
        exporter: ``Office`` when it wrote the PDF itself, or Acrobat's add-in, which has Office
            print; empty for a workbook.
        producer: The PDF's producer, word for word.
        exported: The day the PDF was made; empty for a workbook.
        saved: The day the source was last saved, or nothing when it does not say.
    """

    application: str
    version: str
    exporter: str = ""
    producer: str = ""
    exported: str = ""
    saved: str = ""


@dataclass(frozen=True, slots=True)
class CorpusEntry:
    """One reference of the corpus.

    Attributes:
        id: Its name, and the name of its files.
        kind: What it is the reference for.
        store: Where its files are.
        title: What the document is.
        page: The page that offers it.
        fetched: The day it was fetched.
        licence: The licence, by name.
        licence_url: Where the publisher states it.
        attribution: Whom the licence asks to name.
        aims: What of a renderer it tries.
        office: What says that Office made it.
        source: The document.
        pdf: Office's PDF of it.
        pages: The pages of that PDF.
        fonts: The fonts in that PDF.
        sheets: The sheets of the workbook that PDF holds, when its publisher exported one and not
            the workbook; empty for all that are shown. The README says what has to show it.
    """

    id: str
    kind: CorpusKind
    store: CorpusStore
    title: str
    page: str
    fetched: str
    licence: str
    licence_url: str
    attribution: str
    aims: tuple[str, ...]
    office: OfficeExport
    source: CorpusFile
    pdf: CorpusFile | None = None
    pages: int | None = None
    fonts: tuple[str, ...] = field(default=())
    sheets: tuple[str, ...] = field(default=())

    @property
    def files(self) -> tuple[CorpusFile, ...]:
        """The source, and the PDF when there is one."""
        return (self.source,) if self.pdf is None else (self.source, self.pdf)


@dataclass(frozen=True, slots=True)
class CorpusArchive:
    """The one archive with the files that are not committed."""

    url: str
    sha256: str
    bytes: int


@dataclass(frozen=True, slots=True)
class Corpus:
    """The manifest."""

    archive: CorpusArchive | None
    entries: tuple[CorpusEntry, ...]

    def pairs(self) -> list[CorpusEntry]:
        """The entries with a PDF of Office's."""
        return [entry for entry in self.entries if entry.kind is CorpusKind.PAIR]

    def workbooks(self) -> list[CorpusEntry]:
        """The entries whose values are the reference."""
        return [entry for entry in self.entries if entry.kind is CorpusKind.WORKBOOK]


def _entry(raw: dict[str, Any]) -> CorpusEntry:
    return CorpusEntry(
        **{
            **raw,
            "kind": CorpusKind(raw["kind"]),
            "store": CorpusStore(raw["store"]),
            "aims": tuple(raw["aims"]),
            "fonts": tuple(raw.get("fonts", ())),
            "sheets": tuple(raw.get("sheets", ())),
            "office": OfficeExport(**raw["office"]),
            "source": CorpusFile(**raw["source"]),
            "pdf": CorpusFile(**raw["pdf"]) if raw.get("pdf") else None,
        }
    )


def load() -> Corpus:
    """Read the manifest."""
    if not MANIFEST.is_file():
        return Corpus(None, ())
    raw = json.loads(MANIFEST.read_text(encoding="utf-8"))
    archive = CorpusArchive(**raw["archive"]) if raw.get("archive") else None
    return Corpus(archive, tuple(_entry(entry) for entry in raw["entries"]))


def save(corpus: Corpus) -> None:
    """Write the manifest and the table a person reads."""
    raw = {
        "archive": asdict(corpus.archive) if corpus.archive else None,
        "entries": [
            {key: value for key, value in asdict(entry).items() if value not in (None, ())}
            for entry in sorted(corpus.entries, key=lambda entry: entry.id)
        ],
    }
    MANIFEST.write_text(json.dumps(raw, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    SOURCES.write_text(sources_table(corpus), encoding="utf-8")


def sources_table(corpus: Corpus) -> str:
    """``SOURCES.md``: a row for every file."""
    lines = [
        "# Where the files of the documents corpus came from",
        "",
        "Written by `scripts/documents_corpus.py` from `corpus.json`. Do not edit it.",
        "The files are as their publishers gave them, not changed. Each keeps its own licence;",
        "none is under the licence of this repository. No publisher endorses this project.",
        "",
        "| File | Title and publisher | Licence | Made by | Fetched | SHA-256 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for entry in sorted(corpus.entries, key=lambda entry: entry.id):
        for file in entry.files:
            is_pdf = file is entry.pdf
            made = f"{entry.office.application} {entry.office.version}"
            if is_pdf and entry.office.exporter != "Office":
                made += f", printed by {entry.office.exporter}"
            row = (
                f"[{file.name}]({file.url})",
                f"[{entry.title}]({entry.page}), {entry.attribution}",
                f"[{entry.licence}]({entry.licence_url})",
                made,
                entry.fetched,
                f"`{file.sha256}`",
            )
            lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
    return "\n".join(lines) + "\n"


def sha256_of(path: Path) -> str:
    """The SHA-256 of a file."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def location(entry: CorpusEntry, file: CorpusFile, large: Path) -> Path:
    """Where a file is, with the archive laid out in ``large``."""
    return (SMALL if entry.store is CorpusStore.REPOSITORY else large) / file.name


def ready_archive(corpus: Corpus, *, download: bool = True) -> Path:
    """The folder with the archive's files, laid out when it is not there yet.

    ``CLIO_DOCUMENTS_CORPUS`` names the archive or a folder with its files. Without it the
    archive is downloaded from the address in the manifest.

    Raises:
        CorpusError: It is not to be had, with the reason.
    """
    given = os.environ.get(ARCHIVE_VARIABLE)
    if given and Path(given).is_dir():
        return Path(given)
    if corpus.archive is None:
        raise CorpusError("corpus.json names no archive.")
    marker = LARGE / ".sha256"
    if marker.is_file() and marker.read_text() == corpus.archive.sha256:
        return LARGE
    if given:
        if not Path(given).is_file():
            raise CorpusError(f"{ARCHIVE_VARIABLE} names {given}, which is not there.")
        data = Path(given).read_bytes()
    elif download:
        try:
            data = _request(corpus.archive.url)
        except OSError as error:
            raise CorpusError(
                f"The archive {corpus.archive.url} did not answer ({error}). "
                f"Set {ARCHIVE_VARIABLE} to a copy of it."
            ) from error
    else:
        raise CorpusError(f"Set {ARCHIVE_VARIABLE} to {ARCHIVE_NAME}.")
    if hashlib.sha256(data).hexdigest() != corpus.archive.sha256:
        raise CorpusError("The archive is not the one corpus.json names: its SHA-256 differs.")
    expected = {
        file.name: file
        for entry in corpus.entries
        if entry.store is CorpusStore.ARCHIVE
        for file in entry.files
    }
    LARGE.mkdir(parents=True, exist_ok=True)
    marker.unlink(missing_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            # Only names of the manifest are written, so no path of the archive is followed.
            stream = archive.extractfile(member) if member.name in expected else None
            if stream is not None:
                (LARGE / member.name).write_bytes(stream.read())
    marker.write_text(corpus.archive.sha256)
    return LARGE


def _request(url: str) -> bytes:
    """One file over HTTPS."""
    if urlsplit(url).scheme != "https":
        raise CorpusError(f"{url} is not an HTTPS address.")
    request = urllib.request.Request(  # noqa: S310  (checked above)
        quote(url, safe="%/:=&?~#+!$,;'@()*[]"), headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise CorpusError(f"{url} is larger than {MAX_BYTES} bytes.")
    time.sleep(PAUSES_S.get(urlsplit(url).hostname or "", PAUSE_S))
    return data


def tokens(text: str) -> list[str]:
    """The words of a text, as two renderers can be expected to agree on them.

    Ligatures and full-width forms are taken apart, a word divided at the end of a line is put
    together, and accents, points and vowel signs are left out. In Arabic, Hebrew, Thai, Khmer,
    Chinese, Japanese and Korean every letter is a word of its own: a PDF does not keep the words,
    or the order of the letters in them. The Indic scripts are left out.
    """
    text = unicodedata.normalize("NFKC", text.replace("\xad", ""))
    text = re.sub(r"(?<=\w)[-\u2010\u2011]\s*\n\s*(?=[a-z])", "", text)
    plain = "".join(
        character
        for character in unicodedata.normalize("NFD", _UNREADABLE.sub(" ", text.casefold()))
        if not unicodedata.category(character).startswith("M")
    )
    # Korean syllables, which the line above took apart.
    return _WORD.findall(unicodedata.normalize("NFC", plain))


def source_text(path: Path) -> str:
    """Every text of an Office file, without its layout."""
    data = path.read_bytes()
    if data[:4] == _OLE:
        # The text is in the streams as UTF-16 or as single bytes. Both readings of the whole
        # file hold it; the noise between is no harm, since the PDF's words are looked up in it.
        return " ".join(
            (
                data.decode("utf-16-le", "ignore"),
                data[1:].decode("utf-16-le", "ignore"),
                data.decode("cp1252", "ignore"),
            )
        )
    parts = []
    with zipfile.ZipFile(path) as package:
        for name in package.namelist():
            if name.endswith(".xml") and not re.search(r"theme|styles|/_rels/|slideLayout", name):
                raw = package.read(name).decode("utf-8", "replace")
                parts.append(unescape(re.sub(r"<[^>]*>", "\n", raw)))
    return "\n".join(parts)


def _source_origin(path: Path) -> tuple[str, str, datetime | None, int | None]:
    """The application, its version, the last save and the slides of a source."""
    data = path.read_bytes()
    if data[:4] == _OLE:
        import olefile

        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            meta = ole.get_metadata()
            application = (meta.creating_application or b"").decode("cp1252", "replace")
            saved = meta.last_saved_time
            slides = meta.slides if path.suffix == ".ppt" else None
            major = (meta.version or 0) >> 16
        return application, str(major or ""), saved.replace(tzinfo=UTC) if saved else None, slides
    with zipfile.ZipFile(path) as package:
        names = set(package.namelist())

        def read(name: str) -> str:
            return package.read(name).decode("utf-8", "replace") if name in names else ""

        app, core = read("docProps/app.xml"), read("docProps/core.xml")
        slides = None
        if path.suffix == ".pptx":
            shown = [
                name
                for name in names
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
                and not re.search(r'<p:sld [^>]*show="0"', read(name)[:4000])
            ]
            slides = len(shown)

    def value(tag: str, text: str) -> str:
        match = re.search(rf"<(?:\w+:)?{tag}[^>]*>([^<]*)<", text)
        return match[1] if match else ""

    stamp = value("modified", core)
    saved_at = datetime.fromisoformat(stamp) if stamp else None
    if saved_at is not None and saved_at.tzinfo is None:
        saved_at = saved_at.replace(tzinfo=UTC)
    return value("Application", app), value("AppVersion", app), saved_at, slides


def _pdf_moment(stamp: str) -> datetime | None:
    match = re.match(r"D:(\d{14})(?:([+-])(\d\d)'?(\d\d))?", stamp or "")
    if not match:
        return None
    zone = f"{match[2]}{match[3]}{match[4]}" if match[2] else "+0000"
    return datetime.strptime(match[1] + zone, "%Y%m%d%H%M%S%z")


def check_pair(source: Path, pdf: Path) -> tuple[OfficeExport, int, tuple[str, ...]]:
    """What a pair's two files say about each other.

    Returns:
        Who made the PDF, its pages and its fonts.

    Raises:
        CorpusError: It is not shown to be a pair, with what is wrong.
    """
    import pymupdf

    application, version, saved, slides = _source_origin(source)
    with pymupdf.open(pdf) as document:
        meta = document.metadata or {}
        producer, creator = meta.get("producer") or "", meta.get("creator") or ""
        native = _OFFICE.search(producer) or _OFFICE.search(creator)
        maker = _PDFMAKER.search(creator)
        family = re.search(r"Word|Excel|PowerPoint", application or "")
        if maker:
            named = re.search(r"Word|Excel|PowerPoint", creator)
            if named is None:
                raise CorpusError(f"The PDF was made by {producer!r} from {creator!r}.")
            made, made_version = named[0], version
            exporter = f"Acrobat PDFMaker {maker[1]}"
        elif native:
            made, made_version, exporter = native[1], native[2].strip(" .") or version, "Office"
        else:
            raise CorpusError(f"Office did not make the PDF: {producer!r}, {creator!r}.")
        expected = {"d": "Word", "x": "Excel", "p": "PowerPoint"}[source.suffix[1]]
        if made != expected or (family is not None and family[0] != expected):
            raise CorpusError(f"{made} made the PDF and {application} the {source.suffix}.")
        exported = _pdf_moment(meta.get("creationDate") or "")
        if exported and saved and (saved - exported).total_seconds() > PAIR_DAYS * 86400:
            raise CorpusError(f"The source was saved on {saved:%F}, after its PDF ({exported:%F}).")
        if slides is not None and slides != document.page_count:
            raise CorpusError(f"{slides} slides are shown, and the PDF has {document.page_count}.")
        squashed = "".join(tokens(source_text(source)))
        for number in {0, document.page_count - 1}:
            words = [
                word
                for word in tokens(document[number].get_text(flags=pymupdf.TEXT_IGNORE_ACTUALTEXT))
                if not word.isdigit() or expected != "Excel"
            ]
            found = sum(word in squashed for word in words)
            if words and found < PAIR_WORDS * len(words):
                raise CorpusError(
                    f"Page {number + 1} has {len(words)} words, and {found} are in the source."
                )
        fonts = sorted(
            {
                re.sub(r"^[A-Z]{6}\+", "", font[3])
                for page in range(document.page_count)
                for font in document.get_page_fonts(page)
            }
        )
        office = OfficeExport(
            application=made,
            version=made_version,
            exporter=exporter,
            producer=producer,
            exported=f"{exported:%F}" if exported else "",
            saved=f"{saved:%F}" if saved else "",
        )
        return office, document.page_count, tuple(fonts)


def check_workbook(source: Path) -> OfficeExport:
    """What says that Excel calculated a workbook's values.

    Raises:
        CorpusError: Excel did not save it last, or its values can be old or missing.
    """
    application, version, saved, _ = _source_origin(source)
    if not application.startswith("Microsoft") or "Excel" not in application:
        raise CorpusError(f"{application or 'Nothing'} saved the workbook last, not Excel.")
    with zipfile.ZipFile(source) as package:
        book = package.read("xl/workbook.xml").decode("utf-8", "replace")
        if 'calcMode="manual"' in book:
            raise CorpusError("The workbook calculates when asked, so its values can be old.")
        if any(name.startswith("xl/externalLinks/") for name in package.namelist()):
            raise CorpusError("The workbook takes values from other workbooks.")
        if not any(
            re.search(rb"<f[ >]", package.read(name))
            for name in package.namelist()
            if name.startswith("xl/worksheets/sheet")
        ):
            raise CorpusError("The workbook has no formula.")
    return OfficeExport(application, version, saved=f"{saved:%F}" if saved else "")


def add(args: argparse.Namespace) -> None:
    """Fetch one entry, check it, and write it into the manifest."""
    corpus = load()
    suffix = args.suffix or Path(urlsplit(args.source).path).suffix.lower()
    if suffix not in OFFICE_SUFFIXES:
        raise CorpusError(f"{suffix or 'No extension'}: give --suffix, one of {OFFICE_SUFFIXES}.")
    LARGE.mkdir(parents=True, exist_ok=True)
    wanted = [(f"{args.id}{suffix}", args.source)]
    if args.pdf:
        wanted.append((f"{args.id}.pdf", args.pdf))
    files = []
    for name, url in wanted:
        path = LARGE / name
        if not path.is_file():
            path.write_bytes(_request(url))
        files.append(CorpusFile(name, url, sha256_of(path), path.stat().st_size))
    source = LARGE / files[0].name
    pages, fonts = None, ()
    try:
        if args.pdf:
            office, pages, fonts = check_pair(source, LARGE / files[1].name)
        else:
            office = check_workbook(source)
    except CorpusError:
        for file in files:
            (LARGE / file.name).unlink()
        raise
    small = not args.archive and all(file.bytes <= SMALL_BYTES for file in files)
    if small:
        SMALL.mkdir(parents=True, exist_ok=True)
        for file in files:
            (LARGE / file.name).replace(SMALL / file.name)
    entry = CorpusEntry(
        id=args.id,
        kind=CorpusKind.PAIR if args.pdf else CorpusKind.WORKBOOK,
        store=CorpusStore.REPOSITORY if small else CorpusStore.ARCHIVE,
        title=args.title,
        page=args.page,
        fetched=args.fetched or f"{datetime.now(UTC):%F}",
        licence=args.licence,
        licence_url=args.licence_url,
        attribution=args.attribution,
        aims=tuple(args.aim),
        office=office,
        source=files[0],
        pdf=files[1] if args.pdf else None,
        pages=pages,
        fonts=fonts,
    )
    others = tuple(known for known in corpus.entries if known.id != args.id)
    save(Corpus(corpus.archive, (*others, entry)))
    print(f"{entry.id}: {entry.store}, {office.application} {office.version}, {pages or '-'} pages")


def fetch(corpus: Corpus) -> None:
    """Fetch what is not here, and refuse what has changed since."""
    rows = SOURCES.read_text(encoding="utf-8") if SOURCES.is_file() else ""
    LARGE.mkdir(parents=True, exist_ok=True)
    for entry in corpus.entries:
        for file in entry.files:
            path = location(entry, file, LARGE)
            if f"`{file.sha256}`" not in rows:
                raise CorpusError(f"{file.name} has no row in SOURCES.md, so it is not fetched.")
            if path.is_file() and sha256_of(path) == file.sha256:
                continue
            data = _request(file.url)
            if hashlib.sha256(data).hexdigest() != file.sha256:
                raise CorpusError(f"{file.url} no longer gives the file the manifest names.")
            path.write_bytes(data)
            print(f"fetched {file.name}")


def verify(corpus: Corpus, large: Path) -> list[str]:
    """Every difference between the files and the manifest."""
    wrong = []
    if SOURCES.read_text(encoding="utf-8") != sources_table(corpus):
        wrong.append("SOURCES.md is not what corpus.json gives: run the sources command.")
    for entry in corpus.entries:
        paths = [location(entry, file, large) for file in entry.files]
        for file, path in zip(entry.files, paths, strict=True):
            if not path.is_file():
                wrong.append(f"{file.name} is missing.")
            elif sha256_of(path) != file.sha256:
                wrong.append(f"{file.name} has another SHA-256.")
        if wrong:
            continue
        try:
            if entry.kind is CorpusKind.PAIR:
                found = check_pair(paths[0], paths[1])
                if found != (entry.office, entry.pages, entry.fonts):
                    wrong.append(f"{entry.id}: the files say {found}.")
            elif check_workbook(paths[0]) != entry.office:
                wrong.append(f"{entry.id}: the workbook names another version.")
        except CorpusError as error:
            wrong.append(f"{entry.id}: {error}")
    return wrong


def pack(corpus: Corpus, target: Path, url: str) -> Corpus:
    """Build the archive, the same bytes for the same files, and pin it in the manifest."""
    target.parent.mkdir(parents=True, exist_ok=True)
    names = sorted(
        file.name
        for entry in corpus.entries
        if entry.store is CorpusStore.ARCHIVE
        for file in entry.files
    )
    with (
        target.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=0) as stream,
        tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive,
    ):
        for name in [*names, SOURCES.name]:
            data = (SOURCES if name == SOURCES.name else LARGE / name).read_bytes()
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o644
            archive.addfile(member, io.BytesIO(data))
    pinned = CorpusArchive(url, sha256_of(target), target.stat().st_size)
    (target.parent / "documents-corpus.json").write_text(
        json.dumps({"asset": target.name, **asdict(pinned), "files": names}, indent=1) + "\n",
        encoding="utf-8",
    )
    return Corpus(pinned, corpus.entries)


def main(argv: list[str] | None = None) -> int:
    """Run one command."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("add", help="fetch, check and list one entry")
    for name in ("id", "source", "title", "page", "licence", "licence-url", "attribution"):
        new.add_argument(f"--{name}", required=True)
    new.add_argument("--pdf", help="Office's PDF; without it the entry is a workbook")
    new.add_argument("--suffix", help="the source's extension, when its address has none")
    new.add_argument("--aim", action="append", required=True, help="what it tries; may repeat")
    new.add_argument(
        "--archive",
        action="store_true",
        help="keep it out of the repository whatever its size, because its licence leaves out a"
        " logo or a coat of arms in it",
    )
    new.add_argument("--fetched", help="the day the file was fetched, when that was not today")
    commands.add_parser("fetch", help="fetch the files of the manifest")
    commands.add_parser("unpack", help="lay out the archive")
    commands.add_parser("verify", help="check the files against the manifest")
    commands.add_parser("sources", help="write SOURCES.md")
    build = commands.add_parser("pack", help="build the archive")
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--url", required=True, help="where the archive will be published")
    args = parser.parse_args(argv)
    try:
        if args.command == "add":
            add(args)
        elif args.command == "fetch":
            fetch(load())
        elif args.command == "unpack":
            print(ready_archive(load()))
        elif args.command == "sources":
            save(load())
        elif args.command == "pack":
            save(pack(load(), args.output / ARCHIVE_NAME, args.url))
        else:
            corpus = load()
            fetched = all(
                location(entry, file, LARGE).is_file()
                for entry in corpus.entries
                for file in entry.files
            )
            wrong = verify(corpus, LARGE if fetched else ready_archive(corpus))
            print("\n".join(wrong) or f"{len(corpus.entries)} entries are as the manifest says.")
            return int(bool(wrong))
    except CorpusError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
