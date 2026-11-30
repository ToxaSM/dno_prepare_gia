"""Tk dialog and native file drop target for importing a CSP license."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import unquote, urlsplit

from cryptopro_license import from_file, parse_serial


def enable_drop(root):
    bundled = Path(__file__).resolve().parent
    if (bundled / 'pkgIndex.tcl').is_file():
        root.tk.call('lappend', 'auto_path', str(bundled))
    try:
        root.tk.call('package', 'require', 'tkdnd')
    except tk.TclError:
        return False
    return True


def target(widget, on_file):
    def dropped(data):
        paths = widget.tk.splitlist(data)
        if len(paths) != 1:
            window = widget.winfo_toplevel()
            window.after_idle(lambda: messagebox.showerror('Импорт файла', 'Перенесите один файл.', parent=window))
            return 'refuse_drop'
        path = paths[0]
        uri = urlsplit(path)
        if uri.scheme:
            if uri.scheme != 'file' or uri.netloc not in ('', 'localhost'):
                return 'refuse_drop'
            path = unquote(uri.path)
        return 'copy' if on_file(path) else 'refuse_drop'

    widget.tk.call('tkdnd::drop_target', 'register', widget._w, 'DND_Files')
    widget.tk.call('bind', widget._w, '<<Drop>>', f'{widget.register(dropped)} %D')


class LicenseDialog(tk.Toplevel):
    def __init__(self, parent, installed, active, supports_drop, submit):
        super().__init__(parent)
        self.title('Активация КриптоПро' if installed else 'Лицензия КриптоПро')
        self.transient(parent)
        self.resizable(False, False)
        self.submit = submit
        self.serial = tk.StringVar(self)
        self.note = tk.StringVar(self, 'Текущая лицензия активна.' if active else '')
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='Серийный номер КриптоПро CSP').pack(anchor='w')
        entry = ttk.Entry(frame, textvariable=self.serial, width=45, show='•')
        entry.pack(fill='x', pady=(5, 8))
        file_button = ttk.Button(frame, text='Выбрать файл или архив…', command=self.choose)
        file_button.pack(anchor='w')
        if supports_drop:
            drop = ttk.Label(frame, text='Перетащите сюда файл с ключом или архив установки', padding=(8, 12),
                             wraplength=325)
            drop.pack(fill='x', pady=(5, 0))
            target(self, self.load_file)
            target(drop, self.load_file)
        ttk.Label(frame, textvariable=self.note, wraplength=325).pack(anchor='w', pady=(6, 10))
        actions = ttk.Frame(frame)
        actions.pack(fill='x')
        ttk.Button(actions, text='Пропустить', command=self.destroy).pack(side='right')
        self.save = ttk.Button(actions, text='Активировать' if installed else 'Сохранить для установки',
                               command=self.confirm)
        self.save.pack(side='right', padx=(0, 6))
        self.bind('<Return>', lambda _event: self.confirm())
        self.bind('<Escape>', lambda _event: self.destroy())
        entry.focus_set()

    def choose(self):
        path = filedialog.askopenfilename(
            parent=self, title='Выбрать файл с ключом или архив КриптоПро',
            filetypes=(('Файлы с ключом и архивы', ('*.txt', '*.tar.gz', '*.tgz')), ('Все файлы', '*')))
        if path:
            self.load_file(path)

    def load_file(self, path):
        try:
            self.serial.set(from_file(path))
        except (OSError, ValueError) as error:
            self.note.set(str(error) if isinstance(error, ValueError) else 'Не удалось открыть файл с ключом.')
            return False
        self.note.set('Ключ КриптоПро загружен.')
        return True

    def confirm(self):
        try:
            serial = parse_serial(self.serial.get())
        except ValueError as error:
            self.note.set(str(error))
            return
        self.submit(serial)
