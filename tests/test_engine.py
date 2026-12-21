import csv
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'plugin'))
import engine as e  # noqa: E402

SCHEMA = '''
CREATE TABLE books(id INTEGER PRIMARY KEY, uuid, title, path, has_cover, last_modified, series_index, pubdate);
CREATE TABLE authors(id INTEGER PRIMARY KEY, name); CREATE TABLE books_authors_link(id INTEGER PRIMARY KEY, book, author);
CREATE TABLE tags(id INTEGER PRIMARY KEY, name); CREATE TABLE books_tags_link(id INTEGER PRIMARY KEY, book, tag);
CREATE TABLE series(id INTEGER PRIMARY KEY, name); CREATE TABLE books_series_link(id INTEGER PRIMARY KEY, book, series);
CREATE TABLE publishers(id INTEGER PRIMARY KEY, name); CREATE TABLE books_publishers_link(id INTEGER PRIMARY KEY, book, publisher);
CREATE TABLE ratings(id INTEGER PRIMARY KEY, rating); CREATE TABLE books_ratings_link(id INTEGER PRIMARY KEY, book, rating);
CREATE TABLE languages(id INTEGER PRIMARY KEY, lang_code); CREATE TABLE books_languages_link(id INTEGER PRIMARY KEY, book, lang_code);
CREATE TABLE comments(id INTEGER PRIMARY KEY, book, text); CREATE TABLE identifiers(id INTEGER PRIMARY KEY, book, type, val);
CREATE TABLE data(id INTEGER PRIMARY KEY, book, format, name);
CREATE TABLE custom_columns(id INTEGER PRIMARY KEY, label, name, datatype, normalized, mark_for_delete);
CREATE TABLE custom_column_1(id INTEGER PRIMARY KEY, book, value);
INSERT INTO custom_columns VALUES (1,'read','Read','bool',0,0);
'''


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def library(self, name, books):
        root = os.path.join(self.root, name)
        os.mkdir(root)
        c = sqlite3.connect(os.path.join(root, 'metadata.db'))
        c.executescript(SCHEMA)
        for n, b in enumerate(books, 1):
            path = b.get('path', f'Author/Book ({n})')
            folder = os.path.join(root, path)
            os.makedirs(folder)
            c.execute('INSERT INTO books VALUES (?,?,?,?,?,?,1.0,?)', (
                n, b.get('uuid', f'{name}-{n}'), b['title'], path, bool(b.get('cover')),
                b.get('modified', '2026-01-01 00:00:00+00:00'), b.get('pubdate', '0101-01-01')))
            for a in b.get('authors', ['Jane Doe']):
                aid = c.execute('INSERT INTO authors(name) VALUES (?)', (a,)).lastrowid
                c.execute('INSERT INTO books_authors_link(book,author) VALUES (?,?)', (n, aid))
            for k, v in b.get('ids', {}).items():
                c.execute('INSERT INTO identifiers(book,type,val) VALUES (?,?,?)', (n, k, v))
            for f in b.get('formats', ['EPUB']):
                c.execute('INSERT INTO data(book,format,name) VALUES (?,?,?)', (n, f, 'file'))
                if f not in b.get('lost', []):
                    open(os.path.join(folder, 'file.' + f.lower()), 'w').close()
            if b.get('cover'):
                with open(os.path.join(folder, 'cover.jpg'), 'wb') as fh:
                    fh.write(b'x' * b['cover'])
            if 'read' in b:
                c.execute('INSERT INTO custom_column_1(book,value) VALUES (?,?)', (n, b['read']))
        c.commit()
        c.close()
        return root

    def report(self, a, b, **kw):
        libs = [e.load_library(n, self.library(n, x)) for n, x in (('Mac', a), ('Pi', b))]
        return e.compare(*libs, **kw)

    def groups(self, a, b, **kw):
        return {g: rows for g, rows in self.report(a, b, **kw).by_group().items() if rows}


class Matching(Case):
    def same(self, x, y):
        return not {e.ONLY_A, e.ONLY_B} & set(self.groups([x], [y]))

    def test_same_uuid_even_when_retitled(self):
        self.assertTrue(self.same({'title': 'Foo', 'uuid': 'u'}, {'title': 'Bar', 'uuid': 'u'}))

    def test_isbn10_equals_isbn13(self):
        self.assertTrue(self.same({'title': 'Neuromancer', 'ids': {'isbn': '0441569595'}, 'authors': ['X Y']},
                                  {'title': 'Neuromancer Deluxe', 'ids': {'isbn': '978-0-441-56959-5'}, 'authors': ['Zed']}))

    def test_wrong_isbn_does_not_join_unrelated_books(self):
        self.assertFalse(self.same({'title': 'Walden', 'ids': {'isbn': '1'}}, {'title': 'Odyssey', 'ids': {'isbn': '1'}}))

    def test_case_accents_and_author_order(self):
        self.assertTrue(self.same({'title': 'The Café', 'authors': ['José Silva']},
                                  {'title': 'cafe', 'authors': ['Silva| Jose']}))

    def test_same_title_different_author(self):
        self.assertFalse(self.same({'title': 'A Guide for the Perplexed', 'authors': ['Dara Horn']},
                                   {'title': 'A Guide for the Perplexed', 'authors': ['Moses Maimonides']}))

    def test_volumes_are_different_books(self):
        self.assertFalse(self.same({'title': 'Sandman: Volume 1'}, {'title': 'Sandman: Volume 2'}))

    def test_different_subtitles_are_different_books(self):
        self.assertFalse(self.same({'title': 'Dune: Messiah'}, {'title': 'Dune: House Atreides'}))

    def test_missing_subtitle_is_flagged_for_review(self):
        self.assertIn(e.REVIEW, self.groups([{'title': 'Israel: A Simple Guide'}], [{'title': 'Israel'}]))

    def test_second_copy_is_not_reported_as_missing(self):
        g = self.groups([{'title': 'Valis'}, {'title': 'Valis'}], [{'title': 'Valis'}])
        self.assertEqual(set(g), {e.EXTRA})


