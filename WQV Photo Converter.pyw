"""WQV Photo Converter

A small window for getting photos out of the Palm OS backup files (.pdb)
made by Casio WQV camera watches:

  * WQV-1 / WQV-2 (monochrome): one WQVLinkDB.PDB holding every photo.
  * WQV-3 / WQV-10 (colour):    one CASIJPG....PDB file per photo.

Based on WQV PDB Tools by NNNN (MIT licence), reimplemented in pure Python
so it needs no extra programs: only Python and Pillow.
"""
import io
import os
import queue
import struct
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

APP_DIR = Path(__file__).resolve().parent
DEFAULT_OUT = Path.home() / "Pictures" / "WQV Photos"

MONO_W = MONO_H = 120
MONO_HEADER = 36                      # bytes before the pixels in each record
MONO_BYTES = MONO_W * MONO_H // 2     # 4 bits per pixel

AUTO, MONO, COLOUR = "auto", "mono", "colour"


# --------------------------------------------------------------------------
# Conversion
# --------------------------------------------------------------------------

def read_pdb_records(data):
    """Split a Palm database into its records."""
    if len(data) < 78:
        raise ValueError("not a Palm database (file too small)")
    count = struct.unpack(">H", data[76:78])[0]
    offsets = []
    for i in range(count):
        p = 78 + 8 * i
        if p + 8 > len(data):
            raise ValueError("damaged Palm database (record list cut short)")
        offsets.append(struct.unpack(">I", data[p:p + 4])[0])
    offsets.append(len(data))
    return [data[offsets[i]:offsets[i + 1]] for i in range(count)]


# 4-bit greyscale byte -> two 8-bit pixels
_NIBBLES = [bytes(((b >> 4) * 16, (b & 15) * 16)) for b in range(256)]


def mono_image(record):
    px = record[MONO_HEADER:MONO_HEADER + MONO_BYTES]
    if len(px) < MONO_BYTES:
        return None
    img = Image.frombytes("L", (MONO_W, MONO_H), b"".join(_NIBBLES[b] for b in px))
    return ImageOps.invert(img)


def _strip_dblk(data):
    """Remove the 8-byte 'DBLK' block headers that the Palm app splices
    into the middle of the JPEG data (the cause of the corruption)."""
    out, i = bytearray(), 0
    while True:
        j = data.find(b"DBLK", i)
        if j < 0:
            out += data[i:]
            return bytes(out)
        out += data[i:j]
        i = j + 8


def _jpeg_end(b, start):
    """Walk JPEG markers from SOI to find where the image really ends."""
    i, n = start + 2, len(b)
    while i + 1 < n:
        if b[i] != 0xFF:
            return None
        m = b[i + 1]
        if m == 0xFF:
            i += 1
        elif m == 0xD9:
            return i + 2
        elif 0xD0 <= m <= 0xD7 or m == 0x01:
            i += 2
        else:
            if i + 4 > n:
                return None
            i += 2 + ((b[i + 2] << 8) | b[i + 3])
            if m == 0xDA:  # start of scan: skip entropy-coded data
                while True:
                    i = b.find(b"\xff", i)
                    if i < 0 or i + 1 >= n:
                        return None
                    nxt = b[i + 1]
                    if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                        i += 2
                    else:
                        break
    return None


def colour_jpeg(data):
    data = _strip_dblk(data)
    start = data.find(b"\xff\xd8\xff")
    if start < 0:
        return None
    end = _jpeg_end(data, start)
    if end is None:
        end = data.rfind(b"\xff\xd9")
        end = end + 2 if end > start else len(data)
    return data[start:end]


def guess_kind(path, data):
    name = path.name.upper()
    if name.startswith("CASIJPG"):
        return COLOUR
    if name.startswith("WQVLINKDB"):
        return MONO
    if b"\xff\xd8\xff\xe0" in data or b"\xff\xd8\xff\xdb" in data:
        return COLOUR
    return MONO


def unique_path(path):
    if not path.exists():
        return path
    k = 2
    while True:
        p = path.with_name(f"{path.stem}_{k}{path.suffix}")
        if not p.exists():
            return p
        k += 1


def convert_file(path, out_dir, kind, report):
    """Convert one .pdb file. Calls report(kind, message, saved_path_or_None)."""
    data = path.read_bytes()
    if kind == AUTO:
        kind = guess_kind(path, data)

    if kind == COLOUR:
        jpg = colour_jpeg(data)
        if not jpg:
            report("error", f"{path.name}: no photo found in this file", None)
            return 0
        dest = unique_path(out_dir / f"{path.stem}.jpg")
        dest.write_bytes(jpg)
        try:
            Image.open(io.BytesIO(jpg)).load()
            report("ok", f"{path.name} → {dest.name}", dest)
        except Exception:
            report("warn", f"{path.name} → {dest.name} (saved, but it may be damaged)", dest)
        return 1

    records = read_pdb_records(data)
    saved = 0
    for idx, rec in enumerate(records, 1):
        img = mono_image(rec)
        if img is None:
            continue
        dest = unique_path(out_dir / f"{path.stem}_{idx:03}.png")
        img.save(dest)
        saved += 1
        report("ok", f"{path.name} photo {idx} → {dest.name}", dest)
    if not saved:
        report("error", f"{path.name}: no monochrome photos found in this file", None)
    return saved


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------

