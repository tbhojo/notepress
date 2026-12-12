#!/usr/bin/env python3
"""NotePress: export supported handwritten Apple Notes as paginated vector PDFs.

Uses the local Notes library and Apple frameworks. No Python packages required.
See README.md for the tested format and compatibility limits.
"""
# SPDX-License-Identifier: MIT
import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
NOTES = Path.home() / 'Library/Group Containers/group.com.apple.notes'


def varint(data, index):
    if index < len(data) and data[index] < 128:
        return data[index], index + 1
    value = shift = 0
    while index < len(data) and shift <= 63:
        byte = data[index]
        index += 1
        value |= (byte & 127) << shift
        if not byte & 128:
            return value, index
        shift += 7
    raise ValueError('Invalid protobuf integer')


def _fields(data, target=None):
    # One framing/validation pass shared by parse(), values() and first().
    # Only the requested field's payload is sliced; everything else advances
    # by its length so malformed trailing bytes are still rejected.
    index = 0
    size = len(data)
    while index < size:
        # Paper's common field tags fit in one byte; larger tags still use the
        # full decoder, including its truncation checks.
        tag = data[index]
        if tag < 128:
            index += 1
        else:
            tag, index = varint(data, index)
        number, wire = tag >> 3, tag & 7
        if number < 1:
            raise ValueError('Invalid protobuf field')
        capture = target is None or number == target
        if wire == 0:
            value, index = varint(data, index)
        elif wire in (1, 5):
            count = 8 if wire == 1 else 4
            if index + count > size:
                raise ValueError('Truncated protobuf field')
            value = data[index:index + count] if capture else None
            index += count
        elif wire == 2:
            count, index = varint(data, index)
            end = index + count
            if end > size:
                raise ValueError('Truncated protobuf field')
            value = data[index:end] if capture else None
            index = end
        else:
            raise ValueError('Unsupported protobuf wire type')
        if capture:
            yield number, wire, value


def parse(data):
    return list(_fields(data))


def values(data, number):
    return [value for _, _, value in _fields(data, number)]


def first(data, number):
    missing = object()
    result = missing
    for _, _, value in _fields(data, number):
        if result is missing:
            result = value
    if result is missing:
        raise ValueError('Missing field %d in drawing data' % number)
    return result


def packed(data):
    result = []
    index = 0
    while index < len(data):
        value, index = varint(data, index)
        result.append(value)
    return result


def encode_int(value):
    if value < 128:
        return bytes((value,))
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def field(number, value):
    if isinstance(value, int):
        return encode_int(number << 3) + encode_int(value)
    return encode_int((number << 3) | 2) + encode_int(len(value)) + value


