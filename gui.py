"""Main window (PySide6 / Qt): order table, auto-print switch, preview.

Files from the same client arriving close together form one order (see
core/order.py). The table shows one row per order; the viewer on the right
shows every file of the selected order, each with a Remove/Restore button,
and the order is printed in one click as a single merged PDF.
"""
from __future__ import annotations

import queue
import threading
from datetime import datetime
from pathlib import Path

import pymupdf
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMainWindow,
                               QPlainTextEdit, QPushButton, QScrollArea,
                               QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from core import printer
from core.document import PrintJob, prepare_job
from core.layout import layout
from core.order import DEFAULT_PRICES, Order
from core.printer import DUPLEX, ORIENTATION, PAPERS, SCALE, PrintOptions
from core.switches import Switches

COLS = ["Time", "Source", "Sender", "Files", "Pages", "Blank removed",
        "To print", "Price", "Status"]
ROW_COLORS = {"Printed": "#c8e6c9", "Error": "#ffcdd2", "Printing": "#fff9c4",
              "Rejected": "#eeeeee"}
PREVIEW_DPI = 40                # page size in the viewer (A3 looks bigger, A5 smaller)
PREVIEW_MAX_WIDTH = 520         # px, so big landscape sheets still fit the panel
PREVIEW_COLUMNS = 1             # one page under the other, like the print
PREVIEW_MAX_PAGES = 30          # per file, to keep the viewer fast


class Bridge(QObject):
    """Thread-safe signals: background threads -> GUI thread."""
    job_ready = Signal(object)
    order_updated = Signal(object)
    log = Signal(str)


