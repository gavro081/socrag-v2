"""Validate a small staff archive before handing any entries to document workers."""
import io
import stat
import unicodedata
import zipfile
import zlib

if __package__:
    from .document_processor import DocumentError, MAX_BINARY_BYTES, MAX_BYTES, output_name
else:
    from document_processor import DocumentError, MAX_BINARY_BYTES, MAX_BYTES, output_name

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_DOCUMENTS = 3


def extract_documents(archive: bytes) -> list[tuple[str, bytes]]:
    """Return flattened names and bytes for temporary storage, never workflow JSON."""
    if len(archive) > MAX_ARCHIVE_BYTES:
        raise DocumentError(413, "Choose a ZIP up to 16 MiB.")

    files = []
    outputs = set()
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for entry in bundle.infolist():
                path = entry.orig_filename
                parts = path.split("/")
                if ("\x00" in path or "\\" in path or ":" in path or path.startswith("/")
                        or ".." in parts or stat.S_ISLNK(entry.external_attr >> 16)
                        or entry.flag_bits & 1):
                    raise DocumentError(400, "ZIP contains an unsafe or encrypted entry.")
                name = parts[-1]
                if entry.is_dir() or "__MACOSX" in parts or name in {".DS_Store", "Thumbs.db"}:
                    continue
                if len(files) >= MAX_DOCUMENTS:
                    raise DocumentError(400, "Choose a ZIP with at most three documents.")

                # Both intro.pdf and slides/intro.pptx would write staff-intro.md.
                target = unicodedata.normalize("NFC", output_name(name)).casefold()
                if target in outputs:
                    raise DocumentError(400, "Two archive entries produce the same Markdown filename.")
                outputs.add(target)
                limit = MAX_BYTES if name.lower().endswith(".md") else MAX_BINARY_BYTES
                with bundle.open(entry) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) > limit:
                    raise DocumentError(413, "A document in the ZIP exceeds its file size limit.")
                files.append((name, raw))
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, zlib.error) as exc:
        raise DocumentError(400, "Choose a valid ZIP with supported compression.") from exc

    if not files:
        raise DocumentError(400, "No documents found in the ZIP.")
    return files
