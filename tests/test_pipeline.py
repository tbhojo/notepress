# SPDX-License-Identifier: MIT
"""Pipeline regression checks for snapshots, corrupt data, and CLI destinations."""
import contextlib
import gzip
import importlib.util
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / 'export_notes.py'
spec = importlib.util.spec_from_file_location('notes_pdf_export_pipeline', MODULE)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'data.sqlite3'
        with sqlite3.connect(self.source) as connection:
            connection.execute('CREATE TABLE Reference (Id BLOB, Data BLOB)')
            connection.execute('INSERT INTO Reference VALUES (?,?)', (b'root', b'payload'))
        self.wal = Path(str(self.source) + '-wal')
        self.wal.write_bytes(b'old wal contents')
        self.destination = self.root / 'snapshot.sqlite3'

    def test_vanished_wal_is_retried_without_a_stale_sidecar(self):
        real_copy = exporter.shutil.copyfile
        deleted = []

        def copy_then_delete(src, dst):
            real_copy(src, dst)
            if Path(src) == self.source and not deleted:
                deleted.append(True)
                self.wal.unlink()

        with patch.object(exporter.shutil, 'copyfile', side_effect=copy_then_delete):
            exporter.snapshot(self.source, self.destination)

        self.assertEqual(self.destination.read_bytes(), self.source.read_bytes())
        self.assertFalse(Path(str(self.destination) + '-wal').exists())
        self.assertFalse(self.wal.exists())

    def test_replaced_wal_is_copied_from_the_stable_retry(self):
        real_copy = exporter.shutil.copyfile
        replacements = []

        def copy_then_replace(src, dst):
            real_copy(src, dst)
            if Path(src) == self.wal and not replacements:
                replacements.append(True)
                self.wal.write_bytes(b'new wal contents that are longer')

        with patch.object(exporter.shutil, 'copyfile', side_effect=copy_then_replace):
            exporter.snapshot(self.source, self.destination)

        self.assertEqual(Path(str(self.destination) + '-wal').read_bytes(),
                         b'new wal contents that are longer')

    def test_permission_errors_are_not_retried_as_disappearing_files(self):
        with patch.object(exporter.shutil, 'copyfile', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                exporter.snapshot(self.source, self.destination)

    def test_constantly_changing_sidecar_is_reported(self):
        real_copy = exporter.shutil.copyfile
        counter = iter(range(100))

        def copy_then_change(src, dst):
            real_copy(src, dst)
            if Path(src) == self.wal:
                self.wal.write_bytes(b'changed %d' % next(counter))

        with patch.object(exporter.shutil, 'copyfile', side_effect=copy_then_change):
            with self.assertRaisesRegex(RuntimeError, 'changed during the snapshot'):
                exporter.snapshot(self.source, self.destination)


class CorruptNoteDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = sqlite3.connect(str(self.root / 'NoteStore.sqlite'))
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE ZICCLOUDSYNCINGOBJECT (
                Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER TEXT, ZTITLE1 TEXT, ZTITLE2 TEXT,
                ZCREATIONDATE3 REAL, ZMODIFICATIONDATE1 REAL,
                ZMARKEDFORDELETION INTEGER DEFAULT 0, ZFOLDER INTEGER,
                ZFOLDERTYPE INTEGER DEFAULT 0, ZNOTE INTEGER,
                ZTYPEUTI TEXT, ZACCOUNT1 INTEGER);
            CREATE TABLE ZICNOTEDATA (ZNOTE INTEGER, ZDATA BLOB);
            INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK,ZIDENTIFIER) VALUES (1,'account');
            INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK,ZIDENTIFIER,ZTITLE2)
                VALUES (2,'folder','Study');
            INSERT INTO ZICCLOUDSYNCINGOBJECT
                (Z_PK,ZIDENTIFIER,ZTITLE1,ZFOLDER,ZCREATIONDATE3,ZMODIFICATIONDATE1)
                VALUES (3,'example-note','Example',2,100000,100000);
            INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK,ZIDENTIFIER,ZNOTE,ZTYPEUTI,ZACCOUNT1)
                VALUES (4,'example-drawing',3,'com.apple.paper',1);
            INSERT INTO ZICNOTEDATA VALUES (3, X'00');
        ''')
        self.db.commit()
        self.drawing = (self.root / 'Accounts/account/Paper/Bundles'
                        / 'example-drawing.bundle/Database/data.sqlite3')
        self.drawing.parent.mkdir(parents=True)
        self.drawing.touch()
        self.patcher = patch.object(exporter, 'NOTES', self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_corrupt_gzip_payloads_are_goal_specific_value_errors(self):
        valid = gzip.compress(b'\x12\x08\x1a\x06\x12\x04\xef\xbf\xbc')
        corrupt_payload = bytearray(valid)
        corrupt_payload[10] ^= 0xff
        cases = {
            'bad header': b'not gzip data',
            'truncated': valid[:-4],
            'broken deflate stream': bytes(corrupt_payload),
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.db.execute('UPDATE ZICNOTEDATA SET ZDATA=? WHERE ZNOTE=3', (data,))
                self.db.commit()
                with self.assertRaisesRegex(ValueError, 'corrupt'):
                    exporter.locate_note('Example')


class DestinationTests(unittest.TestCase):
    def test_dot_titles_do_not_become_hidden_pdfs(self):
        for title in ('.', '..', '...'):
            with self.subTest(title), tempfile.TemporaryDirectory() as temp, \
                    patch.object(exporter, 'export') as export, \
                    patch('sys.argv', ['export_notes.py', '--output-dir', temp, title]):
                self.assertEqual(exporter.main(), 0)
                destination = export.call_args.args[1]
                self.assertEqual(destination.name, 'Untitled.pdf')

    def test_batch_paths_are_distinct_and_overwrite_is_forwarded(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(exporter, 'export') as export, \
                patch('sys.argv', ['export_notes.py', '--output-dir', temp,
                                   '--overwrite', 'One', 'Two/Three', '.']):
            self.assertEqual(exporter.main(), 0)
            calls = export.call_args_list
            self.assertEqual([call.args[0] for call in calls], ['One', 'Two/Three', '.'])
            self.assertEqual([call.args[1].name for call in calls],
                             ['One.pdf', 'Two_Three.pdf', 'Untitled.pdf'])
            self.assertTrue(all(call.args[2] for call in calls))

    def test_colliding_batch_destinations_are_rejected_before_export(self):
        for titles in (['A/B', 'A:B'], ['Same', 'Same'], ['Note', 'note'],
                       ['Caf\u00e9', 'Cafe\u0301']):
            with self.subTest(titles), tempfile.TemporaryDirectory() as temp, \
                    patch.object(exporter, 'export') as export, \
                    patch('sys.argv', ['export_notes.py', '--output-dir', temp,
                                       '--overwrite', *titles]), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as raised:
                    exporter.main()
                self.assertEqual(raised.exception.code, 2)
                export.assert_not_called()
                self.assertIn('different --output paths', errors.getvalue())

    def test_overwrite_allows_an_existing_destination_to_be_processed(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / 'existing.pdf'
            destination.write_bytes(b'old output')
            with patch.object(exporter, 'locate_note', side_effect=RuntimeError('lookup reached')):
                with self.assertRaisesRegex(RuntimeError, 'lookup reached'):
                    exporter.export('Example', destination, True)


class RendererInvalidationTests(unittest.TestCase):
    def test_o2_build_reuses_stamp_until_an_input_changes(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(exporter, 'HERE', Path(temp)):
            root = Path(temp)
            source = root / 'renderer.mm'
            source.write_text('source')
            (root / 'Info.plist').write_text('plist')
            commands = []

            def fake_run(command, check):
                commands.append(command)
                Path(command[-1]).write_bytes(b'binary')

            with patch.object(exporter.subprocess, 'run', side_effect=fake_run):
                exporter.renderer()
                exporter.renderer()
                self.assertEqual(len(commands), 1)
                self.assertIn('-O2', commands[0])
                future = time.time() + 60
                os.utime(source, (future, future))
                exporter.renderer()
                self.assertEqual(len(commands), 2)


class SharedSnapshotConnectionTests(unittest.TestCase):
    def test_provided_connection_is_not_closed_by_the_constructor(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / 'drawing.sqlite3'
            connection = sqlite3.connect(str(database))
            connection.execute('CREATE TABLE Reference (Id BLOB, Data BLOB)')
            connection.commit()
            with self.assertRaisesRegex(ValueError, 'no root record'):
                exporter.PaperDrawing(database, connection=connection)
            self.assertEqual(connection.execute('SELECT 1').fetchone(), (1,))
            connection.close()


if __name__ == '__main__':
    unittest.main()
