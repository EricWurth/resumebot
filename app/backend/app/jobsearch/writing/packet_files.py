"""A packet's files on disk: the names the downloads carry, and the folder a finished packet is saved to.

All of it is the owner's, on Document Creation Rules (`Writing.files`, `PacketFiles`): the folder, the pattern each
file and each role's folder is named by (the parts it may use in braces), the longest a name part runs, and the
formats. When a packet passes its checks, the resume and the cover letter are written to the folder in those formats,
into one folder per role: `<Company>_<Role title>/` by default. A newer version of the packet replaces the files of
the one before. With no folder set, nothing is written. The app is the only writer. Saving never stops a packet: a
failure (the folder is missing, a sync client holds a file) is logged and left as a note on the role."""

import asyncio
import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from app.jobsearch.models import Opportunity, Packet, PacketFolder
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.documents import FORMATS, PacketFiles
from app.jobsearch.writing import docs_render

log = logging.getLogger(__name__)

_PART = re.compile(r"\{(\w+)\}")


def owner_file_name(name: str) -> str:
    """A name as a file-name stem: accents dropped, apostrophes dropped, any other run of spaces or punctuation one
    underscore ("Mary Ann O'Neil" -> "Mary_Ann_ONeil"). Empty when nothing of the name is left."""
    ascii_name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", re.sub(r"['`]", "", ascii_name)).strip("_")


def _part(text: str, files: PacketFiles) -> str:
    """One name part: the text as a file-name stem, cut to the owner's longest."""
    return owner_file_name(text)[:files.part_most].strip("_")


def _fill(pattern: str, values: dict[str, str]) -> str:
    return _PART.sub(lambda m: values.get(m.group(1), ""), pattern)


def file_name(packet, role, what: str, extension: str = "docx", files: PacketFiles | None = None) -> str:
    """A file's name from the owner's pattern (`files.file_pattern`; by default `FirstName_LastName_Resume.docx` or
    `..._CoverLetter.docx`, `.pdf` the same), from the master resume's name; with no name, their pattern for that
    (`files.file_pattern_unnamed`, by default `resume_<company>_<what>_v<version>.docx`)."""
    files = files or PacketFiles()
    stem = owner_file_name(packet.resume.get("name") or "")
    company, title = (role.company if role else ""), (getattr(role, "title", "") if role else "")
    values = {"name": stem, "company": _part(company, files), "role": _part(title, files), "kind": what,
              "company_together": "".join(c for c in company if c.isalnum()), "version": str(packet.version)}
    return f"{_fill(files.file_pattern if stem else files.file_pattern_unnamed, values)}.{extension}"


def role_folder_name(role: Opportunity | None, files: PacketFiles | None = None, name: str = "") -> str:
    """A role's folder name from the owner's pattern (`files.folder_pattern`; by default `<Company>_<Role title>`),
    written the way the file names are: a part with nothing in it, and the underscores around it, are left out."""
    files = files or PacketFiles()
    values = {"name": _part(name, files), "company": _part(role.company if role else "", files),
              "role": _part(role.title if role else "", files)}
    return re.sub(r"_+", "_", _fill(files.folder_pattern, values)).strip("_ ") or "role"


def _write(folder: Path, name: str, data: bytes) -> None:
    """The file under its name, whole or not at all: written beside it and moved over the old one."""
    target = folder / name
    partial = folder / f".{name}.part"
    try:
        partial.write_bytes(data)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


_OLD_RECORD = ".role_folders.json"


def _old_record(root: Path) -> dict[str, str]:
    """The hidden file the app kept in the packet folder before 2.58.1: folder name -> role id. Read only to carry its
    entries into the database once; nothing else reads it."""
    try:
        used = json.loads((root / _OLD_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in used.items()} if isinstance(used, dict) else {}


async def _unique_folder(session, owner: str, root: Path, folder_name: str, role_key: str) -> str:
    """The folder this role writes to: the owner's name unless another role's packet already uses it, then the name
    with the role's short id after it. The database records which role each folder was made for; a folder with no
    record (made before this) is taken as this role's own. The first time a packet folder has no rows, the old hidden
    file's entries are carried into the database, and the file is never read again."""
    where = (PacketFolder.owner == owner, PacketFolder.root == str(root))
    rows = (await session.execute(select(PacketFolder).where(*where))).scalars().all()
    used = {row.folder: row.role_key for row in rows}
    if not rows:
        for name, key in (await asyncio.to_thread(_old_record, root)).items():
            session.add(PacketFolder(owner=owner, root=str(root), folder=name, role_key=key))
            used[name] = key
        await session.flush()
    if role_key and used.get(folder_name, role_key) != role_key:
        folder_name = f"{folder_name}_{role_key.replace('-', '')[:8]}"
    return folder_name


async def _remember(session, owner: str, root: Path, folder_name: str, role_key: str) -> None:
    """Record that this role owns the folder (once)."""
    if not role_key:
        return
    have = (await session.execute(select(PacketFolder).where(
        PacketFolder.owner == owner, PacketFolder.root == str(root), PacketFolder.folder == folder_name))).scalar()
    if have is None:
        session.add(PacketFolder(owner=owner, root=str(root), folder=folder_name, role_key=role_key))
        await session.flush()


def _save(root: Path, folder_name: str, files: dict[str, bytes], stale: list[str]) -> Path:
    """Write `files` into the role's folder (made here, and `root` itself when it is missing; a missing parent of
    `root` still fails) and remove what an earlier version left that this one has no counterpart for."""
    root.mkdir(exist_ok=True)
    folder = root / folder_name
    folder.mkdir(exist_ok=True)
    for name, data in files.items():
        _write(folder, name, data)
    for name in stale:
        if name not in files:
            (folder / name).unlink(missing_ok=True)
    return folder


def _earlier_versions(packet, role, files: PacketFiles) -> list[str]:
    """The names an earlier version of this packet carried, when the owner's pattern puts the version in the name
    (otherwise a newer version writes the same names and replaces them)."""
    stem = owner_file_name(packet.resume.get("name") or "")
    if "{version}" not in (files.file_pattern if stem else files.file_pattern_unnamed):
        return []
    names = []
    for version in range(1, int(packet.version)):
        old = SimpleNamespace(resume=packet.resume, version=version)
        names += [file_name(old, role, kind, ext, files) for kind in ("Resume", "CoverLetter") for ext, _ in FORMATS]
    return names


async def _files(session, owner: str) -> PacketFiles:
    return (await profile_store.owner_documents(session, owner)).writing.files


async def enabled(session, owner: str) -> bool:
    """Whether the owner has named a packet folder."""
    return bool((await _files(session, owner)).folder)


async def save(session, packet: Packet, role: Opportunity | None) -> str | None:
    """Save a ready packet's resume and letter, in the owner's formats. Returns None when it was saved or no
    folder is set, else the reason it was not. Never raises."""
    try:
        writing = (await profile_store.owner_documents(session, packet.owner)).writing
        files = writing.files
        if not files.folder:
            return None
        margin = writing.page_margin_inches
        company = role.company if role else ""
        title = role.title if role else ""
        renderers = {
            "pdf": (docs_render.resume_pdf, docs_render.letter_pdf),
            "docx": (docs_render.resume_docx, docs_render.letter_docx),
        }
        out: dict[str, bytes] = {}
        for ext in files.formats:
            out[file_name(packet, role, "Resume", ext, files)] = await asyncio.to_thread(
                renderers[ext][0], packet.resume, margin_inches=margin, look=writing.look)
        stale = [file_name(packet, role, "CoverLetter", ext, files) for ext, _ in FORMATS]
        if (packet.letter or {}).get("paragraphs"):
            for ext in files.formats:
                out[file_name(packet, role, "CoverLetter", ext, files)] = await asyncio.to_thread(
                    renderers[ext][1], packet.letter, packet.resume, company, margin_inches=margin, role_title=title)
            stale = []
        stale += _earlier_versions(packet, role, files)
        root = Path(files.folder).expanduser()
        folder = role_folder_name(role, files, packet.resume.get("name") or "")
        role_key = str(role.id) if role else ""
        folder = await _unique_folder(session, packet.owner, root, folder, role_key)
        await asyncio.to_thread(_save, root, folder, out, stale)
        await _remember(session, packet.owner, root, folder, role_key)
    except Exception as err:  # whatever went wrong, the packet is not stopped by it
        log.warning("could not save packet %s: %s", packet.id, err)
        return str(err) or err.__class__.__name__
    return None