class MainWindow(QMainWindow):
    def __init__(self, config: dict, work_dir: Path,
                 switches: Switches | None = None, running: dict | None = None,
                 on_switches_changed=None):
        super().__init__()
        self.config = config
        self.work_dir = work_dir
        self.switches = switches or Switches()
        self.running = running or {}       # sources set up in config.json
        self._on_switches_changed = on_switches_changed
        self.group_seconds = float(config.get("group_minutes", 5)) * 60
        self.auto_delay_ms = int(float(config.get("auto_print_delay", 15)) * 1000)

        self.default_options = PrintOptions.from_dict(config.get("print_defaults"))
        self.prices = config.get("prices") or DEFAULT_PRICES
        self._loading_options = False
        self._options_order: Order | None = None   # order shown in the panel

        self.orders: list[Order] = []
        self._auto_timers: dict[int, QTimer] = {}
        self._thumbs: dict[int, list[QPixmap]] = {}   # id(job) -> page images

        self.bridge = Bridge()
        self.bridge.job_ready.connect(self._on_job_ready)
        self.bridge.order_updated.connect(self._refresh_order)
        self.bridge.log.connect(self._append_log)
        self._incoming: queue.Queue = queue.Queue()
        threading.Thread(target=self._prepare_worker, daemon=True).start()
        self._print_lock = threading.Lock()

        self.setWindowTitle("TaxiPrint - automatic printing")
        self.resize(1250, 760)
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        top = QHBoxLayout()
        self.auto_cb = QCheckBox("AUTOMATIC PRINTING (no confirmation)")
        self.auto_cb.setChecked(self.config.get("auto_print", False))
        self.auto_cb.toggled.connect(self._on_auto_toggled)
        top.addWidget(self.auto_cb)
        top.addStretch()
        top.addWidget(QLabel("Printer:"))
        self.printer_box = QComboBox()
        printers = printer.list_printers()
        self.printer_box.addItems(printers or ["(default printer)"])
        wanted = self.config.get("printer") or printer.default_printer()
        if wanted and wanted in printers:
            self.printer_box.setCurrentText(wanted)
        top.addWidget(self.printer_box)

        # ---- receive switches: sources and file types
        switches_row = QHBoxLayout()
        switches_row.addWidget(QLabel("<b>Receive from:</b>"))
        self.switch_boxes = {}
        for key, label in (("gmail", "Gmail"), ("whatsapp", "WhatsApp")):
            cb = self._make_switch(key, label)
            if not self.running.get(key):
                cb.setEnabled(False)
                cb.setToolTip(f'{label} is not set up: set "enabled": true under '
                              f'"{key}" in config.json, then restart the app.')
            switches_row.addWidget(cb)
        switches_row.addSpacing(30)
        switches_row.addWidget(QLabel("<b>File types:</b>"))
        for key, label in (("pdf", "PDF"), ("images", "Images (JPG, PNG)")):
            switches_row.addWidget(self._make_switch(key, label))
        switches_row.addStretch()

        # ---- order table (left)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._show_selected)

        # ---- viewer (right): order summary, files with pages, buttons
        self.details = QLabel("Select an order")
        self.details.setWordWrap(True)
        self.details.setStyleSheet("font-size: 14px;")
        self.preview_hint = QLabel()
        self.preview_hint.setWordWrap(True)
        self.preview_hint.setStyleSheet(
            "background:#fff8e1; border:1px solid #ffe082; padding:4px; font-size:13px;")
        self.preview_box = QVBoxLayout()
        self.preview_box.setAlignment(Qt.AlignTop)
        preview_widget = QWidget()
        preview_widget.setLayout(self.preview_box)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(preview_widget)

        self.print_btn = QPushButton("PRINT ORDER")
        self.print_btn.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-size:16px;padding:10px;}"
            "QPushButton:disabled{background:#a5a5a5;}")
        self.print_btn.clicked.connect(self._print_selected)
        self.reject_btn = QPushButton("Reject order")
        self.reject_btn.clicked.connect(self._reject_selected)
        btns = QHBoxLayout()
        btns.addWidget(self.print_btn, 2)
        btns.addWidget(self.reject_btn, 1)

        right = QVBoxLayout()
        right.addWidget(self.details)
        right.addWidget(self.preview_hint)
        right.addWidget(self.scroll, 1)
        right.addWidget(self._build_options())
        right.addLayout(btns)
        right_w = QWidget()
        right_w.setLayout(right)

        self.total_lbl = QLabel()
        self.total_lbl.setStyleSheet("font-size: 14px; font-weight: bold;")
        left = QVBoxLayout()
        left.addWidget(self.table, 1)
        left.addWidget(self.total_lbl)
        left_w = QWidget()
        left_w.setLayout(left)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(left_w)
        split.addWidget(right_w)
        split.setSizes([660, 590])

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(130)

        root = QVBoxLayout()
        root.addLayout(top)
        root.addLayout(switches_row)
        root.addWidget(split, 1)
        root.addWidget(self.log_view)
        w = QWidget()
        w.setLayout(root)
        self.setCentralWidget(w)
        self._on_auto_toggled(self.auto_cb.isChecked())
        self._show_selected()
        self._update_total()

    def _build_options(self) -> QWidget:
        """Print options of the selected order, like a browser's print dialog."""
        box = QGroupBox("Print options (this order)")
        grid = QGridLayout(box)
        grid.setContentsMargins(8, 6, 8, 6)

        def combo(items: dict) -> QComboBox:
            c = QComboBox()
            for value, text in items.items():
                c.addItem(text, value)
            c.currentIndexChanged.connect(self._on_option_changed)
            return c

        self.opt_copies = QSpinBox()
        self.opt_copies.setRange(1, 99)
        self.opt_copies.valueChanged.connect(self._on_option_changed)
        self.opt_color = combo({True: "Color", False: "Black & white"})
        self.opt_paper = combo({p: p for p in PAPERS})
        self.opt_duplex = combo(DUPLEX)
        self.opt_orientation = combo(ORIENTATION)
        self.opt_scale = combo(SCALE)
        self.opt_pages = QLineEdit()
        self.opt_pages.setPlaceholderText("All pages  (or e.g. 1-3, 5)")
        self.opt_pages.editingFinished.connect(self._on_option_changed)
        self.opt_default_btn = QPushButton("Save as default")
        self.opt_default_btn.setToolTip("Use these options for every new order")
        self.opt_default_btn.clicked.connect(self._save_default_options)

        tips = {
            self.opt_copies: "How many times the whole order is printed.",
            self.opt_color: "Black & white: pages are converted to grey before printing.",
            self.opt_paper: "Sheet size. The preview shows the page on that sheet.",
            self.opt_duplex: "Two-sided: long edge = flip like a book, "
                             "short edge = flip like a notepad.",
            self.opt_orientation: "Automatic: each page follows its own shape.",
            self.opt_scale: "Fit to page: enlarge/reduce to fill the sheet. "
                            "Actual size: no resizing (may be cut). "
                            "Shrink: reduce only pages that are too big.",
            self.opt_pages: "Leave empty for all pages. Numbers count across all "
                            "files of the order: 1-3, 5",
        }
        for widget, tip in tips.items():
            widget.setToolTip(tip)

        rows = [("Copies", self.opt_copies, "Color", self.opt_color),
                ("Paper", self.opt_paper, "Sides", self.opt_duplex),
                ("Layout", self.opt_orientation, "Scale", self.opt_scale)]
        for r, (l1, w1, l2, w2) in enumerate(rows):
            grid.addWidget(QLabel(l1), r, 0)
            grid.addWidget(w1, r, 1)
            grid.addWidget(QLabel(l2), r, 2)
            grid.addWidget(w2, r, 3)
        grid.addWidget(QLabel("Pages"), 3, 0)
        grid.addWidget(self.opt_pages, 3, 1, 1, 2)
        grid.addWidget(self.opt_default_btn, 3, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.options_box = box
        return box

    def _option_widgets(self):
        return (self.opt_copies, self.opt_color, self.opt_paper, self.opt_duplex,
                self.opt_orientation, self.opt_scale, self.opt_pages)

    def _load_options(self, order: Order | None):
        """Show the order's options in the panel (without triggering changes)."""
        self._loading_options = True
        self._options_order = order
        opts = order.options if order else self.default_options
        self.opt_copies.setValue(opts.copies)
        for widget, value in ((self.opt_color, opts.color), (self.opt_paper, opts.paper),
                              (self.opt_duplex, opts.duplex),
                              (self.opt_orientation, opts.orientation),
                              (self.opt_scale, opts.scale)):
            widget.setCurrentIndex(max(0, widget.findData(value)))
        if self.opt_pages.text() != opts.pages:
            self.opt_pages.setText(opts.pages)
        editable = bool(order) and order.status in ("Waiting", "Error")
        for w in self._option_widgets():
            w.setEnabled(editable)
        self.opt_default_btn.setEnabled(bool(order))
        self._loading_options = False

    def _read_options(self) -> PrintOptions:
        return PrintOptions(
            copies=self.opt_copies.value(), color=self.opt_color.currentData(),
            paper=self.opt_paper.currentData(), duplex=self.opt_duplex.currentData(),
            orientation=self.opt_orientation.currentData(),
            scale=self.opt_scale.currentData(), pages=self.opt_pages.text().strip())

    def _on_option_changed(self, *_):
        if self._loading_options:
            return
        order = self._options_order        # not the selection: it may have moved
        if not order or order.status not in ("Waiting", "Error"):
            return
        new = self._read_options()
        if new != order.options:
            order.options = new
            self._refresh_order(order)

    def _save_default_options(self):
        self.default_options = self._read_options()
        self.default_options.pages = ""
        self.config["print_defaults"] = self.default_options.as_dict()
        if self._on_switches_changed:      # saves config.json
            self._on_switches_changed()
        self.log(f"Default print options: {self.default_options.summary()}")

    def _make_switch(self, key: str, label: str) -> QCheckBox:
        cb = QCheckBox(label)
        cb.setChecked(getattr(self.switches, key))
        cb.setStyleSheet("font-size: 14px;")
        cb.toggled.connect(lambda on, k=key, l=label: self._on_switch(k, l, on))
        self.switch_boxes[key] = cb
        return cb

    def _on_switch(self, key: str, label: str, on: bool):
        setattr(self.switches, key, on)
        self.log(f"{label}: {'ON' if on else 'OFF'}")
        if self._on_switches_changed:
            self._on_switches_changed()

    # ------------------------------------------------- entry from sources
    def submit_file(self, path: Path, source: str, sender: str):
        """Called from any background thread (Gmail, WhatsApp, folder)."""
        if not self.switches.accepts(path.name):   # e.g. dropped in the folder
            self.log(f"{source}: ignored {path.name} (file type disabled)")
            return
        self._incoming.put(PrintJob(original_path=path, source=source, sender=sender))

    def log(self, text: str):
        self.bridge.log.emit(text)

    def _prepare_worker(self):
        while True:
            job = self._incoming.get()
            prepare_job(job, self.work_dir)
            self.bridge.job_ready.emit(job)

    # ---------------------------------------------------- orders (GUI thread)
    def _on_job_ready(self, job: PrintJob):
        order = next((o for o in reversed(self.orders)
                      if o.can_take(job, self.group_seconds)), None)
        if order is None:
            order = Order(number=len(self.orders) + 1, source=job.source,
                          sender=job.sender, options=self.default_options.copy(),
                          prices=self.prices)
            self.orders.append(order)
            self.table.insertRow(self.table.rowCount())
            if not self.auto_cb.isChecked() and not self._selected_order():
                self.table.selectRow(self.table.rowCount() - 1)
        order.add(job)
        self._refresh_order(order)
        if self.auto_cb.isChecked():
            self._schedule_auto_print(order)
        else:
            QApplication_alert(self)

    def _schedule_auto_print(self, order: Order):
        """Wait a little after the last file so the whole order prints together."""
        timer = self._auto_timers.get(order.number)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda o=order: self._auto_print(o))
            self._auto_timers[order.number] = timer
        timer.start(self.auto_delay_ms)

    def _auto_print(self, order: Order):
        self._auto_timers.pop(order.number, None)
        if self.auto_cb.isChecked() and order.status == "Waiting" and order.can_print:
            self._start_print(order)

    def _refresh_order(self, order: Order):
        row = self.orders.index(order)
        status = order.status + (f" ({order.error})" if order.error else "")
        if order.status == "Waiting" and not order.printable_jobs:
            status = "Nothing to print"
        values = [order.received_at, order.source, order.sender, order.files_label,
                  str(order.total_pages), str(order.blank_removed),
                  str(order.sheets_pages), f"{order.price:.2f} EUR", status]
        for col, val in enumerate(values):
            item = QTableWidgetItem(val)
            if order.status in ROW_COLORS:
                item.setBackground(QColor(ROW_COLORS[order.status]))
            self.table.setItem(row, col, item)
        self._update_total()
        if self._selected_order() is order:
            self._show_selected()

    def _update_total(self):
        printed = [o for o in self.orders if o.status == "Printed"]
        pages = sum(o.sheets_pages for o in printed)
        money = sum(o.price for o in printed)
        self.total_lbl.setText(f"Printed today: {len(printed)} orders, {pages} pages, "
                               f"total {money:.2f} EUR")

    def _selected_order(self) -> Order | None:
        rows = self.table.selectionModel().selectedRows()
        return self.orders[rows[0].row()] if rows else None

    # ------------------------------------------------------------- viewer
    def _show_selected(self):
        order = self._selected_order()
        scroll_pos = self.scroll.verticalScrollBar().value()
        while self.preview_box.count():
            item = self.preview_box.takeAt(0)
            if item.widget():
                item.widget().hide()          # hide now, delete on next loop
                item.widget().deleteLater()
        self._load_options(order)
        if not order:
            self.details.setText("Select an order")
            self.preview_hint.hide()
            self.print_btn.setText("PRINT ORDER")
            self.print_btn.setEnabled(False)
            self.reject_btn.setEnabled(False)
            return

        range_error = order.range_error
        pages_info = (f"<span style='color:#c62828'>Pages: {range_error}</span>"
                      if range_error else
                      f"<b>Pages:</b> {len(order.selected_pages)} of {order.pages_to_print}"
                      + (f" x {order.options.copies} copies = {order.sheets_pages}"
                         if order.options.copies > 1 else ""))
        self.details.setText(
            f"<b>Order #{order.number}</b> &nbsp; {order.source} - {order.sender}<br>"
            f"<b>Files:</b> {len(order.printable_jobs)} to print / {len(order.jobs)} received"
            f" &nbsp; {pages_info}"
            f" &nbsp; <b>Blank removed:</b> {order.blank_removed}<br>"
            f"<b>Options:</b> {order.options.summary()}<br>"
            f"<b style='font-size:18px'>PRICE: {order.price:.2f} EUR</b>"
            f" &nbsp; <b>Status:</b> {order.status} {order.error}")

        opts = order.options
        hint = (f"<b>Preview = what will be printed</b>: {opts.paper}, "
                f"{'color' if opts.color else 'black & white'}, "
                f"{SCALE[opts.scale].lower()}")
        if opts.duplex != "simplex":
            hint += ", two-sided (sheets numbered front / back)"
        if opts.copies > 1:
            hint += f", <b>x {opts.copies} copies</b>"
        self.preview_hint.setText(hint)
        self.preview_hint.show()

        editable = order.status in ("Waiting", "Error")
        position = {p: k for k, p in enumerate(order.selected_pages)}  # print order
        offset = 0                      # page number in the merged order
        for i, job in enumerate(order.jobs, 1):
            self.preview_box.addWidget(self._file_header(order, job, i, editable))
            if job.removed or not job.pdf_path or job.status != "Waiting":
                continue
            pages = QWidget()
            grid = QGridLayout(pages)
            grid.setContentsMargins(4, 4, 4, 10)
            for n, pix in enumerate(self._thumbnails(job, opts)):
                number = offset + n + 1
                printed = (number - 1) in position
                lbl = QLabel()
                lbl.setPixmap(pix if printed else _faded(pix))
                lbl.setFixedSize(pix.width() + 2, pix.height() + 2)  # never squashed
                lbl.setStyleSheet("border:1px solid #999; background:white;")
                lbl.setToolTip(f"{job.original_path.name} - page {n + 1}")
                if not printed:
                    text = f"Page {number} - not printed"
                elif opts.duplex != "simplex":
                    k = position[number - 1]
                    text = f"Page {number} - sheet {k // 2 + 1}, " + \
                           ("front" if k % 2 == 0 else "back")
                else:
                    text = f"Page {number}"
                caption = QLabel(text)
                caption.setStyleSheet("color:#555;" if printed else "color:#c62828;")
                cell = QWidget()
                cell_layout = QVBoxLayout(cell)
                cell_layout.setContentsMargins(0, 0, 0, 0)
                cell_layout.addWidget(lbl, 0, Qt.AlignHCenter)
                cell_layout.addWidget(caption, 0, Qt.AlignHCenter)
                grid.addWidget(cell, n // PREVIEW_COLUMNS, n % PREVIEW_COLUMNS,
                               Qt.AlignCenter)
            offset += job.pages_to_print
            self.preview_box.addWidget(pages)
            hidden = job.pages_to_print - PREVIEW_MAX_PAGES
            if hidden > 0:
                self.preview_box.addWidget(QLabel(f"   ... {hidden} more pages"))

        self.print_btn.setText(f"PRINT ORDER  ({order.sheets_pages} p - "
                               f"{order.price:.2f} EUR)")
        self.print_btn.setEnabled(order.can_print)
        self.reject_btn.setEnabled(order.status == "Waiting")
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(scroll_pos))

    def _file_header(self, order: Order, job: PrintJob, index: int,
                     editable: bool) -> QWidget:
        frame = QFrame()
        frame.setObjectName("fileHeader")
        frame.setFrameShape(QFrame.StyledPanel)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(8, 4, 8, 4)
        name = job.original_path.name
        if job.status != "Waiting":            # could not be prepared
            text = f"{index}. {name} - <span style='color:#c62828'>{job.status}: {job.error}</span>"
            bg = "#ffebee"
        elif job.removed:
            text = f"{index}. <s>{name}</s> - removed, will not be printed"
            bg = "#eeeeee"
        else:
            blank = (f", {len(job.blank_pages)} blank removed" if job.blank_pages else "")
            text = f"<b>{index}. {name}</b> - {job.pages_to_print} page(s){blank}"
            bg = "#e3f2fd"
        frame.setStyleSheet(f"QFrame#fileHeader{{background:{bg};}}")
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label, 1)
        if job.status == "Waiting":
            btn = QPushButton("Restore" if job.removed else "Remove")
            btn.setEnabled(editable)
            btn.clicked.connect(lambda _=False, o=order, j=job: self._toggle_file(o, j))
            layout.addWidget(btn)
        return frame

    def _thumbnails(self, job: PrintJob, opts: PrintOptions) -> list[QPixmap]:
        """Pages of a file as they will come out of the printer: same layout
        function as the print (paper, orientation, scale), grey for B&W."""
        key = (id(job), opts.paper, opts.orientation, opts.scale, opts.color)
        if key not in self._thumbs:
            pixmaps = []
            try:
                with pymupdf.open(job.pdf_path) as doc:
                    count = min(doc.page_count, PREVIEW_MAX_PAGES)
                    sheets = layout(doc, opts, list(range(count)))
                    for page in sheets:
                        zoom = min(PREVIEW_DPI / 72, PREVIEW_MAX_WIDTH / page.rect.width)
                        if opts.color:
                            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                                  alpha=False)
                            fmt = QImage.Format_RGB888
                        else:
                            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                                  colorspace=pymupdf.csGRAY, alpha=False)
                            fmt = QImage.Format_Grayscale8
                        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                                     fmt).copy()
                        pixmaps.append(QPixmap.fromImage(img))
                    sheets.close()
            except Exception as exc:  # noqa: BLE001
                self.log(f"Preview error {job.original_path.name}: {exc}")
            self._thumbs[key] = pixmaps
        return self._thumbs[key]

    def _toggle_file(self, order: Order, job: PrintJob):
        job.removed = not job.removed
        self.log(f"Order #{order.number}: {'removed' if job.removed else 'restored'} "
                 f"{job.original_path.name}")
        self._refresh_order(order)

    # ----------------------------------------------------------- actions
    def _on_auto_toggled(self, on: bool):
        self.auto_cb.setText("AUTOMATIC PRINTING: ON" if on else
                             "AUTOMATIC PRINTING: OFF (confirm each order)")
        self.auto_cb.setStyleSheet(
            f"font-size:15px;font-weight:bold;color:{'#2e7d32' if on else '#c62828'};")
        if on:  # print everything still waiting
            for order in self.orders:
                if order.status == "Waiting" and order.can_print:
                    self._start_print(order)
        else:
            for timer in self._auto_timers.values():
                timer.stop()
            self._auto_timers.clear()

    def _print_selected(self):
        order = self._selected_order()
        if order and order.can_print:
            self._start_print(order)

    def _reject_selected(self):
        order = self._selected_order()
        if order and order.status == "Waiting":
            order.status = "Rejected"
            self._refresh_order(order)

    def _start_print(self, order: Order):
        timer = self._auto_timers.pop(order.number, None)
        if timer:
            timer.stop()
        order.status, order.error = "Printing", ""
        self._refresh_order(order)
        name = self.printer_box.currentText()
        name = None if name.startswith("(") else name
        sumatra = self.config.get("sumatra_path")
        options = order.options.copy()

        def work():
            with self._print_lock:   # one order at a time, in order
                try:
                    pdf = order.build_pdf(self.work_dir)
                    printer.print_pdf(pdf, name, sumatra, options)
                    order.status = "Printed"
                    self.log(f"Printed order #{order.number} from {order.sender}: "
                             f"{len(order.printable_jobs)} file(s), "
                             f"{order.sheets_pages} p, {options.summary()}, "
                             f"{order.price:.2f} EUR")
                except Exception as exc:  # noqa: BLE001
                    order.status, order.error = "Error", str(exc)
                    self.log(f"Print error order #{order.number}: {exc}")
            self.bridge.order_updated.emit(order)

        threading.Thread(target=work, daemon=True).start()

    def _append_log(self, text: str):
        self.log_view.appendPlainText(f"{datetime.now():%H:%M:%S}  {text}")


def _faded(pix: QPixmap) -> QPixmap:
    """Pale copy of a page, for pages left out by the page range."""
    out = QPixmap(pix.size())
    out.fill(Qt.white)
    painter = QPainter(out)
    painter.setOpacity(0.25)
    painter.drawPixmap(0, 0, pix)
    painter.end()
    return out


def QApplication_alert(window):
    """Flash the taskbar icon so the operator sees a new file is waiting."""
    from PySide6.QtWidgets import QApplication
    QApplication.alert(window, 0)
