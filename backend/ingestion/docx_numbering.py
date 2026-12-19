"""Preserve source numbering declarations; never invent rendered clause labels."""
import hashlib
import re
import xml.etree.ElementTree as ET

from .safety import reject_unsafe_xml


def _name(value):
    return value.rsplit('}', 1)[-1]


def _child(node, name):
    return next((child for child in node if _name(child.tag) == name), None) if node is not None else None


def _attribute(node, name, default=None):
    return next((value for key, value in node.attrib.items() if _name(key) == name), default) if node is not None else default


def _identity(value, *, level=False):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,10}', value) or int(value) > (8 if level else 2147483647):
        raise ValueError('docx_numbering_invalid')
    return str(int(value))


def _properties(node):
    result = {}
    for child in node:
        name = _name(child.tag)
        if name in result:
            raise ValueError('docx_numbering_invalid')
        result[name] = {_name(key): value for key, value in child.attrib.items()}
        if len(child):
            result[name]['source_xml'] = ET.tostring(child, encoding='unicode')
    return result


def read_numbering(archive):
    bundle = {'source_part': 'word/numbering.xml', 'source_sha256': None,
              'instances': {}, 'abstracts': {}, 'styles': {}, 'style_sha256': None,
              'default_styles': [], 'default_num_pr': None, 'invalid': False}
    if archive is None:
        return bundle
    if 'word/styles.xml' in archive.namelist():
        data = archive.read('word/styles.xml')
        reject_unsafe_xml(data)
        root = ET.fromstring(data)
        bundle['style_sha256'] = hashlib.sha256(data).hexdigest()
        bundle['default_num_pr'] = _child(_child(_child(_child(root, 'docDefaults'), 'pPrDefault'), 'pPr'), 'numPr')
        for style in root:
            if _name(style.tag) != 'style' or _attribute(style, 'type') != 'paragraph':
                continue
            identity = _attribute(style, 'styleId')
            if not identity or identity in bundle['styles']:
                bundle['invalid'] = True
                continue
            bundle['styles'][identity] = style
            if _attribute(style, 'default') in {'1', 'true', 'on'}:
                bundle['default_styles'].append(identity)
    if 'word/numbering.xml' not in archive.namelist():
        return bundle
    data = archive.read('word/numbering.xml')
    reject_unsafe_xml(data)
    root = ET.fromstring(data)
    bundle['source_sha256'] = hashlib.sha256(data).hexdigest()
    try:
        if _name(root.tag) != 'numbering':
            raise ValueError('docx_numbering_invalid')
        for node in root:
            kind = _name(node.tag)
            if kind == 'abstractNum':
                identity = _identity(_attribute(node, 'abstractNumId'))
                if identity in bundle['abstracts']:
                    raise ValueError('docx_numbering_invalid')
                levels = {}
                for level in node:
                    if _name(level.tag) != 'lvl':
                        continue
                    index = _identity(_attribute(level, 'ilvl'), level=True)
                    if index in levels:
                        raise ValueError('docx_numbering_invalid')
                    levels[index] = _properties(level)
                bundle['abstracts'][identity] = {'levels': levels,
                    'style_link': _attribute(_child(node, 'styleLink'), 'val'),
                    'num_style_link': _attribute(_child(node, 'numStyleLink'), 'val')}
            elif kind == 'num':
                identity = _identity(_attribute(node, 'numId'))
                if identity == '0' or identity in bundle['instances']:
                    raise ValueError('docx_numbering_invalid')
                abstract_id = _identity(_attribute(_child(node, 'abstractNumId'), 'val'))
                overrides = {}
                for override in node:
                    if _name(override.tag) != 'lvlOverride':
                        continue
                    index = _identity(_attribute(override, 'ilvl'), level=True)
                    if index in overrides:
                        raise ValueError('docx_numbering_invalid')
                    overrides[index] = _properties(override)
                bundle['instances'][identity] = {'abstract_num_id': abstract_id, 'overrides': overrides}
    except ValueError:
        bundle['invalid'] = True
        bundle['instances'].clear()
        bundle['abstracts'].clear()
    return bundle


def paragraph_numbering(paragraph, bundle):
    properties = _child(paragraph, 'pPr')
    direct = _child(properties, 'numPr')
    direct_id = _attribute(_child(direct, 'numId'), 'val')
    direct_level = _attribute(_child(direct, 'ilvl'), 'val')
    style_id = _attribute(_child(properties, 'pStyle'), 'val')
    if style_id is None and len(bundle['default_styles']) == 1:
        style_id = bundle['default_styles'][0]
    declarations = []
    seen = set()
    current = style_id
    invalid = bundle['invalid']
    while current in bundle['styles']:
        if current in seen or len(seen) >= 32:
            invalid = True
            break
        seen.add(current)
        style = bundle['styles'][current]
        num_pr = _child(_child(style, 'pPr'), 'numPr')
        if num_pr is not None:
            declarations.append({'style_id': current, 'num_id': _attribute(_child(num_pr, 'numId'), 'val'),
                                 'level': _attribute(_child(num_pr, 'ilvl'), 'val')})
        current = _attribute(_child(style, 'basedOn'), 'val')
    if bundle['default_num_pr'] is not None:
        declarations.append({'style_id': None, 'num_id': _attribute(_child(bundle['default_num_pr'], 'numId'), 'val'),
                             'level': _attribute(_child(bundle['default_num_pr'], 'ilvl'), 'val')})
    if direct is None and not declarations:
        return None
    identity = direct_id if direct_id is not None else next((item['num_id'] for item in declarations if item['num_id'] is not None), None)
    record = {'num_id': identity, 'level': direct_level, 'style_id': style_id, 'style_declarations': declarations,
              'direct_properties': _properties(direct) if direct is not None else None,
              'source_part': bundle['source_part'], 'source_sha256': bundle['source_sha256'],
              'style_source_part': 'word/styles.xml' if bundle['style_sha256'] else None,
              'style_sha256': bundle['style_sha256'], 'rendered_label': None,
              'status': 'unresolved', 'abstract_num_id': None, 'definition': None, 'override': None}
    try:
        identity = _identity(identity)
        record['num_id'] = identity
        if identity == '0':
            record['status'] = 'disabled'
            return record
        if invalid:
            return record
        instance = bundle['instances'].get(identity)
        if instance is None:
            return record
        record['abstract_num_id'] = instance['abstract_num_id']
        abstract = bundle['abstracts'].get(instance['abstract_num_id'])
        if abstract is None:
            return record
        index = _identity(direct_level, level=True) if direct_level is not None else None
        if index is None:
            matching = [key for key, level in abstract['levels'].items() if level.get('pStyle', {}).get('val') == style_id]
            index = matching[0] if len(matching) == 1 else None
        record.update(level=index, definition=abstract['levels'].get(index), override=instance['overrides'].get(index),
                      style_link=abstract['style_link'], num_style_link=abstract['num_style_link'])
        if record['definition'] is not None:
            record['status'] = 'definition_unverified'
    except ValueError:
        pass
    return record
