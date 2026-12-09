"""Native file drop targets for Tk."""

from pathlib import Path
import tkinter as tk
from tkinter import messagebox
from urllib.parse import unquote, urlsplit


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