class Differences(Case):
    def test_identical_libraries_have_no_findings(self):
        book = {'title': 'Valis', 'cover': 9, 'read': 1, 'pubdate': '2001-01-01'}
        self.assertEqual(self.groups([book], [book]), {})

    def test_formats(self):
        g = self.groups([{'title': 'Valis', 'formats': ['EPUB', 'KFX']}], [{'title': 'Valis', 'formats': ['EPUB', 'PDF']}])
        self.assertEqual((g[e.FORMATS][0].a, g[e.FORMATS][0].b), ('KFX', 'PDF'))

    def test_original_backups_ignored_unless_asked(self):
        a, b = [{'title': 'Valis', 'formats': ['EPUB', 'ORIGINAL_EPUB']}], [{'title': 'Valis'}]
        self.assertEqual(self.groups(a, b), {})

    def test_original_backups_included_when_asked(self):
        a, b = [{'title': 'Valis', 'formats': ['EPUB', 'ORIGINAL_EPUB']}], [{'title': 'Valis'}]
        self.assertIn(e.FORMATS, self.groups(a, b, originals=True))

    def test_file_listed_but_gone(self):
        g = self.groups([{'title': 'Valis'}], [{'title': 'Valis', 'lost': ['EPUB']}])
        self.assertEqual(set(g), {e.FILES, e.FORMATS})
        self.assertEqual(g[e.FORMATS][0].a, 'EPUB')

    def test_renamed_folder_is_suggested(self):
        root = self.library('Pi', [{'title': 'Valis', 'path': 'Author/Old name (1)'}])
        os.rename(os.path.join(root, 'Author/Old name (1)'), os.path.join(root, 'Author/New name (1)'))
        mac = e.load_library('Mac', self.library('Mac', [{'title': 'Valis'}]))
        rows = e.compare(mac, e.load_library('Pi', root)).by_group()[e.FILES]
        self.assertIn('New name (1)', rows[0].b)

    def test_metadata_custom_column_and_newer_side(self):
        g = self.groups([{'title': 'Valis', 'read': 1, 'modified': '2026-05-01 10:00:00.1+00:00'}],
                        [{'title': 'Valis', 'read': 0, 'modified': '2026-05-01T09:00:00'}])
        row = g[e.METADATA][0]
        self.assertIn('Read (#read): Yes', row.a)
        self.assertIn('Edited more recently', row.a)
        self.assertNotIn('Edited more recently', row.b)

    def test_date_one_day_apart_is_the_same(self):
        self.assertEqual(self.groups([{'title': 'V', 'pubdate': '2020-01-01'}], [{'title': 'V', 'pubdate': '2019-12-31'}]), {})

    def test_internal_ids_ignored(self):
        self.assertEqual(self.groups([{'title': 'V', 'ids': {'bookid': 'x'}}], [{'title': 'V'}]), {})

    def test_covers(self):
        g = self.groups([{'title': 'V', 'cover': 5000}], [{'title': 'V'}])
        self.assertEqual((g[e.COVERS][0].a, g[e.COVERS][0].b), ('5 KB', 'No cover'))


class Safety(Case):
    def test_libraries_are_untouched(self):
        def state(root):
            out = {}
            for d, _, files in os.walk(root):
                for f in files:
                    p = os.path.join(d, f)
                    with open(p, 'rb') as fh:
                        out[p] = (os.stat(p).st_mtime_ns, hashlib.sha256(fh.read()).hexdigest())
            return out
        roots = [self.library(n, [{'title': 'Valis', 'cover': 5}]) for n in ('Mac', 'Pi')]
        before = [state(r) for r in roots]
        e.compare(*[e.load_library('x', r) for r in roots])
        self.assertEqual(before, [state(r) for r in roots])

    def test_missing_library(self):
        with self.assertRaisesRegex(e.CompareError, 'No Calibre library'):
            e.load_library('Pi', os.path.join(self.root, 'nope'))

    def test_damaged_database(self):
        with open(os.path.join(self.root, 'metadata.db'), 'w') as f:
            f.write('not a database' * 100)
        with self.assertRaises(e.CompareError):
            e.load_library('Pi', self.root)

    def test_lost_connection_is_not_reported_as_missing_books(self):
        a, b = (e.load_library(n, self.library(n, [{'title': 'V'}])) for n in ('Mac', 'Pi'))
        os.rename(b.path, b.path + '-gone')
        with self.assertRaisesRegex(e.CompareError, 'Lost the connection'):
            e.compare(a, b)

    def test_cancel(self):
        libs = [e.load_library(n, self.library(n, [{'title': 'V'}])) for n in ('Mac', 'Pi')]
        with self.assertRaises(e.Cancelled):
            e.compare(*libs, cancelled=lambda: True)

    def test_csv(self):
        report = self.report([{'title': '=1+1'}], [{'title': 'Valis'}])
        path = os.path.join(self.root, 'r.csv')
        e.write_csv(report, path)
        with open(path, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ['Check', 'Title', 'Authors', 'Mac', 'Pi'])
        self.assertEqual(rows[1][:2], ['Only on Mac', "'=1+1"])


if __name__ == '__main__':
    unittest.main()
