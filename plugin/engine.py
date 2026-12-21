"""Compare two Calibre libraries without changing either one.

Standard library only: nothing here imports Calibre or Qt, so it can be tested on its own.
"""
import csv
import os
import re
import shutil
import sqlite3
import tempfile
import time
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import unescape

ONLY_A, ONLY_B = 'only_a', 'only_b'
EXTRA, FORMATS, FILES = 'extra', 'formats', 'files'
METADATA, COVERS, REVIEW = 'metadata', 'covers', 'review'
GROUPS = (ONLY_A, ONLY_B, EXTRA, FORMATS, FILES, METADATA, COVERS, REVIEW)

# Internal file IDs that some imports save as identifiers. They say nothing about the book.
JUNK_ID = re.compile(r'(bookid|pub-?id|uuid|calibre|e?\d+)$')
STRONG_IDS = ('isbn', 'amazon', 'mobi-asin', 'goodreads', 'google')


class CompareError(Exception):
    """A problem to show the user as it is."""


class Cancelled(Exception):
    pass


@dataclass
class Book:
    id: int
    uuid: str
    title: str
    path: str
    has_cover: bool
    modified: str
    authors: list = field(default_factory=list)
    formats: dict = field(default_factory=dict)   # 'EPUB' -> file name
    identifiers: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)    # what is compared as metadata
    missing_files: list = field(default_factory=list)
    moved_to: str = ''
    cover_size: int = None
    unreadable: str = ''

    @property
    def author_text(self):
        return ' & '.join(self.authors) or 'Unknown'


@dataclass
class Library:
    name: str
    path: str
    books: list
    columns: set = field(default_factory=set)


@dataclass
class Finding:
    group: str
    title: str
    authors: str
    a: str
    b: str
    a_id: int = None
    b_id: int = None


@dataclass
class Report:
    a: Library
    b: Library
    matched: int
    findings: list
    unreadable: list

    def by_group(self):
        out = {g: [] for g in GROUPS}
        for f in self.findings:
            out[f.group].append(f)
        for rows in out.values():
            rows.sort(key=lambda f: (fold(f.title), f.authors))
        return out

    def group_title(self, group):
        a, b = self.a.name, self.b.name
        return {
            ONLY_A: f'Only on {a}',
            ONLY_B: f'Only on {b}',
            EXTRA: 'Extra copies',
            FORMATS: 'Formats on one side only',
            FILES: 'Book files missing from disk',
            METADATA: 'Metadata differs',
            COVERS: 'Covers differ',
            REVIEW: 'Matched by similar title: please check',
        }[group]


# ---------------------------------------------------------------- reading

def snapshot(library_path, dest):
    """Copy metadata.db so the original is never opened, let alone locked."""
    src = os.path.join(library_path, 'metadata.db')
    if not os.path.isfile(src):
        hint = ' Is the network drive connected?' if library_path.startswith('/Volumes/') else ''
        raise CompareError(f'No Calibre library found at {library_path}.{hint}')
    target = os.path.join(dest, 'metadata.db')
    problem = ''
    for attempt in range(3):
        if attempt:
            time.sleep(1)
        try:
            before = os.stat(src)
            for suffix in ('', '-journal', '-wal'):
                if os.path.exists(target + suffix):
                    os.remove(target + suffix)
                if os.path.exists(src + suffix):
                    shutil.copyfile(src + suffix, target + suffix)
            after = os.stat(src)
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                problem = 'it kept changing while being read'
                continue
            conn = sqlite3.connect(target)
            try:
                ok = conn.execute('PRAGMA quick_check').fetchone()[0]
            finally:
                conn.close()
            if ok == 'ok':
                return target
            problem = ok
        except (OSError, sqlite3.DatabaseError) as e:
            problem = str(e)
    raise CompareError(f'Could not read the library database at {library_path}: {problem}')


def _day(value):
    value = (value or '')[:10]
    return '' if value < '0102' else value  # Calibre stores "no date" as year 101


def _grouped(conn, sql):
    out = defaultdict(list)
    for book, value in conn.execute(sql):
        out[book].append(value)
    return out


def _custom_columns(conn):
    """Yield (label, name, {book: text}) for stored custom columns."""
    rows = conn.execute(
        'SELECT id, label, name, datatype, normalized FROM custom_columns WHERE mark_for_delete=0').fetchall()
    for num, label, name, datatype, normalized in rows:
        if datatype == 'composite':
            continue  # calculated from other fields
        table = f'custom_column_{int(num)}'
        if normalized:
            sql = f'SELECT l.book, v.value FROM books_{table}_link l JOIN {table} v ON v.id=l.value'
        else:
            sql = f'SELECT book, value FROM {table}'

        def text(v):
            if v is None:
                return ''
            if datatype == 'bool':
                return 'Yes' if v else 'No'
            if datatype == 'datetime':
                return _day(v)
            if datatype == 'rating':
                return stars(v)
            if datatype == 'comments':
                return plain(v)
            return str(v)
        values = {b: ', '.join(sorted(t for t in map(text, vs) if t))
                  for b, vs in _grouped(conn, sql).items()}
        yield label, name, values