class PaperDrawing:
    def __init__(self, database, *, connection=None):
        def load(connection):
            return {
                key: data[8:] if data[:4] == b'crdt' else data
                for key, data in connection.execute('SELECT Id, Data FROM Reference')
            }

        if connection is None:
            with contextlib.closing(sqlite3.connect(str(database))) as owned:
                self.rows = load(owned)
        else:
            self.rows = load(connection)
        self._schemas = {}
        self._metadata_cache = {}
        self._metadata_active = set()
        if b'\xff' not in self.rows:
            raise ValueError('Unsupported Paper database: no root record')
        canvas_ids = self.references(self.rows[b'\xff'])
        if len(canvas_ids) != 1:
            raise ValueError('Unsupported Paper canvas structure')
        canvas = self.record_fields(canvas_ids[0])
        # Unsupported objects must never silently disappear from a successful PDF.
        if (set(canvas) - {'bounds', 'frame', 'drawing', 'subelements'}
                or 'drawing' not in canvas or 'bounds' not in canvas):
            raise ValueError('Unsupported canvas elements; this exporter supports pen strokes and unfilled circles/ellipses')
        self.shapes = self.canvas_shapes(canvas['subelements']) if 'subelements' in canvas else []
        rect = first(canvas['bounds'], 4)
        if len(rect) != 32:
            raise ValueError('Unsupported canvas bounds')
        self.width = struct.unpack('>4d', rect)[2]
        drawing_ids = self.references(canvas['drawing'])
        if len(drawing_ids) != 1:
            raise ValueError('Unsupported drawing reference')
        drawing = self.record_fields(drawing_ids[0])
        if set(drawing) - {'canvasBounds', 'strokes'} or 'strokes' not in drawing:
            raise ValueError('Unsupported drawing elements')
        roots = self.references(drawing['strokes'])
        self.leaves = [leaf for root in roots for leaf in self.leaf_strokes(root)]
        if (not self.leaves and not self.shapes) or len(self.leaves) != len(set(self.leaves)):
            raise ValueError('Empty drawing or unsupported repeated stroke references')

    def references(self, data):
        result = []
        seen = set()

        def visit(value):
            try:
                fields = parse(value)
            except ValueError:
                return
            for number, wire, item in fields:
                if wire != 2 or item in seen:
                    continue
                seen.add(item)
                if item in self.rows:
                    result.append(item)
                else:
                    visit(item)

        visit(data)
        return result

    def body(self, key):
        return first(self.rows[key], 1)

    def _schema_names(self, schema):
        names = self._schemas.get(schema)
        if names is None:
            names = tuple(value.decode('utf-8') for value in values(schema, 2))
            self._schemas[schema] = names
        return names

    def record_fields(self, key):
        row_fields = parse(self.rows[key])
        body = schema = None
        for number, wire, value in row_fields:
            if number == 1 and body is None:
                body = value
            elif number == 6 and schema is None:
                schema = value
        if body is None:
            raise ValueError('Missing field 1 in drawing data')
        if schema is None:
            raise ValueError('Missing field 6 in drawing data')
        body_fields = parse(first(body, 4))
        keys = None
        registers = []
        for number, wire, value in body_fields:
            if number == 1 and keys is None:
                keys = packed(value)
            elif number == 2:
                registers.append(value)
        if keys is None:
            raise ValueError('Missing field 1 in drawing data')
        if len(keys) != len(registers):
            raise ValueError('Unsupported record fields')
        names = self._schema_names(schema)
        result = {}
        for index, register in zip(keys, registers):
            if index >= len(names):
                raise ValueError('Unsupported record field index %d' % index)
            name = names[index]
            decoded = parse(register)
            if not decoded:
                raise ValueError('Unsupported empty record value')
            kind = decoded[0][0]
            if kind == 1:
                nested = next((value for number, wire, value in decoded if number == 1), None)
                if nested is None:
                    raise ValueError('Missing field 1 in drawing data')
                value = first(nested, 2)
            elif kind == 9 and name in ('strokes', 'subelements'):
                value = register
            elif kind == 4 and name == 'secondaryProperties':
                value = register
            else:
                raise ValueError('Unsupported record value for %r (record kind %d)' % (name, kind))
            result[name] = value
        return result

    def canvas_shapes(self, collection):
        shapes = []
        for key in self.references(collection):
            record = self.record_fields(key)
            required = {'frame', 'type', 'strokeColor', 'strokeWidth', 'opacity'}
            allowed = required | {'secondaryProperties', 'resizeBehavior'}
            if not required.issubset(record) or set(record) - allowed:
                raise ValueError('Unsupported canvas object; only unfilled circles/ellipses are supported alongside pen strokes')
            # Paper encodes the ellipse variant as enum case 1 with an empty tuple.
            variant = first(record['type'], 12)
            if parse(variant) != [(1, 0, 1), (2, 2, b'\x72\x00')]:
                raise ValueError('Unsupported canvas shape; only unfilled circles/ellipses are supported')
            if 'secondaryProperties' in record:
                secondary = first(record['secondaryProperties'], 4)
                names = self._schema_names(first(self.rows[key], 6))
                indexes = packed(first(secondary, 1))
                registers = values(secondary, 2)
                if len(indexes) != len(registers):
                    raise ValueError('Unsupported shape secondary properties')
                for index, register in zip(indexes, registers):
                    if index >= len(names):
                        raise ValueError('Unsupported shape secondary property index %d' % index)
                    value = first(first(register, 1), 2)
                    if names[index] != 'resizeBehavior' or parse(value) != [(5, 0, 0)]:
                        raise ValueError('Unsupported shape secondary property %r' % names[index])
            if 'resizeBehavior' in record and parse(record['resizeBehavior']) != [(5, 0, 0)]:
                raise ValueError('Unsupported shape resize behavior')

            def unpack(value, number, fmt, description):
                raw = first(value, number)
                if not isinstance(raw, bytes) or len(raw) != struct.calcsize(fmt):
                    raise ValueError('Unsupported shape ' + description)
                return struct.unpack(fmt, raw)

            frame = unpack(record['frame'], 4, '>4d', 'frame')
            color_items = values(first(record['strokeColor'], 9), 1)
            if len(color_items) != 1:
                raise ValueError('Unsupported shape color')
            color = unpack(color_items[0], 4, '>4f', 'color')
            width = unpack(record['strokeWidth'], 2, '<d', 'stroke width')[0]
            opacity = unpack(record['opacity'], 2, '<d', 'opacity')[0]
            if (not all(math.isfinite(value) for value in (*frame, *color, width, opacity))
                    or frame[2] <= 0 or frame[3] <= 0 or width <= 0
                    or not all(0 <= value <= 1 for value in (*color, opacity))):
                raise ValueError('Invalid shape geometry or appearance')
            shapes.append({'kind': 'ellipse', 'frame': frame, 'stroke': color,
                           'width': width, 'opacity': opacity})
        return shapes

    def leaf_strokes(self, key, depth=0):
        if depth > 50:
            raise ValueError('Drawing reference nesting is too deep')
        decoded = parse(self.body(key))
        if not decoded:
            raise ValueError('Unsupported empty stroke collection')
        number, wire, value = decoded[0]
        if number == 4:
            return [key]
        if number in (1, 6):
            return [leaf for reference in self.references(value)
                    for leaf in self.leaf_strokes(reference, depth + 1)]
        raise ValueError('Unsupported stroke collection')

    @staticmethod
    def find_ink(data):
        try:
            fields = parse(data)
        except ValueError:
            return None
        if any(number == 2 and wire == 2 and value.startswith(b'com.apple.ink.')
               for number, wire, value in fields):
            return data
        for number, wire, value in fields:
            if wire == 2:
                ink = PaperDrawing.find_ink(value)
                if ink is not None:
                    return ink
        return None

    def _metadata(self, key):
        cached = self._metadata_cache.get(key)
        if cached is not None:
            return cached
        if key in self._metadata_active:
            raise ValueError('Drawing property inheritance cycle')
        self._metadata_active.add(key)
        try:
            record = self.record_fields(key)
            if set(record) - {'inherited', 'ink', 'transform'}:
                raise ValueError('Unsupported inherited drawing properties')
            result = {}
            if 'inherited' in record:
                references = self.references(record['inherited'])
                if len(references) != 1:
                    raise ValueError('Unsupported inherited reference')
                result.update(self._metadata(references[0]))
            if 'ink' in record:
                ink = self.find_ink(record['ink'])
                if ink is None:
                    raise ValueError('Unsupported ink data')
                if first(ink, 2) != b'com.apple.ink.pen':
                    raise ValueError('Only pen ink is supported; other brushes need separate rendering')
                result['ink'] = ink
            if 'transform' in record:
                raw = first(record['transform'], 4)
                if len(raw) != 48:
                    raise ValueError('Unsupported stroke transform')
                result['transform'] = struct.unpack('>6d', raw)
            self._metadata_cache[key] = result
            return result
        finally:
            self._metadata_active.discard(key)

    def _stroke_properties(self, record):
        properties = first(record['properties'], 14)
        keys = packed(first(properties, 1))
        vals = values(properties, 2)
        if len(keys) != len(vals):
            raise ValueError('Unsupported stroke properties')
        result = dict(zip(keys, vals))
        if set(result) - {0, 2, 3, 4, 9}:
            raise ValueError('Unsupported stroke features; no PDF was produced')
        if not {0, 2, 3, 9}.issubset(result):
            raise ValueError('Missing required stroke properties')
        for enum_key in (2, 9):
            if first(result[enum_key], 5) != 0:
                raise ValueError('Unsupported stroke variant')
        return result

    def _stroke_path(self, properties):
        path_ids = self.references(properties[3])
        if len(path_ids) != 1:
            raise ValueError('Unsupported stroke path reference')
        return first(first(first(self.body(path_ids[0]), 10), 1), 2)

    def save_classic_drawing(self, output):
        inks = []
        ink_indexes = {}
        transforms = {}
        plans = []
        stats = {'strokes': 0, 'masks': 0, 'transforms': 0}
        for leaf in self.leaves:
            record = self.record_fields(leaf)
            if set(record) != {'inherited', 'properties'}:
                raise ValueError('Unsupported stroke record')
            inherited = self.references(record['inherited'])
            if len(inherited) != 1:
                raise ValueError('Unsupported stroke inheritance')
            key = inherited[0]
            metadata = self._metadata(key)
            if 'ink' not in metadata:
                raise ValueError('Missing ink in inherited drawing properties')
            ink = metadata['ink']
            ink_index = ink_indexes.get(ink)
            if ink_index is None:
                ink_index = len(inks)
                inks.append(ink)
                ink_indexes[ink] = ink_index
            if key in transforms:
                transform = transforms[key]
            else:
                transform = None
                if 'transform' in metadata:
                    transform = b''.join(
                        encode_int((number << 3) | 5) + struct.pack('<f', value)
                        for number, value in enumerate(metadata['transform'], 1))
                transforms[key] = transform
            if transform is not None:
                stats['transforms'] += 1
            properties = self._stroke_properties(record)
            path = self._stroke_path(properties)
            mask = first(properties[4], 4) if 4 in properties else None
            if mask is not None:
                stats['masks'] += 1
            if len(leaf) != 17:
                raise ValueError('Unsupported stroke identifier')
            plans.append((leaf, ink_index, path, mask, transform, first(properties[0], 1)))
            stats['strokes'] += 1
        # Serialize in one buffered pass: inks must precede strokes but each
        # stroke is written field-by-field without a second whole-payload copy.
        constants = (field(2, b'\x08\x00\x10\x01\x18\x01'),
                     field(3, b'\x08\x00\x10\x01\x18\x00'))
        stroke_tag = encode_int(5 << 3 | 2)
        with output.open('wb') as stream:
            stream.write(b'wrd\xf0\x01\x00\x08\x00')
            stream.write(field(2, bytes(16)))
            stream.write(field(2, uuid.uuid4().bytes))
            stream.write(field(3, b'\x08\x00\x10\x00\x18\x00'))
            stream.write(field(3, b'\x08\x01\x10\x01\x18\x01'))
            for ink in inks:
                stream.write(field(4, ink))
            for leaf, ink_index, path, mask, transform, stroke_id in plans:
                parts = [field(1, leaf[1:]), constants[0], constants[1],
                         field(4, ink_index), field(5, path), field(8, stroke_id)]
                if transform is not None:
                    parts.append(field(7, transform))
                if mask is not None:
                    parts.append(mask)
                stream.write(stroke_tag)
                stream.write(encode_int(sum(len(part) for part in parts)))
                for part in parts:
                    stream.write(part)
            stream.write(field(7, b'\x08\x00\x10\x00\x18\x00'))
            stream.write(field(8, uuid.uuid4().bytes))
        return stats


