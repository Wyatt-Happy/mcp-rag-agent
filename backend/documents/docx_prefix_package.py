"""Project a bounded DOCX prefix onto native inputs. Never extract or inflate here."""
from io import BytesIO
from struct import Struct
from zipfile import ZipFile

from ingestion.safety import enforce_archive_budget

PREFIX_BYTES = 8 * 1024**2
_LOCAL = Struct('<4s5H3I2H')
_CENTRAL = Struct('<4s6H3I5H2I')
_END = Struct('<4s4H2IH')
_BODY = 'word/document.xml'
_PARTS = {_BODY, '[Content_Types].xml', 'word/styles.xml', 'word/numbering.xml',
          'word/comments.xml', 'word/endnotes.xml', 'word/footnotes.xml'}


def native_package(prefix):
    """Follow complete normal local records only. A miss always means use ordinary ingestion."""
    if not isinstance(prefix, bytes) or len(prefix) > PREFIX_BYTES:
        return None
    data, directory, seen = BytesIO(), BytesIO(), set()
    pos = count = expanded = 0
    body = False
    while pos + _LOCAL.size <= len(prefix):
        fields = _LOCAL.unpack_from(prefix, pos)
        magic, version, flags, method, _, _, crc, compressed, size, ns, xs = fields
        # No descriptors, encryption, ZIP64, external files or guessed boundaries.
        if (magic != b'PK\x03\x04' or version > 20 or flags & ~0x0806
                or method not in (0, 8) or not 0 < ns <= 300 or xs > 16384
                or len(seen) >= 128 or max(compressed, size) >= 0xffffffff
                or method == 0 and compressed != size):
            return None
        start = pos + _LOCAL.size + ns + xs
        end = start + compressed
        if end > len(prefix):
            break
        name = prefix[pos + _LOCAL.size:pos + _LOCAL.size + ns]
        if not name.isascii():
            return None
        n = name.decode('ascii')
        folded = n.lower()
        if (not n.isprintable() or folded in seen or any(c in n for c in ':\\%')
                or any(s in ('', '.', '..') for s in n.rstrip('/').split('/'))
                or folded.startswith(('word/embeddings/', 'word/externallinks/', 'word/activex/'))
                or folded.endswith('vbaproject.bin')):
            return None
        seen.add(folded)
        pos = end
        if not (n in _PARTS or folded.endswith('.rels')
                or n.startswith(('word/header', 'word/footer')) and n.endswith('.xml')):
            continue
        expanded += size
        if expanded > 128 * 1024**2:
            return None
        # Reconstruct canonical headers without custom flags, attributes or extra fields.
        directory.write(_CENTRAL.pack(b'PK\x01\x02', 20, 20, 0, method, 0, 33, crc,
                                      compressed, size, ns, 0, 0, 0, 0, 0, data.tell()))
        directory.write(name)
        data.write(_LOCAL.pack(b'PK\x03\x04', 20, 0, method, 0, 33, crc, compressed, size, ns, 0))
        data.write(name)
        data.write(memoryview(prefix)[start:end])
        count += 1
        body |= n == _BODY
    if not body:
        return None
    offset = data.tell()
    data.write(directory.getvalue())
    data.write(_END.pack(b'PK\x05\x06', 0, 0, count, count, directory.tell(), offset, 0))
    with ZipFile(data) as archive:
        enforce_archive_budget(archive)
    return data.getvalue()