def stars(value):
    return f'{value / 2:g} stars' if value else ''


def plain(html):
    text = unescape(re.sub(r'<[^>]+>', ' ', html or ''))
    return ' '.join(text.split())


def read_books(db_path):
    conn = sqlite3.connect(db_path)
    try:
        link = 'SELECT l.book, v.name FROM books_{0}_link l JOIN {0} v ON v.id=l.{1} ORDER BY l.id'
        authors = _grouped(conn, link.format('authors', 'author'))
        tags = _grouped(conn, link.format('tags', 'tag'))
        series = _grouped(conn, link.format('series', 'series'))
        publishers = _grouped(conn, link.format('publishers', 'publisher'))
        ratings = _grouped(conn, 'SELECT l.book, r.rating FROM books_ratings_link l JOIN ratings r ON r.id=l.rating')
        languages = _grouped(
            conn, 'SELECT l.book, v.lang_code FROM books_languages_link l JOIN languages v ON v.id=l.lang_code')
        comments = dict(conn.execute('SELECT book, text FROM comments'))
        identifiers, formats = defaultdict(dict), defaultdict(dict)
        for book, kind, val in conn.execute('SELECT book, type, val FROM identifiers'):
            identifiers[book][kind.lower()] = val
        for book, fmt, name in conn.execute('SELECT book, format, name FROM data'):
            formats[book][fmt.upper()] = f'{name}.{fmt.lower()}'
        custom = list(_custom_columns(conn))

        books = []
        for bid, uuid, title, path, cover, modified, index, pubdate in conn.execute(
                'SELECT id, uuid, title, path, has_cover, last_modified, series_index, pubdate FROM books'):
            # Calibre stores a comma inside an author name as "|"
            names = [n.replace('|', ',') for n in authors[bid]]
            in_series = series[bid][0] if series[bid] else ''
            fields = {
                'Title': title,
                'Authors': ' & '.join(names),
                'Series': f'{in_series} [{index:g}]' if in_series else '',
                'Publisher': ', '.join(publishers[bid]),
                'Published': _day(pubdate),
                'Tags': ', '.join(sorted(tags[bid], key=str.lower)),
                'Rating': stars(ratings[bid][0]) if ratings[bid] else '',
                'Languages': ', '.join(sorted(languages[bid])),
                'Identifiers': ', '.join(f'{k}:{v}' for k, v in sorted(identifiers[bid].items())
                                         if not JUNK_ID.match(k)),
                'Description': plain(comments.get(bid)),
            }
            for label, name, values in custom:
                fields[f'{name} (#{label})'] = values.get(bid, '')
            books.append(Book(bid, uuid, title, path, bool(cover), modified or '', names,
                              formats[bid], identifiers[bid], fields))
        return books, {f'{name} (#{label})' for label, name, _ in custom}
    except sqlite3.DatabaseError as e:
        raise CompareError(f'This library database has an unexpected layout: {e}')
    finally:
        conn.close()


def nfc(text):
    return unicodedata.normalize('NFC', text)


def _list_folder(path):
    """{file name: size}. Accented names can be stored two ways, so names are normalised."""
    with os.scandir(path) as entries:
        return {nfc(e.name).lower(): e.stat().st_size for e in entries if not e.name.startswith('._')}


def _find_folder(root, relative):
    """Resolve author/book, tolerating accents stored differently on a network drive."""
    direct = os.path.join(root, *relative.split('/'))
    if os.path.isdir(direct):
        return direct
    current = root
    for part in relative.split('/'):
        hit = next((n for n in os.listdir(current) if nfc(n).lower() == nfc(part).lower()), None)
        if hit is None:
            return None
        current = os.path.join(current, hit)
    return current


def _other_folder(root, book):
    """A renamed folder keeps Calibre's "(id)" ending, so look for that beside the expected one."""
    author, _, expected = book.path.rpartition('/')
    try:
        parent = _find_folder(root, author)
        for name in sorted(os.listdir(parent)) if parent else ():
            if name.endswith(f'({book.id})') and nfc(name).lower() != nfc(expected).lower():
                files = _list_folder(os.path.join(parent, name))
                if any(f.rpartition('.')[2].upper() in book.missing_files for f in files):
                    return name
    except OSError:
        pass
    return ''