def readonly(path):
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)


def active_notes(titles=(), note_id=None, connection=None):
    query = (
        'SELECT n.Z_PK, n.ZIDENTIFIER, n.ZTITLE1, COALESCE(f.ZTITLE2, \'\'), '
        'n.ZCREATIONDATE3, n.ZMODIFICATIONDATE1 '
        'FROM ZICCLOUDSYNCINGOBJECT n '
        'JOIN ZICCLOUDSYNCINGOBJECT f ON f.Z_PK=n.ZFOLDER '
        'WHERE n.ZTITLE1 IS NOT NULL AND COALESCE(n.ZMARKEDFORDELETION,0)=0 '
        'AND COALESCE(f.ZFOLDERTYPE,0)<>1 '
        "AND COALESCE(f.ZIDENTIFIER,'') NOT LIKE 'TrashFolder%'"
    )
    parameters = []
    if titles:
        query += ' AND n.ZTITLE1 IN (' + ','.join('?' for _ in titles) + ')'
        parameters.extend(titles)
    if note_id:
        query += ' AND n.ZIDENTIFIER=?'
        parameters.append(note_id)
    query += (' ORDER BY n.ZMODIFICATIONDATE1 DESC, n.ZCREATIONDATE3 DESC, '
              'n.ZTITLE1 COLLATE NOCASE, f.ZTITLE2, n.ZIDENTIFIER')
    if connection is None:
        connection = readonly(NOTES / 'NoteStore.sqlite')
        try:
            return connection.execute(query, parameters).fetchall()
        finally:
            connection.close()
    return connection.execute(query, parameters).fetchall()


