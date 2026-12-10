# SPDX-License-Identifier: MIT
"""Synthetic Paper stroke conversion checks. No personal notes are used."""
import contextlib
import importlib.util
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / 'export_notes.py'
spec = importlib.util.spec_from_file_location('notes_pdf_export_paper', MODULE)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

field = exporter.field
LEAF = b'\x04' + b'0123456789abcdef'


def register(value):
    return field(1, field(2, value))


def raw_record(keys, registers, names):
    body = field(1, bytes(keys))
    body += b''.join(field(2, value) for value in registers)
    return field(1, field(4, body)) + field(6, b''.join(field(2, name.encode()) for name in names))


def record(items):
    return raw_record(range(len(items)), list(items.values()), list(items))


def stroke_properties(include_mask=True, omit=()):
    values = {
        0: register(b'STROKE-ID'),
        2: field(5, 0),
        3: field(1, b'path'),
        9: field(5, 0),
    }
    if include_mask:
        values[4] = field(4, field(6, b'MASK'))
    for key in omit:
        del values[key]
    keys = sorted(values)
    return field(1, bytes(keys)) + b''.join(field(2, values[key]) for key in keys)


def base_rows(properties=None, inherited=b'props', extra=None):
    properties = stroke_properties() if properties is None else properties
    rows = {
        b'\xff': field(1, b'canvas'),
        b'canvas': record({
            'bounds': register(field(4, struct.pack('>4d', 0, 0, 768, 1400))),
            'drawing': register(field(1, b'drawing')),
        }),
        b'drawing': record({'strokes': field(9, LEAF)}),
        LEAF: record({
            'inherited': register(field(1, inherited)),
            'properties': register(field(14, properties)),
        }),
        b'props': record({'ink': register(field(2, b'com.apple.ink.pen'))}),
        b'path': field(1, field(10, field(1, field(2, b'PATH')))),
    }
    if extra:
        rows.update(extra)
    return rows


class PaperStrokeTests(unittest.TestCase):
    def database(self, rows):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        database = Path(temp.name) / 'drawing.sqlite3'
        with sqlite3.connect(database) as connection:
            connection.execute('CREATE TABLE Reference (Id BLOB, Data BLOB)')
            connection.executemany('INSERT INTO Reference VALUES (?,?)', rows.items())
        return database

    def test_stroke_conversion_inherits_transform_and_keeps_mask(self):
        matrix = (1.5, 2.0, 0.0, -1.25, 10.0, 0.125)
        extra = {
            b'base': record({'ink': register(field(2, b'com.apple.ink.pen'))}),
            b'props': record({
                'inherited': register(field(1, b'base')),
                'transform': register(field(4, struct.pack('>6d', *matrix))),
            }),
        }
        database = self.database(base_rows(extra=extra))
        drawing = exporter.PaperDrawing(database)
        output = database.parent / 'classic.drawing'
        stats = drawing.save_classic_drawing(output)
        self.assertEqual(stats, {'strokes': 1, 'masks': 1, 'transforms': 1})

        data = output.read_bytes()
        self.assertTrue(data.startswith(b'wrd\xf0\x01\x00\x08\x00'))
        content = exporter.parse(data[8:])
        inks = [value for number, _, value in content if number == 4]
        self.assertEqual(len(inks), 1)
        self.assertEqual(exporter.first(inks[0], 2), b'com.apple.ink.pen')
        strokes = [value for number, _, value in content if number == 5]
        self.assertEqual(len(strokes), 1)
        stroke = exporter.parse(strokes[0])
        self.assertEqual(exporter.first(strokes[0], 5), b'PATH')
        mask = [value for number, _, value in stroke if number == 6]
        self.assertEqual(mask, [b'MASK'])
        transform = exporter.first(strokes[0], 7)
        wanted = [struct.pack('<f', value) for value in matrix]
        self.assertEqual([value for _, _, value in exporter.parse(transform)], wanted)
        self.assertEqual(exporter.first(exporter.first(strokes[0], 8), 2), b'STROKE-ID')

    def test_inheritance_cycle_is_rejected_before_writing(self):
        extra = {
            b'a': record({'inherited': register(field(1, b'b'))}),
            b'b': record({'inherited': register(field(1, b'a'))}),
        }
        database = self.database(base_rows(inherited=b'a', extra=extra))
        drawing = exporter.PaperDrawing(database)
        output = database.parent / 'cycle.drawing'
        with self.assertRaisesRegex(ValueError, 'cycle'):
            drawing.save_classic_drawing(output)
        self.assertFalse(output.exists())

    def test_invalid_record_index_and_empty_kind_raise_value_errors(self):
        drawing = exporter.PaperDrawing(self.database(base_rows()))
        drawing.rows[b'bad-index'] = raw_record(b'\x05', [register(b'x')], ['only'])
        drawing.rows[b'bad-kind'] = raw_record(b'\x00', [b''], ['empty'])
        drawing.rows[b'bad-collection'] = field(1, b'')
        with self.assertRaisesRegex(ValueError, 'index'):
            drawing.record_fields(b'bad-index')
        with self.assertRaisesRegex(ValueError, 'empty record value'):
            drawing.record_fields(b'bad-kind')
        with self.assertRaisesRegex(ValueError, 'empty stroke collection'):
            drawing.leaf_strokes(b'bad-collection')

    def test_missing_required_stroke_property_is_rejected(self):
        rows = base_rows(properties=stroke_properties(omit=(3,)))
        database = self.database(rows)
        drawing = exporter.PaperDrawing(database)
        output = database.parent / 'missing.drawing'
        with self.assertRaisesRegex(ValueError, 'required stroke propert'):
            drawing.save_classic_drawing(output)

    def test_malformed_trailing_field_is_still_rejected(self):
        data = field(1, b'value') + field(2, b'ok') + b'\x12\x05ab'
        with self.assertRaisesRegex(ValueError, 'Truncated protobuf field'):
            exporter.first(data, 1)

    def test_caller_connection_is_reused(self):
        database = self.database(base_rows())
        with contextlib.closing(sqlite3.connect(str(database))) as connection:
            drawing = exporter.PaperDrawing(Path('unused'), connection=connection)
            self.assertEqual(drawing.width, 768)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM Reference').fetchone()[0],
                             len(drawing.rows))


if __name__ == '__main__':
    unittest.main()