def check_files(library, tick, workers=8):
    def check(book):
        try:
            folder = _find_folder(library.path, book.path)
            files = _list_folder(folder) if folder else {}
        except OSError as e:
            book.unreadable = e.strerror or str(e)
            return
        book.missing_files = sorted(f for f, name in book.formats.items() if nfc(name).lower() not in files)
        book.cover_size = files.get('cover.jpg')
        if book.missing_files:
            book.moved_to = _other_folder(library.path, book)

    with ThreadPoolExecutor(workers) as pool:
        try:
            for _ in pool.map(check, library.books):
                tick()
        except Cancelled:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    # A drive that disconnects halfway would otherwise look like missing books.
    if not os.path.isfile(os.path.join(library.path, 'metadata.db')):
        raise CompareError(f'Lost the connection to {library.name} ({library.path}) while checking files.')


def load_library(name, path):
    path = os.path.abspath(os.path.expanduser(path))
    with tempfile.TemporaryDirectory(prefix='pi-sync-check-') as tmp:
        books, columns = read_books(snapshot(path, tmp))
    return Library(name, path, books, columns)


# --------------------------------------------------------------- matching

def fold(text):
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(c for c in text if not unicodedata.combining(c)).lower().replace('&', ' and ')
    text = re.sub(r"['\u2019\u2018`]", '', text)
    text = ' '.join(re.sub(r'[^\w]+|_', ' ', text).split())
    return re.sub(r'^(the|a|an) ', '', text)


def split_title(title):
    """('main title', 'subtitle'), both folded."""
    parts = re.split(r':|_ | - |[(\[]', title, maxsplit=1)
    main = fold(parts[0])
    if not main:
        return fold(title), ''
    return main, fold(parts[1]) if len(parts) > 1 else ''


def isbn13(value):
    s = re.sub(r'[^0-9Xx]', '', value)
    if len(s) == 10:
        s = '978' + s[:9]
        s += str((10 - sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(s)) % 10) % 10)
    return s


def id_keys(book):
    for kind in STRONG_IDS:
        value = (book.identifiers.get(kind) or '').strip()
        if value:
            yield ('amazon', value.upper()) if kind in ('amazon', 'mobi-asin') else (
                kind, isbn13(value) if kind == 'isbn' else value)


class _Key:
    """Precomputed text for matching one book."""

    def __init__(self, book):
        self.book = book
        self.full = fold(book.title)
        self.main, self.sub = split_title(book.title)
        self.ids = set(id_keys(book))
        self.names = {w for n in book.authors for w in fold(n).split() if len(w) > 2} - {'unknown', 'and'}
        self.words = set(self.full.split())
        self.numbers = sorted(re.findall(r'\d+', self.full))


def _authors_fit(x, y):
    if not x.names or not y.names or x.names & y.names:
        return True
    # "Title - Author Name" with the wrong person in the author field
    return x.names <= y.words or y.names <= x.words


