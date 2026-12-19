"""Read equations as data. Never activate OLE, Office, macros or external links."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import subprocess
import sys
import xml.etree.ElementTree as ET

# This module also runs as a decoder script; the OOXML parent applies this same
# XML check before any document/relationship is converted to a tree.
def _safe_xml(data):
    if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
        raise ValueError('xml_external_entity')
    return ET.fromstring(data)

MATH_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
MATHML_NS = 'http://www.w3.org/1998/Math/MathML'
DECODER = 'mathtypejx:7d90e7274c85cf56ac28d4d15e593044693d7e70'


def _name(node):
    return node.tag.rsplit('}', 1)[-1]


def _attr(node, name, default=''):
    return next((value for key, value in node.attrib.items()
                 if key.rsplit('}', 1)[-1] == name), default)


def _equation(node):
    return _name(node) == 'OLEObject' and _attr(node, 'ProgID') in {'Equation.DSMT4', 'Equation.3'}


def equation_index(archive, document):
    """Resolve only local, bounded equation binaries referenced by document.xml."""
    relationships = {}
    if 'word/_rels/document.xml.rels' in archive.namelist():
        for row in _safe_xml(archive.read('word/_rels/document.xml.rels')):
            identity = row.attrib.get('Id')
            if identity in relationships:
                raise ValueError('docx_formula_relationship_invalid')
            relationships[identity] = row.attrib
    result, binaries = {}, {}
    for node in document.iter():
        if not _equation(node):
            continue
        identity = _attr(node, 'id')
        if identity in result:
            continue
        source = {'format': 'mathtype', 'relationship_id': identity,
                  'source_part': 'word/document.xml', 'decoder': DECODER}
        result[identity] = source
        relationship = relationships.get(identity, {})
        target = relationship.get('Target', '')
        if (relationship.get('TargetMode', '').lower() == 'external'
                or not relationship.get('Type', '').endswith('/oleObject')
                or not target or '\\' in target or ':' in target
                or PurePosixPath(target).is_absolute() or '..' in PurePosixPath(target).parts):
            continue
        part = posixpath.normpath('word/' + target)
        if not part.startswith('word/embeddings/'):
            continue
        try:
            archive.getinfo(part)
        except KeyError:
            continue
        data = archive.read(part)
        stamp = hashlib.sha256(data).hexdigest()
        source.update(binary_part=part, sha256=stamp)
        binaries[stamp] = base64.b64encode(data).decode('ascii')
    if binaries:
        # Batches bound each decoder process, not the accepted document size.
        # One failed equation batch leaves a visible gap and keeps readable text.
        decoded, batch, size = {}, {}, 0
        for stamp, value in binaries.items():
            if batch and (len(batch) == 256 or size + len(value) > 8 * 1024 * 1024):
                decoded.update(_decode_batch(batch))
                batch, size = {}, 0
            batch[stamp] = value
            size += len(value)
        if batch:
            decoded.update(_decode_batch(batch))
        for source in result.values():
            value = decoded.get(source.get('sha256'))
            if value:
                source.update(value)
    return result


def _decode_batch(binaries):
    try:
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--decode'],
            input=json.dumps(binaries).encode('utf-8'), capture_output=True, timeout=120,
            check=False, cwd=Path(__file__).resolve().parent,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        if child.returncode or len(child.stdout) > 16 * 1024 * 1024:
            raise ValueError('docx_formula_decoder_failed')
        decoded = json.loads(child.stdout)
        if not isinstance(decoded, dict) or set(decoded) != set(binaries):
            raise ValueError('docx_formula_decoder_failed')
        for value in decoded.values():
            if value is not None and (not isinstance(value, dict)
                    or set(value) != {'mathml', 'latex'}
                    or not all(isinstance(value[key], str) for key in value)):
                raise ValueError('docx_formula_decoder_failed')
        return decoded
    except subprocess.TimeoutExpired:
        error = 'docx_formula_decode_timeout'
    except (ValueError, OSError):
        error = 'docx_formula_decoder_failed'
    return {stamp: {'error': error} for stamp in binaries}


def _latex(mathml):
    """Keep the original MathML too; never flatten unknown structural elements."""
    from mathml_to_latex.converter import MathMLToLaTeX
    root = ET.fromstring(mathml)
    allowed = {'math', 'mrow', 'mi', 'mn', 'mo', 'mtext', 'msub', 'msup',
               'msubsup', 'mfrac', 'msqrt', 'mroot', 'mtable', 'mtr', 'mtd',
               'mover', 'munder', 'munderover', 'mfenced', 'mstyle', 'mspace'}
    arity = {'mfrac': 2, 'msub': 2, 'msup': 2, 'msubsup': 3, 'mroot': 2,
             'mover': 2, 'munder': 2, 'munderover': 3}
    nodes = list(root.iter())
    if len(nodes) > 4096 or not ''.join(root.itertext()).strip():
        raise ValueError('docx_formula_unrecognized')
    for node in nodes:
        name = _name(node)
        if name not in allowed or (name in arity and
                (len(node) != arity[name] or any(not ''.join(c.itertext()).strip() for c in node))):
            raise ValueError('docx_formula_unrecognized')
    value = MathMLToLaTeX.convert(mathml)
    if not value or len(value) > 8192:
        raise ValueError('docx_formula_unrecognized')
    return value


def _omml(node):
    """Small structural adapter; unsupported OMML is reported, never concatenated."""
    name = _name(node)
    if name.endswith('Pr'):
        return None
    if name in {'oMath', 'oMathPara', 'e', 'num', 'den', 'sub', 'sup', 'deg'}:
        result = ET.Element('math' if name in {'oMath', 'oMathPara'} else 'mrow')
        if name in {'oMath', 'oMathPara'}:
            result.set('xmlns', MATHML_NS)
        result.extend(value for child in node if (value := _omml(child)) is not None)
        return result
    if name == 'r':
        result = ET.Element('mrow')
        for child in node:
            if _name(child) == 't':
                for char in child.text or '':
                    token = ET.Element('mn' if char.isdigit() else 'mi' if char.isalpha() else 'mo')
                    token.text = char
                    result.append(token)
            elif not _name(child).endswith('Pr'):
                raise ValueError('docx_formula_unrecognized')
        return result
    structure = {'f': ('mfrac', ('num', 'den')), 'sSub': ('msub', ('e', 'sub')),
                 'sSup': ('msup', ('e', 'sup')), 'sSubSup': ('msubsup', ('e', 'sub', 'sup'))}
    if name in structure:
        tag, slots = structure[name]
        if any(_name(child) not in {*slots, name + 'Pr'} for child in node):
            raise ValueError('docx_formula_unrecognized')
        if name == 'f':
            properties = next((child for child in node if _name(child) == 'fPr'), ())
            if any(_name(child) == 'type' and _attr(child, 'val') not in {'bar', 'lin', 'skw'}
                   for child in properties):
                raise ValueError('docx_formula_unrecognized')
        result = ET.Element(tag)
        for slot in slots:
            child = next((child for child in node if _name(child) == slot), None)
            if child is None:
                raise ValueError('docx_formula_unrecognized')
            result.append(_omml(child))
        return result
    if name == 'rad':
        if any(_name(child) not in {'deg', 'e', 'radPr'} for child in node):
            raise ValueError('docx_formula_unrecognized')
        degree = next((child for child in node if _name(child) == 'deg'), None)
        body = next((child for child in node if _name(child) == 'e'), None)
        if body is None:
            raise ValueError('docx_formula_unrecognized')
        properties = next((child for child in node if _name(child) == 'radPr'), ())
        hidden_degree = any(_name(child) == 'degHide' and
            _attr(child, 'val', '1') in {'1', 'true', 'on'} for child in properties)
        has_degree = (not hidden_degree and degree is not None
                      and bool(''.join(degree.itertext()).strip()))
        result = ET.Element('mroot' if has_degree else 'msqrt')
        result.append(_omml(body))
        if has_degree:
            result.append(_omml(degree))
        return result
    raise ValueError('docx_formula_unrecognized')


def paragraph_math(paragraph, equations):
    """Preserve inline variables in place and record every equation's provenance."""
    sources = []
    flags = []
    def visit(node):
        name = _name(node)
        is_omml = node.tag.startswith('{' + MATH_NS + '}') and name in {'oMath', 'oMathPara'}
        if name == 'object' and any(_equation(child) for child in node.iter()):
            values = []
            for child in node.iter():
                if _equation(child):
                    source = dict(equations.get(_attr(child, 'id'), {'format': 'mathtype'}))
                    sources.append(source)
                    if source.get('latex'):
                        values.append('$' + source['latex'] + '$')
                    else:
                        values.append('[公式未识别]')
                        flags.append('docx_formula_unrecognized')
            return ''.join(values)
        if is_omml:
            xml = ET.tostring(node, encoding='utf-8')
            source = {'format': 'omml', 'source_part': 'word/document.xml',
                      'sha256': hashlib.sha256(xml).hexdigest(), 'decoder': 'ooxml-structural-mathml/v1'}
            sources.append(source)
            try:
                mathml = ET.tostring(_omml(node), encoding='unicode')
                source.update(mathml=mathml, latex=_latex(mathml))
                return '$' + source['latex'] + '$'
            except (ValueError, TypeError, ET.ParseError):
                flags.append('docx_formula_unrecognized')
                return '[公式未识别]'
        if name in {'t', 'delText'}:
            return node.text or ''
        if name == 'tab':
            return '\t'
        if name in {'br', 'cr'}:
            return '\n'
        return ''.join(visit(child) for child in node)
    return visit(paragraph), sources, flags


def _decode():
    # Same data-only libraries on Linux/Windows; no Office installation required.
    if os.name != 'nt':
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    from mathtypejx.mtef.mathml import mtef_to_mathml
    values = json.loads(sys.stdin.buffer.read(16 * 1024 * 1024 + 1))
    result = {}
    for stamp, value in values.items():
        data = base64.b64decode(value, validate=True)
        if hashlib.sha256(data).hexdigest() != stamp:
            raise ValueError('docx_formula_source_changed')
        try:
            mathml = mtef_to_mathml(data)
            result[stamp] = {'mathml': mathml, 'latex': _latex(mathml)} if mathml else None
        except (ValueError, TypeError, ET.ParseError, RecursionError):
            result[stamp] = None
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))


if __name__ == '__main__' and sys.argv[1:] == ['--decode']:
    _decode()