def print_note_list(titles=()):
    matches = active_notes(titles)
    if not matches:
        print('No matching active notes found.')
        return

    def cell(value):
        return value.replace('\t', '\\t').replace('\r', '\\r').replace('\n', '\\n')

    def date(value):
        if value is None:
            return '-'
        timestamp = datetime(2001, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=value)
        return timestamp.astimezone().strftime('%Y-%m-%d %H:%M %Z')

    rows = [(cell(identifier), cell(folder), date(created), date(updated), cell(title))
            for _, identifier, title, folder, created, updated in matches]
    headings = ('NOTE ID', 'FOLDER', 'CREATED (LOCAL)', 'UPDATED (LOCAL)', 'TITLE')
    widths = [max(len(label), max(len(row[index]) for row in rows))
              for index, label in enumerate(headings)]
    for row in [headings] + rows:
        print('  '.join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def locate_note(title, note_id=None, connection=None):
    if connection is None:
        connection = readonly(NOTES / 'NoteStore.sqlite')
        try:
            return locate_note(title, note_id, connection)
        finally:
            connection.close()
    matches = active_notes(() if title is None else (title,), note_id, connection)
    if len(matches) != 1:
        if note_id is not None:
            qualifier = '' if title is None else ' with title %r' % title
            raise ValueError('Expected one active note for ID %r%s; found %d. Check --list.' %
                             (note_id, qualifier, len(matches)))
        raise ValueError('Expected one note named %r; found %d. Run --list with the title to find note IDs, then select one with --note-id.' % (title, len(matches)))
    attachments = connection.execute(
        'SELECT a.ZIDENTIFIER,a.ZTYPEUTI,c.ZIDENTIFIER '
        'FROM ZICCLOUDSYNCINGOBJECT a '
        'LEFT JOIN ZICCLOUDSYNCINGOBJECT c ON c.Z_PK=a.ZACCOUNT1 '
        'WHERE a.ZNOTE=? AND COALESCE(a.ZMARKEDFORDELETION,0)=0', (matches[0][0],)).fetchall()
    if len(attachments) != 1 or attachments[0][1] != 'com.apple.paper':
        raise ValueError('Supported notes must contain exactly one Paper drawing and no other attachments')
    attachment_id, _, account_id = attachments[0]
    if not account_id:
        raise ValueError('Notes account could not be located')
    path = NOTES / 'Accounts' / account_id / 'Paper/Bundles' / (attachment_id + '.bundle') / 'Database/data.sqlite3'
    if not path.is_file():
        raise ValueError('The drawing has not been downloaded to this Mac. Open it in Notes and retry.')
    # A note with typed text must not silently lose that text.
    note_data = connection.execute('SELECT ZDATA FROM ZICNOTEDATA WHERE ZNOTE=?', (matches[0][0],)).fetchone()
    if note_data:
        import gzip
        import zlib
        try:
            document = gzip.decompress(note_data[0])
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError('The note data is corrupt; cannot verify that the note has no typed text') from error
        # Document.field2 -> note wrapper.field3 -> body.field2 UTF-8 text.
        texts = []
        for note in values(document, 2):
            for body in values(note, 3):
                texts.extend(values(body, 2))
        if not texts:
            raise ValueError('Could not verify that the note has no typed body text')
        if any(text.decode('utf-8').replace('\ufffc', '').strip() for text in texts):
            raise ValueError('This note also has typed text; this pen-only exporter would omit it')
    return matches[0][2], path


def renderer():
    binary = HERE / 'renderer'
    source = HERE / 'renderer.mm'
    plist = HERE / 'Info.plist'
    script = Path(__file__).resolve()
    stamp = HERE / 'build' / 'renderer-build.json'
    command = ['xcrun', 'clang++', '-std=c++17', '-O2', '-fobjc-arc', '-framework', 'Foundation',
               '-framework', 'AppKit', '-framework', 'CoreGraphics', '-framework', 'PencilKit',
               str(source), '-Wl,-sectcreate,__TEXT,__info_plist,' + str(plist),
               '-o', str(binary)]
    inputs = {}
    for path in (script, source, plist):
        try:
            info = os.stat(path)
        except FileNotFoundError:
            inputs[str(path)] = None
        else:
            inputs[str(path)] = [info.st_mtime_ns, info.st_size]
    try:
        recorded = json.loads(stamp.read_text())
    except (OSError, ValueError):
        recorded = None
    try:
        binary_info = os.stat(binary)
    except FileNotFoundError:
        binary_info = None
    up_to_date = False
    if binary_info is not None and recorded == {'command': command, 'inputs': inputs}:
        newest_input = max((value[0] for value in inputs.values() if value), default=0)
        up_to_date = binary_info.st_mtime_ns >= newest_input
    if not up_to_date:
        print('Compiling the local renderer...', flush=True)
        subprocess.run(command, check=True)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        # Record the inputs used for the decision, so a mid-build edit triggers
        # another rebuild instead of being mistaken for a fresh binary.
        stamp.write_text(json.dumps({'command': command, 'inputs': inputs}))
    return binary


def snapshot(source, destination, attempts=3):
    sources = [source, Path(str(source) + '-wal')]
    targets = [destination, Path(str(destination) + '-wal')]

    def fingerprint():
        result = []
        for file in sources:
            try:
                info = os.stat(file)
            except FileNotFoundError:
                result.append(None)
            else:
                result.append((info.st_ino, info.st_size, info.st_mtime_ns))
        return result

    for attempt in range(attempts):
        before = fingerprint()
        if before[0] is None:
            if attempt + 1 == attempts:
                raise FileNotFoundError(str(sources[0]))
            continue
        try:
            for original, target, signature in zip(sources, targets, before):
                if signature is not None:
                    shutil.copyfile(str(original), str(target))
                else:
                    try:
                        target.unlink()
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            # A sidecar can disappear between stat and copy; retry with fresh
            # fingerprints. Permission errors and other OSErrors propagate.
            continue
        if before == fingerprint():
            return
    raise RuntimeError('Notes changed during the snapshot; wait for editing/sync to finish and retry')


def _default_destination(title, output_dir):
    safe = re.sub(r'[/\\:\x00-\x1f]', '_', title).strip() or 'Untitled'
    if set(safe) == {'.'}:
        safe = 'Untitled'
    return (output_dir / (safe + '.pdf')).expanduser().resolve()


def export(title, destination, overwrite, note_id=None, *, output_dir=HERE / 'Exports'):
    started = time.perf_counter()
    def check_output(path):
        if not overwrite and path.exists():
            raise ValueError('Output already exists: %s (use --overwrite to replace it)' % path)

    if destination is not None:
        check_output(destination)
    title, source = locate_note(title, note_id)
    if destination is None:
        destination = _default_destination(title, output_dir)
        check_output(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Everything after this snapshot operates on local temporary copies.
    with tempfile.TemporaryDirectory(prefix='apple-notes-export-') as temp:
        temp = Path(temp)
        snapshot_file = temp / 'drawing.sqlite3'
        # Snapshot source files without requiring SQLite to create a shared-memory
        # sidecar beside the live Notes database. Retry if Notes changes them.
        snapshot(source, snapshot_file)
        check = sqlite3.connect(str(snapshot_file))
        try:
            if check.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise RuntimeError('The drawing snapshot failed its integrity check')
            drawing = PaperDrawing(snapshot_file, connection=check)
        finally:
            check.close()
        classic = temp / 'original-strokes.drawing'
        stats = drawing.save_classic_drawing(classic)
        width = drawing.width
        shapes_data = drawing.shapes
        # The renderer only needs the classic drawing; release the parsed CRDT
        # graph before the subprocess so it does not stay resident there.
        drawing.rows.clear()
        del drawing
        print('%s: %d strokes, %d moved strokes, %d erasure masks, %d circles/ellipses' %
              (title, stats['strokes'], stats['transforms'], stats['masks'], len(shapes_data)), flush=True)
        # Keep the previous output intact until rendering and coverage checks pass.
        with tempfile.TemporaryDirectory(prefix='.notes-export-', dir=str(destination.parent)) as stage:
            staged = Path(stage) / 'export.pdf'
            command = [str(renderer()), str(classic), str(width), str(staged), title]
            if shapes_data:
                shapes = temp / 'shapes.json'
                shapes.write_text(json.dumps(shapes_data))
                command.append(str(shapes))
            result = subprocess.run(command,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode:
                raise RuntimeError('Renderer failed:\n' + result.stderr + result.stdout)
            summary = [line for line in result.stdout.splitlines() if line.startswith(('Visible strokes', 'Verified'))]
            print('\n'.join(summary), flush=True)
            with staged.open('rb') as stream:
                is_pdf = stream.read(5) == b'%PDF-'
            if not is_pdf:
                raise RuntimeError('Renderer did not produce a PDF')
            os.replace(str(staged), str(destination))
    print('Saved %s (%.1f MB) in %.1f seconds' %
          (destination, destination.stat().st_size / 1e6, time.perf_counter() - started), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('notes', nargs='*', help='Exact note titles; quote names containing spaces')
    parser.add_argument('--output', type=Path, help='Choose the PDF filename and location for one note')
    parser.add_argument('--output-dir', type=Path, default=HERE / 'Exports',
                        help='Folder for exported PDFs (default: Exports beside the script)')
    parser.add_argument('--overwrite', action='store_true',
                        help='Allow replacing an existing output PDF; never changes the source note')
    parser.add_argument('--note-id', help='Export one note by ID from --list. No title needed; an optional title must match.')
    parser.add_argument('--list', dest='list_notes', action='store_true',
                        help='Show active note IDs, folders, created/updated dates, and titles; newest edits first; optionally filter by exact title')
    args = parser.parse_args()
    if args.note_id is not None and not args.note_id.strip():
        parser.error('--note-id requires a nonempty ID from --list')
    if args.list_notes:
        if args.output or args.note_id or args.overwrite:
            parser.error('--list cannot be combined with --output, --note-id, or --overwrite')
        try:
            print_note_list(args.notes)
        except (OSError, ValueError, sqlite3.Error) as error:
            print('ERROR: %s' % error, file=sys.stderr)
            print('If macOS blocked Notes access, grant Full Disk Access to the app running this command, then quit and reopen that app.', file=sys.stderr)
            return 1
        return 0
    titles = args.notes or [None if args.note_id else input('Apple Notes title: ').strip()]
    if args.note_id and len(titles) != 1:
        parser.error('--note-id accepts at most one title')
    if args.output and len(titles) != 1:
        parser.error('--output requires exactly one note')

    def destination_for(title):
        if args.output:
            return args.output.expanduser().resolve()
        if title is not None:
            return _default_destination(title, args.output_dir)
        return None

    destinations = [destination_for(title) for title in titles]
    owners = {}
    import unicodedata
    for title, destination in zip(titles, destinations):
        if destination is None:
            continue
        key = unicodedata.normalize('NFC', str(destination)).casefold()
        if key in owners:
            parser.error('Titles %r and %r would both export to %s; export them separately with different --output paths'
                         % (owners[key], title, destination))
        owners[key] = title
    errors = 0
    for title, destination in zip(titles, destinations):
        try:
            export(title, destination, args.overwrite, args.note_id, output_dir=args.output_dir)
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError, RecursionError) as error:
            errors += 1
            print('ERROR: %s' % error, file=sys.stderr)
            if isinstance(error, sqlite3.Error) or (isinstance(error, OSError) and error.errno == 1):
                print('If macOS blocked Notes access, grant Full Disk Access to the host app (usually Terminal, or the app that launched this command), fully quit it, and reopen it.', file=sys.stderr)
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
