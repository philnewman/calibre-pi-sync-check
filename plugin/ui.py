__license__ = 'GPL v3'

import os
import traceback

from calibre.gui2 import error_dialog, info_dialog
from calibre.gui2.actions import InterfaceAction
from calibre.utils.config import JSONConfig
from qt.core import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QThread, QTreeWidget, QTreeWidgetItem, Qt, QVBoxLayout, pyqtSignal)

from calibre_plugins.pi_sync_check import engine

prefs = JSONConfig('plugins/Pi Sync Check')
prefs.defaults['name_a'] = 'Mac'
prefs.defaults['path_a'] = ''
prefs.defaults['name_b'] = 'Pi'
prefs.defaults['path_b'] = ''
prefs.defaults['originals'] = False
prefs.defaults['geometry'] = None

ROLE = Qt.ItemDataRole.UserRole


class Worker(QThread):
    progress = pyqtSignal(int, int)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str, str)

    def __init__(self, sides, originals, parent):
        super().__init__(parent)
        self.sides, self.originals = sides, originals
        self.stop = False

    def run(self):
        try:
            a, b = (engine.load_library(name, path) for name, path in self.sides)
            report = engine.compare(a, b, self.originals, self.progress.emit, lambda: self.stop)
        except engine.Cancelled:
            return
        except engine.CompareError as e:
            self.failed.emit(str(e), '')
        except Exception as e:
            self.failed.emit(f'The comparison stopped unexpectedly: {e}', traceback.format_exc())
        else:
            self.succeeded.emit(report)