class App(tk.Tk):
    THUMB = 128

    def __init__(self):
        super().__init__()
        self.title("WQV Photo Converter")
        f = self.winfo_fpixels("1i") / 96          # display scaling (1.0 = 100%)
        self.geometry(f"{int(900 * f)}x{int(760 * f)}")
        self.minsize(int(720 * f), int(600 * f))
        self.THUMB = int(128 * f)
        self.files = []
        self.thumbs = []
        self.q = queue.Queue()
        self.busy = False

        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Big.TButton", padding=(18, 6))

        root = ttk.Frame(self, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)

        # 1. Files ---------------------------------------------------------
        files = ttk.LabelFrame(root, text=" 1.  Choose your .pdb backup files ", padding=8)
        files.grid(row=0, column=0, sticky="nsew")
        files.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(files, height=5, selectmode="extended", activestyle="none")
        self.listbox.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(files, command=self.listbox.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.listbox.config(yscrollcommand=sb.set)
        btns = ttk.Frame(files)
        btns.grid(row=0, column=2, sticky="n", padx=(8, 0))
        for text, cmd in (("Add files…", self.add_files), ("Add folder…", self.add_folder),
                          ("Remove", self.remove_selected), ("Clear", self.clear_files)):
            ttk.Button(btns, text=text, command=cmd, width=12).pack(fill="x", pady=1)

        # 2. Watch type ---------------------------------------------------
        kind = ttk.LabelFrame(root, text=" 2.  Watch type ", padding=8)
        kind.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        self.kind = tk.StringVar(value=AUTO)
        for text, val in (("Detect automatically", AUTO),
                          ("Monochrome  (WQV-1, WQV-2)", MONO),
                          ("Colour  (WQV-3, WQV-10)", COLOUR)):
            ttk.Radiobutton(kind, text=text, value=val, variable=self.kind).pack(side="left", padx=(0, 18))

        # 3. Output --------------------------------------------------------
        out = ttk.LabelFrame(root, text=" 3.  Save photos to ", padding=8)
        out.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        out.columnconfigure(0, weight=1)
        self.out_dir = tk.StringVar(value=str(DEFAULT_OUT))
        ttk.Entry(out, textvariable=self.out_dir).grid(row=0, column=0, sticky="ew")
        ttk.Button(out, text="Browse…", command=self.choose_out).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(out, text="Open folder", command=self.open_out).grid(row=0, column=2, padx=(4, 0))

        # Convert ------------------------------------------------------------
        bar = ttk.Frame(root)
        bar.grid(row=3, column=0, sticky="ew", pady=10)
        bar.columnconfigure(1, weight=1)
        self.convert_btn = ttk.Button(bar, text="Convert", style="Big.TButton", command=self.convert)
        self.convert_btn.grid(row=0, column=0)
        self.progress = ttk.Progressbar(bar, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=(10, 0))
        self.status = ttk.Label(bar, text="Add some files to get started.", width=34)
        self.status.grid(row=0, column=2, padx=(10, 0))

        # Results ------------------------------------------------------------
        res = ttk.LabelFrame(root, text=" Photos  (double-click to open) ", padding=4)
        res.grid(row=4, column=0, sticky="nsew")
        res.columnconfigure(0, weight=1)
        res.rowconfigure(0, weight=3)
        res.rowconfigure(1, weight=1)
        self.canvas = tk.Canvas(res, highlightthickness=0, background="#f4f4f4")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        csb = ttk.Scrollbar(res, command=self.canvas.yview)
        csb.grid(row=0, column=1, sticky="ns")
        self.canvas.config(yscrollcommand=csb.set)
        self.gallery = tk.Frame(self.canvas, background="#f4f4f4")
        self.canvas.create_window((0, 0), window=self.gallery, anchor="nw")
        self.gallery.bind("<Configure>", lambda e: self.canvas.config(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.relayout())
        self.canvas.bind_all("<MouseWheel>", self._wheel)

        self.log = tk.Text(res, height=5, wrap="word", state="disabled", relief="flat", font=("Segoe UI", 9),
                           background=self.cget("background"))
        self.log.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
        self.log.tag_config("error", foreground="#b00020")
        self.log.tag_config("warn", foreground="#a35d00")

    # --- file list -----------------------------------------------------------
    def _palm_dir(self):
        p = Path.home() / "Documents" / "Palm OS Desktop"
        return str(p) if p.exists() else str(Path.home() / "Documents")

    def add_paths(self, paths):
        for p in paths:
            p = Path(p)
            if p.suffix.lower() == ".pdb" and p not in self.files:
                self.files.append(p)
                self.listbox.insert("end", f"{p.name}      ({p.parent})")
        self.status.config(text=f"{len(self.files)} file(s) ready." if self.files
                           else "Add some files to get started.")

    def add_files(self):
        paths = filedialog.askopenfilenames(title="Choose WQV backup files",
                                            initialdir=self._palm_dir(),
                                            filetypes=[("Palm database", "*.pdb *.PDB"), ("All files", "*.*")])
        self.add_paths(paths)

    def add_folder(self):
        folder = filedialog.askdirectory(title="Choose a folder (e.g. your Palm Backup folder)",
                                         initialdir=self._palm_dir())
        if not folder:
            return
        found = sorted(p for p in Path(folder).iterdir()
                       if p.suffix.lower() == ".pdb"
                       and p.name.upper().startswith(("CASIJPG", "WQVLINKDB")))
        if not found:
            messagebox.showinfo("No WQV files found",
                                "That folder has no WQVLinkDB.PDB or CASIJPG….PDB files.\n\n"
                                "Use “Add files…” to pick other .pdb files by hand.")
        self.add_paths(found)

    def remove_selected(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.files[i]
        self.add_paths([])

    def clear_files(self):
        self.listbox.delete(0, "end")
        self.files.clear()
        self.add_paths([])

    # --- output ----------------------------------------------------------------
    def choose_out(self):
        d = filedialog.askdirectory(title="Save photos to", initialdir=self.out_dir.get())
        if d:
            self.out_dir.set(d)

    def open_out(self):
        d = Path(self.out_dir.get())
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(d)

    # --- conversion --------------------------------------------------------------
    def convert(self):
        if self.busy:
            return
        if not self.files:
            messagebox.showinfo("No files", "Add one or more .pdb files first.")
            return
        out = Path(self.out_dir.get())
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Can't use that folder", str(e))
            return
        self.busy = True
        self.convert_btn.state(["disabled"])
        self.progress.config(maximum=len(self.files), value=0)
        self.clear_results()
        threading.Thread(target=self._worker, args=(list(self.files), out, self.kind.get()),
                         daemon=True).start()
        self.after(50, self._poll)

    def _worker(self, files, out, kind):
        total = 0
        for f in files:
            try:
                total += convert_file(f, out, kind, lambda *a: self.q.put(("item",) + a))
            except Exception as e:
                self.q.put(("item", "error", f"{f.name}: {e}", None))
            self.q.put(("step",))
        self.q.put(("done", total))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "item":
                    _, level, text, path = msg
                    self.write_log(text, level)
                    if path:
                        self.add_thumb(path)
                elif msg[0] == "step":
                    self.progress.config(value=self.progress.cget("value") + 1)
                elif msg[0] == "done":
                    self.busy = False
                    self.progress.config(value=self.progress.cget("maximum"))
                    self.convert_btn.state(["!disabled"])
                    self.status.config(text=f"Done – {msg[1]} photo(s) saved.")
                    return
        except queue.Empty:
            pass
        self.after(50, self._poll)

    # --- results ----------------------------------------------------------------
    def write_log(self, text, level="ok"):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n", level)
        self.log.see("end")
        self.log.config(state="disabled")

    def clear_results(self):
        for w in self.gallery.winfo_children():
            w.destroy()
        self.thumbs.clear()
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    def add_thumb(self, path):
        try:
            img = Image.open(path)
            img.load()
        except Exception:
            return
        scale = self.THUMB / max(img.size)
        img = img.convert("RGB").resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                                        Image.NEAREST if img.width <= MONO_W else Image.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        cell = tk.Frame(self.gallery, background="#f4f4f4")
        pic = tk.Label(cell, image=photo, background="#f4f4f4", cursor="hand2")
        pic.pack()
        tk.Label(cell, text=path.name, background="#f4f4f4", font=("Segoe UI", 8)).pack()
        for w in (cell, pic):
            w.bind("<Double-Button-1>", lambda e, p=path: os.startfile(p))
        self.thumbs.append((cell, photo))
        self.relayout()

    def relayout(self):
        cols = max(1, self.canvas.winfo_width() // (self.THUMB + 24))
        for i, (cell, _) in enumerate(self.thumbs):
            cell.grid(row=i // cols, column=i % cols, padx=6, pady=6)

    def _wheel(self, e):
        self.canvas.yview_scroll(int(-e.delta / 120), "units")


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    app = App()
    app.add_paths(sys.argv[1:])
    app.mainloop()


if __name__ == "__main__":
    main()