def _similar(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def score(x, y):
    """0 for different books; 60+ is certain enough to accept, below that needs a look."""
    if x.book.uuid and x.book.uuid == y.book.uuid:
        return 100
    same_main = x.main == y.main
    if x.ids & y.ids and (same_main or x.words & y.words):
        return 90
    if not _authors_fit(x, y):
        return 0
    named = bool(x.names and y.names)
    if x.full == y.full:
        return 80 if named else 70
    if x.numbers != y.numbers:
        # "Volume 1" and "Volume 2", unless only one side mentions a number at all
        if x.numbers and y.numbers or not same_main:
            return 0
    if same_main:
        if x.sub and y.sub and _similar(x.sub, y.sub) < 0.6:
            return 0
        return 50 if named else 40
    if min(len(x.full), len(y.full)) >= 8 and _similar(x.full, y.full) >= 0.88:
        return 45 if named else 30
    return 0


def match(books_a, books_b):
    """Pair up books. Returns (pairs, extras_a, extras_b, only_a, only_b)."""
    ka, kb = [_Key(b) for b in books_a], [_Key(b) for b in books_b]
    scored = []
    for i, x in enumerate(ka):
        for j, y in enumerate(kb):
            s = score(x, y)
            if s:
                shared = len(set(x.book.formats) & set(y.book.formats))
                scored.append((-s, -_similar(x.full, y.full), -shared, i, j))
    scored.sort()
    pair_a, pair_b, pairs = {}, {}, []
    best_a, best_b = {}, {}
    for neg, _, _, i, j in scored:
        best_a.setdefault(i, j)
        best_b.setdefault(j, i)
        if i not in pair_a and j not in pair_b:
            pair_a[i], pair_b[j] = j, i
            pairs.append((ka[i].book, kb[j].book, -neg))
    extras_a = [(ka[i].book, kb[best_a[i]].book) for i in range(len(ka)) if i not in pair_a and i in best_a]
    extras_b = [(kb[j].book, ka[best_b[j]].book) for j in range(len(kb)) if j not in pair_b and j in best_b]
    only_a = [ka[i].book for i in range(len(ka)) if i not in best_a]
    only_b = [kb[j].book for j in range(len(kb)) if j not in best_b]
    return pairs, extras_a, extras_b, only_a, only_b


# -------------------------------------------------------------- comparing

def _formats(book, originals):
    """Formats that really have a file."""
    return {f for f in book.formats
            if f not in book.missing_files and (originals or not f.startswith('ORIGINAL_'))}


def _listed(formats):
    return ', '.join(sorted(formats)) or 'no formats'


def _short(text, limit=90):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '\u2026'


def _same(name, x, y):
    if x == y or nfc(x) == nfc(y):
        return True
    if name == 'Published' and x and y:
        # The same date can land a day apart depending on the time zone it was saved in.
        try:
            from datetime import date
            return abs((date.fromisoformat(x) - date.fromisoformat(y)).days) <= 1
        except ValueError:
            return False
    return False


def _newer(x, y):
    a, b = (v.modified[:19].replace('T', ' ') for v in (x, y))
    return '' if a == b or not a or not b else ('a' if a > b else 'b')


def compare(a, b, originals=False, progress=None, cancelled=None):
    """a and b are Library objects. progress(done, total) is called as files are checked."""
    total, done = len(a.books) + len(b.books), [0]

    def tick():
        if cancelled and cancelled():
            raise Cancelled()
        done[0] += 1
        if progress:
            progress(done[0], total)

    for lib in (a, b):
        check_files(lib, tick)

    out = []

    def add(group, book, left, right, x=None, y=None):
        out.append(Finding(group, book.title, book.author_text, left, right,
                           x.id if x else None, y.id if y else None))

    pairs, extras_a, extras_b, only_a, only_b = match(a.books, b.books)
    for book in only_a:
        add(ONLY_A, book, _listed(_formats(book, originals)), '', x=book)
    for book in only_b:
        add(ONLY_B, book, '', _listed(_formats(book, originals)), y=book)
    for book, other in extras_a:
        add(EXTRA, book, f'Extra copy ({_listed(_formats(book, originals))})', f'Same as: {other.title}', book, other)
    for book, other in extras_b:
        add(EXTRA, book, f'Same as: {other.title}', f'Extra copy ({_listed(_formats(book, originals))})', other, book)

    skip = (a.columns | b.columns) - (a.columns & b.columns)
    for x, y, certainty in pairs:
        if certainty < 60:
            add(REVIEW, x, f'{x.title} / {x.author_text}', f'{y.title} / {y.author_text}', x, y)
        fx, fy = _formats(x, originals), _formats(y, originals)
        if fx != fy:
            add(FORMATS, x, ', '.join(sorted(fx - fy)), ', '.join(sorted(fy - fx)), x, y)
        newer = _newer(x, y)
        diffs = [n for n in x.fields if n not in skip and not _same(n, x.fields[n], y.fields.get(n, ''))]
        if diffs:
            def side(book, me):
                note = '\nEdited more recently' if newer == me else ''
                return '\n'.join(f'{n}: {_short(book.fields[n]) or "(empty)"}' for n in diffs) + note
            add(METADATA, x, side(x, 'a'), side(y, 'b'), x, y)
        if not x.unreadable and not y.unreadable and x.cover_size != y.cover_size:
            def cover(book):
                return 'No cover' if book.cover_size is None else f'{max(1, round(book.cover_size / 1024))} KB'
            add(COVERS, x, cover(x), cover(y), x, y)

    for lib, is_a in ((a, True), (b, False)):
        for book in lib.books:
            if book.missing_files:
                text = 'Listed, but no file: ' + ', '.join(book.missing_files)
                if book.moved_to:
                    text += f'\nProbably in the folder "{book.moved_to}"'
                add(FILES, book, text if is_a else '', '' if is_a else text,
                    book if is_a else None, None if is_a else book)
    unreadable = [f'{lib.name}: {bk.title} ({bk.unreadable})' for lib in (a, b) for bk in lib.books if bk.unreadable]
    return Report(a, b, len(pairs), out, unreadable)


def write_csv(report, path):
    def safe(v):  # keep spreadsheets from running a title as a formula
        return "'" + v if v[:1] in ('=', '+', '-', '@') else v
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['Check', 'Title', 'Authors', report.a.name, report.b.name])
        for group, rows in report.by_group().items():
            for r in rows:
                w.writerow([report.group_title(group)] + [safe(v) for v in (r.title, r.authors, r.a, r.b)])