class CompareDialog(QDialog):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.report = self.worker = None
        self.setWindowTitle('Pi Sync Check')
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        layout = QVBoxLayout(self)

        grid = QGridLayout()
        self.sides = []
        for row, key in enumerate(('a', 'b')):
            name, path = QLineEdit(prefs[f'name_{key}']), QLineEdit(prefs[f'path_{key}'])
            name.setMaximumWidth(110)
            name.setAccessibleName(f'Name of library {row + 1}')
            path.setAccessibleName(f'Folder of library {row + 1}')
            path.setPlaceholderText('Folder that contains metadata.db')
            browse = QPushButton('Choose\u2026')
            browse.setAutoDefault(False)
            browse.clicked.connect(lambda _=False, p=path: self.choose(p))
            for col, w in enumerate((QLabel(f'Library {row + 1}:'), name, path, browse)):
                grid.addWidget(w, row, col)
            self.sides.append((name, path))
        layout.addLayout(grid)

        bar = QHBoxLayout()
        self.originals = QCheckBox('Include ORIGINAL_ backup formats')
        self.originals.setChecked(prefs['originals'])
        self.compare_button = QPushButton('Compare')
        self.compare_button.setDefault(True)
        self.compare_button.clicked.connect(self.start)
        bar.addWidget(self.originals)
        bar.addStretch()
        bar.addWidget(self.compare_button)
        layout.addLayout(bar)

        self.status = QLabel('Read-only: nothing in either library is changed.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText('Filter results by title, author or detail')
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.apply_filter)
        layout.addWidget(self.filter)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.itemSelectionChanged.connect(self.update_buttons)
        self.tree.itemDoubleClicked.connect(lambda item, _col: self.show_book())
        layout.addWidget(self.tree, 1)

        bottom = QHBoxLayout()
        self.show_button = QPushButton('Show in Calibre')
        self.show_button.clicked.connect(self.show_book)
        self.save_button = QPushButton('Save as CSV\u2026')
        self.save_button.clicked.connect(self.save)
        close = QPushButton('Close')
        close.clicked.connect(self.reject)
        for b in (self.show_button, self.save_button, close):
            b.setAutoDefault(False)
        bottom.addWidget(self.show_button)
        bottom.addWidget(self.save_button)
        bottom.addStretch()
        bottom.addWidget(close)
        layout.addLayout(bottom)

        self.set_headers('Library 1', 'Library 2')
        self.update_buttons()
        self.resize(1050, 700)
        if prefs['geometry']:
            self.restoreGeometry(bytearray(prefs['geometry']))

    def set_headers(self, a, b):
        self.tree.setHeaderLabels(['Book', 'Author', a, b])
        for col, width in enumerate((330, 160, 260, 260)):
            self.tree.setColumnWidth(col, width)

    def choose(self, field):
        path = QFileDialog.getExistingDirectory(self, 'Choose a Calibre library folder', field.text())
        if path:
            field.setText(path)

    def start(self):
        sides = [(n.text().strip() or f'Library {i}', os.path.expanduser(p.text().strip()))
                 for i, (n, p) in enumerate(self.sides, 1)]
        if not all(path for _, path in sides):
            error_dialog(self, 'Choose two libraries', 'Choose a folder for both libraries first.', show=True)
            return
        if os.path.realpath(sides[0][1]) == os.path.realpath(sides[1][1]):
            error_dialog(self, 'Same library twice', 'Both rows point to the same folder.', show=True)
            return
        if sides[0][0] == sides[1][0]:
            error_dialog(self, 'Same name twice', 'Give the two libraries different names.', show=True)
            return
        for key, (name, path) in zip('ab', sides):
            prefs[f'name_{key}'], prefs[f'path_{key}'] = name, path
        prefs['originals'] = self.originals.isChecked()

        self.report = None
        self.tree.clear()
        self.set_headers(*(name for name, _ in sides))
        self.update_buttons()
        self.compare_button.setEnabled(False)
        self.status.setText('Reading both libraries\u2026')
        self.progress.setRange(0, 0)
        self.progress.show()
        self.worker = Worker(sides, prefs['originals'], self)
        self.worker.progress.connect(self.on_progress)
        self.worker.succeeded.connect(self.on_success)
        self.worker.failed.connect(self.on_failure)
        self.worker.start()

    def on_progress(self, done, total):
        self.status.setText('Checking book files\u2026')
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def finish(self):
        self.progress.hide()
        self.compare_button.setEnabled(True)

    def on_failure(self, message, details):
        self.finish()
        self.status.setText('The comparison did not finish.')
        error_dialog(self, 'Could not compare the libraries', message, det_msg=details, show=True)

    def on_success(self, report):
        self.finish()
        self.report = report
        for group, rows in report.by_group().items():
            if not rows:
                continue
            top = QTreeWidgetItem([f'{report.group_title(group)} ({len(rows)})'])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            self.tree.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)
            for f in rows:
                item = QTreeWidgetItem(top, [f.title, f.authors, f.a, f.b])
                item.setData(0, ROLE, f)
                for col in range(4):
                    item.setTextAlignment(col, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
                    item.setToolTip(col, item.text(col))
        a, b = report.a, report.b
        text = (f'{a.name}: {len(a.books)} books. {b.name}: {len(b.books)} books. '
                f'{report.matched} are on both. ')
        text += 'Open a group to see its books.' if report.findings else 'No differences found.'
        if report.unreadable:
            text += f'\n{len(report.unreadable)} book folders could not be read, so their files were not checked: '
            text += '; '.join(report.unreadable[:3])
        self.status.setText(text)
        self.apply_filter()
        self.update_buttons()

    def apply_filter(self):
        words = self.filter.text().lower().split()
        for i in range(self.tree.topLevelItemCount()):
            top, shown = self.tree.topLevelItem(i), 0
            for j in range(top.childCount()):
                item = top.child(j)
                text = ' '.join(item.text(c) for c in range(4)).lower()
                hide = not all(w in text for w in words)
                item.setHidden(hide)
                shown += not hide
            top.setHidden(not shown)
            top.setExpanded(bool(words))

    def selected_book_id(self):
        """The selected book's id, if it is in the library that is open in Calibre."""
        items = self.tree.selectedItems()
        finding = items[0].data(0, ROLE) if items else None
        if finding is None or self.report is None:
            return None
        current = os.path.realpath(self.gui.current_db.new_api.backend.library_path)
        for lib, book_id in ((self.report.a, finding.a_id), (self.report.b, finding.b_id)):
            if book_id is not None and os.path.realpath(lib.path) == current:
                return book_id
        return None

    def update_buttons(self):
        book_id = self.selected_book_id()
        self.show_button.setEnabled(book_id is not None)
        self.show_button.setToolTip(
            '' if book_id is not None else 'Select a book that is in the library open in Calibre')
        self.save_button.setEnabled(bool(self.report and self.report.findings))

    def show_book(self):
        book_id = self.selected_book_id()
        if book_id is None:
            return
        if not self.gui.current_db.new_api.has_id(book_id):
            info_dialog(self, 'Book not found', 'That book is no longer in this library. Compare again.', show=True)
            return
        view = self.gui.library_view
        view.select_rows([book_id])
        if book_id not in view.get_selected_ids():
            self.gui.search.clear()  # the book was hidden by the current search
            view.select_rows([book_id])

    def save(self):
        path, _ = QFileDialog.getSaveFileName(
            self, 'Save results', os.path.expanduser('~/Desktop/pi-sync-check.csv'), 'CSV files (*.csv)')
        if path:
            try:
                engine.write_csv(self.report, path)
            except OSError as e:
                error_dialog(self, 'Could not save', str(e), show=True)

    def done(self, result):
        if self.worker is not None and self.worker.isRunning():
            self.worker.stop = True
            for signal in (self.worker.progress, self.worker.succeeded, self.worker.failed):
                signal.disconnect()
            self.worker.wait()
            self.finish()
            self.status.setText('Comparison cancelled.')
        prefs['geometry'] = bytearray(self.saveGeometry())
        super().done(result)


class PiSyncCheckAction(InterfaceAction):
    name = 'Pi Sync Check'
    action_spec = ('Pi Sync Check', 'sync.png', 'Compare two copies of your library', None)
    dialog = None

    def genesis(self):
        self.qaction.triggered.connect(self.show_dialog)

    def show_dialog(self):
        if self.dialog is None:
            self.dialog = CompareDialog(self.gui)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
