import argparse
import json
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

import config
import db
import dbsync
import kir_opencode as kir
from server import AnikirServer, lan_addresses

BG = "#0b0b0c"; PANEL = "#141416"; CARD = "#1a1a1d"; LINE = "#2a2a2e"
TEXT = "#ededef"; MUTED = "#9a9aa2"; FAINT = "#6b6b73"; ACCENT = "#ff5a3c"; OK = "#34a873"; WARN = "#e0a43a"
FONT = ("Segoe UI", 10)
GUI_SETTINGS = db.DATA_DIR / "gui_settings.json"


def _gui_settings():
    try:
        return json.loads(GUI_SETTINGS.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _save_gui_settings(**changes):
    try:
        GUI_SETTINGS.write_text(json.dumps({**_gui_settings(), **changes}), "utf-8")
    except OSError:
        pass


def fmt_time(ts):
    if not ts:
        return "never"
    d = datetime.fromtimestamp(ts)
    return d.strftime("%b %d, %H:%M")


class UserDialog(tk.Toplevel):
    def __init__(self, master, title, fields):
        super().__init__(master)
        self.title(title)
        self.configure(bg=PANEL)
        self.resizable(False, False)
        self.transient(master)
        self.result = None
        self.vars = {}
        frm = ttk.Frame(self, style="Panel.TFrame", padding=20)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=title, style="H2.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))
        first = None
        for i, (key, label, secret) in enumerate(fields, start=1):
            ttk.Label(frm, text=label, style="Muted.TLabel").grid(row=i, column=0, sticky="w", pady=6, padx=(0, 12))
            v = tk.StringVar()
            e = ttk.Entry(frm, textvariable=v, show="•" if secret else "", width=30)
            e.grid(row=i, column=1, sticky="ew", pady=6)
            self.vars[key] = v
            first = first or e
        self.err = ttk.Label(frm, text="", style="Err.TLabel", wraplength=320)
        self.err.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        btns = ttk.Frame(frm, style="Panel.TFrame")
        btns.grid(row=len(fields) + 2, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="Save", style="Accent.TButton", command=self._ok).pack(side="right")
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.validate = None
        self.after(50, lambda: (first.focus_set(), self.grab_set()))

    def _ok(self):
        vals = {k: v.get() for k, v in self.vars.items()}
        if self.validate:
            msg = self.validate(vals)
            if msg:
                self.err.configure(text=msg)
                return
        self.result = vals
        self.destroy()


class App(tk.Tk):
    def __init__(self, port=None, restarted=False):
        super().__init__()
        self._start_port = port or _gui_settings().get("port") or 8000
        self._restarted = restarted
        self._restarting = False
        self.title("ANIKIR Server")
        self.geometry("1000x780")
        self.minsize(720, 420)
        self.configure(bg=BG)
        self.logq = queue.Queue()
        self.uiq = queue.Queue()
        self._user_rows = None
        self._oc_status = None
        self._oc_checking = False
        self._tick_busy = False
        self.server = AnikirServer(log=self.log)
        here = Path(__file__).resolve().parent
        self._code_files = [here / f for f in ("server.py", "kir_opencode.py", "news.py", "db.py", "dbsync.py", "gui.py", "anilist.py")]
        self._code_mtimes = {p: p.stat().st_mtime for p in self._code_files if p.exists()}
        self._update_warned = False
        kir.set_logger(self.log)
        self._style()
        self._build()
        self.refresh_users()
        self.refresh_status()
        self.after(150, self._drain_log)
        self.after(2000, self._tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log("Restarted with the new version." if restarted else "Opening ANIKIR: starting the server and OpenCode…")
        self.after(400, self._autostart)

    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=TEXT, font=FONT, fieldbackground=CARD, bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, troughcolor=PANEL, focuscolor=ACCENT)
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background=PANEL)
        s.configure("Card.TFrame", background=PANEL, relief="flat")
        s.configure("TLabel", background=BG, foreground=TEXT)
        s.configure("Panel.TLabel", background=PANEL, foreground=TEXT)
        s.configure("H1.TLabel", background=BG, foreground=TEXT, font=("Segoe UI Semibold", 18))
        s.configure("H2.TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI Semibold", 12))
        s.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        s.configure("Faint.TLabel", background=BG, foreground=FAINT)
        s.configure("Err.TLabel", background=PANEL, foreground="#ff7d63")
        s.configure("Link.TLabel", background=PANEL, foreground=TEXT, font=("Consolas", 11))
        s.configure("TButton", background=CARD, foreground=TEXT, borderwidth=1, padding=(12, 6), relief="flat")
        s.map("TButton", background=[("active", "#26262a"), ("disabled", PANEL)], foreground=[("disabled", FAINT)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT)
        s.configure("Panel.TRadiobutton", background=PANEL, foreground=TEXT, indicatorcolor=CARD)
        s.map("Panel.TRadiobutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])
        s.configure("Panel.TCheckbutton", background=PANEL, foreground=TEXT, indicatorcolor=CARD)
        s.map("Panel.TCheckbutton", background=[("active", PANEL)], indicatorcolor=[("selected", ACCENT)])
        s.map("Accent.TButton", background=[("active", "#ff7458"), ("disabled", "#5a2a20")])
        s.configure("TEntry", foreground=TEXT, insertcolor=TEXT, padding=6)
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT, rowheight=30, borderwidth=0)
        s.configure("Treeview.Heading", background=CARD, foreground=MUTED, relief="flat", padding=6)
        s.map("Treeview", background=[("selected", "#2a2a30")], foreground=[("selected", TEXT)])
        s.map("Treeview.Heading", background=[("active", CARD)])
        s.configure("TCombobox", foreground=TEXT, arrowcolor=MUTED, padding=4, background=CARD)
        s.map("TCombobox", fieldbackground=[("readonly", CARD), ("disabled", PANEL)], foreground=[("readonly", TEXT)],
              selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)], background=[("active", CARD)])
        s.configure("Dark.Vertical.TScrollbar", background="#2a2a2e", troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    lightcolor="#2a2a2e", darkcolor="#2a2a2e", gripcount=0, arrowsize=12)
        s.map("Dark.Vertical.TScrollbar", background=[("active", "#3a3a40"), ("pressed", "#46464d")])
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)

    def _card(self, parent, title):
        outer = tk.Frame(parent, bg=LINE)
        inner = ttk.Frame(outer, style="Panel.TFrame", padding=16)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        ttk.Label(inner, text=title, style="H2.TLabel").pack(anchor="w", pady=(0, 10))
        return outer, inner

    def _build(self):
        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        vbar = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview, style="Dark.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        root = ttk.Frame(self.canvas, padding=20)
        win = self.canvas.create_window((0, 0), window=root, anchor="nw")
        pending = {"id": None}
        def sync():
            pending["id"] = None
            cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
            rh = root.winfo_reqheight()
            h = max(ch, rh)
            self.canvas.itemconfigure(win, width=cw, height=h)
            self.canvas.configure(scrollregion=(0, 0, cw, h))
            if rh <= ch:
                self.canvas.yview_moveto(0)
        def queue_sync(_e=None):
            if pending["id"] is None:
                pending["id"] = self.after_idle(sync)
        root.bind("<Configure>", queue_sync)
        self.canvas.bind("<Configure>", queue_sync)
        self.after(300, lambda: (sync(), self.canvas.yview_moveto(0)))
        def wheel(e):
            if root.winfo_reqheight() <= self.canvas.winfo_height():
                return
            w = e.widget
            if isinstance(w, (tk.Text, ttk.Treeview)) and w.yview() != (0.0, 1.0):
                return
            self.canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")
        self.bind_all("<MouseWheel>", wheel)

        head = ttk.Frame(root)
        head.pack(fill="x", pady=(0, 16))
        try:
            img = tk.PhotoImage(file=str(Path(__file__).resolve().parent / "assets" / "anikir-mark-96.png"))
            self._logo_img = img.subsample(2)
            self.iconphoto(True, img)
            tk.Label(head, image=self._logo_img, bg=BG).pack(side="left")
        except tk.TclError:
            logo = tk.Canvas(head, width=34, height=34, bg=BG, highlightthickness=0)
            logo.create_rectangle(0, 0, 34, 34, fill=ACCENT, outline=ACCENT)
            logo.pack(side="left")
        ttk.Label(head, text="  ANIKIR Server", style="H1.TLabel").pack(side="left")
        self.status_lbl = tk.Label(head, text="● Stopped", bg=BG, fg=FAINT, font=("Segoe UI Semibold", 10))
        self.status_lbl.pack(side="right")
        self.restart_btn = ttk.Button(head, text="Restart to update", style="Accent.TButton", command=self.restart)

        top = ttk.Frame(root)
        top.pack(fill="x")
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=2)

        c1, s = self._card(top, "Website")
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        row = ttk.Frame(s, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="Port", style="Muted.TLabel").pack(side="left")
        self.port_var = tk.StringVar(value=str(self._start_port))
        self.port_entry = ttk.Entry(row, textvariable=self.port_var, width=7)
        self.port_entry.pack(side="left", padx=(8, 12))
        self.start_btn = ttk.Button(row, text="Start server", style="Accent.TButton", command=self.toggle_server)
        self.start_btn.pack(side="left")
        ttk.Label(s, text="Share one of these links with people on the same Wi-Fi or office network:",
                  style="Muted.TLabel").pack(anchor="w", pady=(14, 6))
        self.links = ttk.Frame(s, style="Panel.TFrame")
        self.links.pack(fill="x")
        self._render_links()

        c2, o = self._card(top, "KIR assistant (OpenCode)")
        c2.grid(row=0, column=1, sticky="nsew")
        self.oc_lbl = ttk.Label(o, text="Checking…", style="Muted.TLabel", wraplength=330, justify="left")
        self.oc_lbl.pack(anchor="w")
        mrow = ttk.Frame(o, style="Panel.TFrame")
        mrow.pack(fill="x", pady=(10, 0))
        ttk.Label(mrow, text="Model", style="Muted.TLabel").pack(side="left")
        self.model_var = tk.StringVar(value=kir.current_model_label())
        self.model_box = ttk.Combobox(mrow, textvariable=self.model_var, state="readonly", width=30)
        self.model_box.pack(side="left", padx=(8, 0), fill="x", expand=True)
        self.model_box.bind("<<ComboboxSelected>>", self.on_model)
        rrow = ttk.Frame(o, style="Panel.TFrame")
        rrow.pack(fill="x", pady=(8, 0))
        ttk.Label(rrow, text="Rotate", style="Muted.TLabel").pack(side="left")
        self.rot_var = tk.StringVar(value=kir.ROTATIONS.get(kir._settings().get("rotation", "on_limit")))
        self.rot_box = ttk.Combobox(rrow, textvariable=self.rot_var, state="readonly", width=30, values=list(kir.ROTATIONS.values()))
        self.rot_box.pack(side="left", padx=(8, 0), fill="x", expand=True)
        self.rot_box.bind("<<ComboboxSelected>>", self.on_rotation)
        self.ex_lbl = ttk.Label(o, text="", style="Muted.TLabel", wraplength=330, justify="left")
        self.ex_lbl.pack(anchor="w", pady=(8, 0))
        orow = ttk.Frame(o, style="Panel.TFrame")
        orow.pack(fill="x", pady=(10, 0))
        self.oc_btn = ttk.Button(orow, text="Start OpenCode", command=self.toggle_opencode)
        self.oc_btn.pack(side="left")
        self.oc_install = ttk.Button(orow, text="Install OpenCode", command=self.install_opencode)
        self.oc_install.pack(side="left", padx=(8, 0))

        cdb, d = self._card(root, "Database")
        cdb.pack(fill="x", pady=(12, 0))
        self.db_now = ttk.Label(d, text="", style="Muted.TLabel", wraplength=900, justify="left")
        self.db_now.pack(anchor="w")
        self.db_mode = tk.StringVar(value=db.MODE)
        mrow = ttk.Frame(d, style="Panel.TFrame")
        mrow.pack(fill="x", pady=(10, 0))
        for val, txt in (("local", "Local file (this PC only)"), ("turso", "Turso (online, shared with the website)")):
            ttk.Radiobutton(mrow, text=txt, value=val, variable=self.db_mode, style="Panel.TRadiobutton").pack(side="left", padx=(0, 18))
        self.db_sync = tk.BooleanVar(value=config.DB_SYNC)
        ttk.Checkbutton(d, text="With Local file: keep it in sync with Turso both ways (every minute)",
                        variable=self.db_sync, style="Panel.TCheckbutton").pack(anchor="w", pady=(8, 0))
        grid = ttk.Frame(d, style="Panel.TFrame")
        grid.pack(fill="x", pady=(10, 0))
        grid.columnconfigure(1, weight=1)
        self.turso_url = tk.StringVar(value=config.TURSO_URL)
        self.turso_tok = tk.StringVar(value=config.TURSO_TOKEN)
        ttk.Label(grid, text="Turso address", style="Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Entry(grid, textvariable=self.turso_url).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(grid, text="Turso key", style="Muted.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Entry(grid, textvariable=self.turso_tok, show="•").grid(row=1, column=1, sticky="ew", pady=3)
        brow = ttk.Frame(d, style="Panel.TFrame")
        brow.pack(fill="x", pady=(10, 0))
        ttk.Button(brow, text="Save and restart", style="Accent.TButton", command=self.save_db).pack(side="left")
        ttk.Button(brow, text="Test Turso", command=self.test_turso).pack(side="left", padx=(6, 0))
        self.sync_btn = ttk.Button(brow, text="Sync now", command=self.sync_now)
        if dbsync.enabled():
            self.sync_btn.pack(side="left", padx=(6, 0))
        ttk.Button(brow, text="Copy this PC's accounts and lists to Turso", command=self.copy_to_turso).pack(side="left", padx=(6, 0))
        self.db_msg = ttk.Label(d, text="", style="Muted.TLabel", wraplength=900, justify="left")
        self.db_msg.pack(anchor="w", pady=(8, 0))
        self.sync_lbl = ttk.Label(d, text="", style="Muted.TLabel", wraplength=900, justify="left")
        self.sync_lbl.pack(anchor="w", pady=(4, 0))
        self._show_db()

        c3, u = self._card(root, "Users")
        c3.pack(fill="both", expand=True, pady=(12, 0))
        c3.configure(height=300)
        ttk.Label(u, text="People can create an account on the website, or you add them here. Each user has their own watch list.",
                  style="Muted.TLabel", wraplength=640, justify="left").pack(anchor="w", pady=(0, 10))
        bar = ttk.Frame(u, style="Panel.TFrame")
        bar.pack(fill="x", pady=(0, 10))
        ttk.Button(bar, text="+ Add user", style="Accent.TButton", command=self.add_user).pack(side="left")
        for txt, cmd in (("Rename", self.rename_user), ("Edit email", self.edit_email), ("Reset password", self.reset_pw),
                         ("Delete", self.del_user)):
            ttk.Button(bar, text=txt, command=cmd).pack(side="left", padx=(6, 0))
        cols = ("username", "name", "email", "titles", "last_login", "created")
        tree_box = ttk.Frame(u, style="Panel.TFrame")
        tree_box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_box, columns=cols, show="headings", height=7, selectmode="browse")
        tsb = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview, style="Dark.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        for c, label, w in (("username", "Username", 140), ("name", "Display name", 150), ("email", "Email", 200), ("titles", "Library", 100),
                            ("last_login", "Last sign-in", 150), ("created", "Added", 150)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.rename_user())

        c4, lg = self._card(root, "Activity")
        c4.pack(fill="x", pady=(12, 0), side="bottom", before=c3)
        self.logbox = tk.Text(lg, height=7, bg=PANEL, fg=MUTED, insertbackground=TEXT, relief="flat",
                              font=("Consolas", 9), wrap="word", highlightthickness=0)
        self.logbox.pack(fill="x")
        self.logbox.configure(state="disabled")

    def _render_links(self):
        for w in self.links.winfo_children():
            w.destroy()
        port = self.server.port or self._port() or 8000
        urls = [f"http://localhost:{port}"] + [f"http://{ip}:{port}" for ip in lan_addresses()]
        for i, url in enumerate(urls):
            r = ttk.Frame(self.links, style="Panel.TFrame")
            r.pack(fill="x", pady=2)
            ttk.Label(r, text=url, style="Link.TLabel").pack(side="left")
            ttk.Label(r, text="  this PC" if i == 0 else "  network", style="Muted.TLabel").pack(side="left")
            st = "normal" if self.server.running else "disabled"
            ttk.Button(r, text="Copy", state=st, command=lambda u=url: self._copy(u)).pack(side="right", padx=(6, 0))
            ttk.Button(r, text="Open", state=st, command=lambda u=url: webbrowser.open(u)).pack(side="right")

    def _copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.log(f"Copied {text}")

    def _port(self):
        try:
            p = int(self.port_var.get())
            return p if 1024 <= p <= 65535 else None
        except ValueError:
            return None

    def toggle_server(self):
        if self.server.running:
            self.server.stop()
            self.log("Server stopped.")
            self.refresh_status()
        else:
            self.start_server()

    def start_server(self, quiet=False, tries=1):
        port = self._port()
        if not port:
            if not quiet:
                messagebox.showerror("ANIKIR", "Enter a port between 1024 and 65535.")
            return False
        for i in range(tries):
            try:
                self.server.start(port)
                break
            except OSError as e:
                if i < tries - 1:
                    time.sleep(0.5)
                    continue
                if quiet:
                    self.log(f"Couldn't start the server on port {port}: {e}. Pick another port and press Start server.")
                else:
                    messagebox.showerror("ANIKIR", f"Couldn't start on port {port}.\n\n{e}\n\nTry another port.")
                self.refresh_status()
                return False
        _save_gui_settings(port=port)
        self.log(f"Server running on port {port}. If Windows asks, allow access on private networks.")
        if not db.list_users():
            self.log("No users yet. Add one so people can sign in.")
        self.refresh_status()
        return True

    def _autostart(self):
        self.start_server(quiet=True, tries=10 if self._restarted else 1)

        def work():
            try:
                st = kir.status()
                if st.get("running"):
                    self.log("OpenCode is already running.")
                elif not st.get("installed"):
                    self.log("OpenCode isn't installed, so KIR uses its built-in answers. Click Install OpenCode to add it.")
                else:
                    self.log("Starting OpenCode…")
                    kir.start(self.log)
                    self.log("OpenCode is ready.")
            except Exception as e:
                self.log(f"OpenCode: {e}")
            self._later(self.refresh_opencode)
        threading.Thread(target=work, daemon=True).start()

    def restart(self):
        if self._restarting:
            return
        self._restarting = True
        self.restart_btn.configure(state="disabled", text="Restarting…")
        self.log("Restarting…")
        port = self.server.port or self._port() or self._start_port
        self.server.stop()
        try:
            kir.stop()
        except Exception:
            pass
        self._release_single()
        here = Path(__file__).resolve()
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            pyw = Path(exe).with_name("pythonw.exe")
            exe = str(pyw) if pyw.exists() else exe
        try:
            subprocess.Popen([exe, str(here), "--port", str(port), "--restarted"], cwd=str(here.parent),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if exe.lower().endswith("pythonw.exe") else 0)
        except OSError as e:
            self._restarting = False
            self.restart_btn.configure(state="normal", text="Restart to update")
            messagebox.showerror("ANIKIR", f"Couldn't restart: {e}\n\nClose this window and open start_anikir.bat again.")
            self._single = _claim_single()
            if self._single:
                threading.Thread(target=_serve_single, args=(self._single, self), daemon=True).start()
            self.start_server(quiet=True)
            return
        self.destroy()

    def refresh_status(self):
        on = self.server.running
        self.status_lbl.configure(text="● Running" if on else "● Stopped", fg=OK if on else FAINT)
        self.start_btn.configure(text="Stop server" if on else "Start server", style="TButton" if on else "Accent.TButton")
        self.port_entry.configure(state="disabled" if on else "normal")
        self._render_links()
        self.refresh_opencode()

    def _show_db(self):
        where = "Turso, online and shared with the website" if db.MODE == "turso" else "a file on this PC"
        self.db_now.configure(text=f"Accounts and lists are kept in {where}: {db.WHERE}. "
                                   "Changing this saves it to server/.env and restarts the window.")
        if db.ERROR:
            self.db_msg.configure(text=f"Turso isn't working: {db.ERROR} Fix the address or key below, or choose Local file.",
                                  style="Err.TLabel")

    def _db_form(self):
        return self.db_mode.get(), self.turso_url.get().strip(), self.turso_tok.get().strip()

    def _show_sync(self):
        if not dbsync.enabled():
            self.sync_lbl.configure(text="")
            return
        st = dbsync.status()
        if st["busy"]:
            text = "Syncing with Turso…"
        elif st["at"] is None:
            text = "Sync with Turso: starting…"
        else:
            when = datetime.fromtimestamp(st["at"]).strftime("%H:%M:%S")
            text = (f"Last sync {when}: {st['text']}" if st["ok"] else f"Sync failed at {when}: {st['text']} (tries again every minute)")
        self.sync_lbl.configure(text=text, style="Muted.TLabel" if st["ok"] is not False else "Err.TLabel")

    def sync_now(self):
        self.sync_lbl.configure(text="Syncing with Turso…", style="Muted.TLabel")
        def work():
            try:
                dbsync.sync_now()
            except Exception:
                pass
            self._later(self._show_sync)
            self._later(self._tick_users_soon)
        threading.Thread(target=work, daemon=True).start()

    def _tick_users_soon(self):
        try:
            self._tick_done(self._user_rows_now())
        except Exception:
            pass

    def test_turso(self):
        _, url, tok = self._db_form()
        if not url or not tok:
            self.db_msg.configure(text="Fill in the Turso address and key first.")
            return
        self.db_msg.configure(text="Testing Turso…")
        def work():
            try:
                n = db.turso_test(url, tok)
                msg = f"Turso works. It has {n} account{'' if n == 1 else 's'}."
            except Exception as e:
                msg = f"Turso didn't work: {e}"
            self._later(lambda: self.db_msg.configure(text=msg))
        threading.Thread(target=work, daemon=True).start()

    def copy_to_turso(self):
        _, url, tok = self._db_form()
        if not url or not tok:
            self.db_msg.configure(text="Fill in the Turso address and key first.")
            return
        if not messagebox.askyesno("ANIKIR", "Copy every account and list on this PC into Turso?\n\n"
                                   "Use this once, when you first switch to Turso."):
            return
        self.db_msg.configure(text="Copying to Turso…")
        def work(force=False):
            try:
                c = db.copy_local_to_turso(url, tok, force=force)
                msg = f"Copied to Turso: {c['users']} accounts, {c['user_data']} lists."
            except db.UserError as e:
                if "already has accounts" in str(e):
                    self._later(lambda: messagebox.askyesno("ANIKIR", str(e).replace(" with --force", "") + "\n\nCopy anyway?")
                                and threading.Thread(target=work, args=(True,), daemon=True).start())
                    msg = "Turso already has accounts."
                else:
                    msg = str(e)
            except Exception as e:
                msg = f"Copy failed: {e}"
            self._later(lambda: self.db_msg.configure(text=msg))
        threading.Thread(target=work, daemon=True).start()

    def save_db(self):
        mode, url, tok = self._db_form()
        sync = bool(self.db_sync.get())
        if (mode == "turso" or sync) and (not url or not tok):
            self.db_msg.configure(text="Fill in the Turso address and key, or choose Local file without sync.")
            return
        if mode == db.MODE and url == config.TURSO_URL and tok == config.TURSO_TOKEN and sync == config.DB_SYNC:
            self.db_msg.configure(text="Nothing changed.")
            return
        if mode == "turso":
            what = "Accounts and lists will come from Turso."
        elif sync:
            what = ("Accounts and lists will come from the file on this PC, kept in sync with Turso both ways every "
                    "minute. The first sync joins the two: accounts and titles on either side are kept.")
        else:
            what = "Accounts and lists will come from the file on this PC."
        if not messagebox.askyesno("ANIKIR", "Save and restart the server now?\n\n" + what):
            return
        config.save_env(ANIKIR_DB=mode, ANIKIR_TURSO_URL=url, ANIKIR_TURSO_TOKEN=tok, ANIKIR_DB_SYNC=int(sync))
        self.log(f"Database set to {'Turso' if mode == 'turso' else 'the local file'}. Restarting…")
        self.restart()

    def _later(self, fn, *args):
        self.uiq.put((fn, args))

    def refresh_opencode(self):
        if self._oc_checking:
            return
        self._oc_checking = True

        def work():
            try:
                st = kir.status()
            except Exception as e:
                st = {"installed": False, "error": str(e)}
            self._later(self._apply_opencode, st)
        threading.Thread(target=work, daemon=True).start()

    def _apply_opencode(self, st):
        self._oc_checking = False
        self._oc_status = st
        if not st.get("installed"):
            txt, btn = "OpenCode isn't installed. Click Install OpenCode (needs Node.js), then Start.", "Start OpenCode"
        elif st.get("running"):
            txt, btn = f"Running. KIR is using {st.get('model') or 'the default model'} right now.", "Stop OpenCode"
        else:
            txt, btn = "Installed but not running. Start it so KIR can chat." + (f"\n{st['error']}" if st.get("error") else ""), "Start OpenCode"
        self.oc_lbl.configure(text=txt)
        ex = st.get("exhausted_until") or {}
        if hasattr(self, "ex_lbl"):
            self.ex_lbl.configure(text=("Out of usage, back automatically: " + ", ".join(
                f"{k.split('/', 1)[-1]} ({datetime.fromtimestamp(v).strftime('%H:%M') if v - time.time() < 86400 else datetime.fromtimestamp(v).strftime('%b %d')})"
                for k, v in sorted(ex.items(), key=lambda x: x[1]))) if ex else "All models available.")
        if hasattr(self, "rot_var"):
            self.rot_var.set(kir.ROTATIONS.get(st.get("rotation", "on_limit")))
        self.oc_btn.configure(text=btn, state="normal" if st.get("installed") else "disabled",
                              style="TButton" if st.get("running") else "Accent.TButton")
        self.oc_install.configure(state="disabled" if st.get("installed") else "normal")
        models = st.get("models") or []
        if models:
            self.model_box.configure(values=[m["label"] for m in models])
        self.model_var.set(st.get("model_label") or kir.current_model_label())

    def toggle_opencode(self):
        self.oc_btn.configure(state="disabled")
        def work():
            try:
                if kir.status().get("running"):
                    kir.stop()
                    self.log("OpenCode stopped.")
                else:
                    self.log("Starting OpenCode…")
                    kir.start(self.log)
                    self.log("OpenCode is ready.")
            except Exception as e:
                self.log(f"OpenCode: {e}")
            self._later(self.refresh_opencode)
        threading.Thread(target=work, daemon=True).start()

    def install_opencode(self):
        if not messagebox.askyesno("Install OpenCode", "Install OpenCode with npm (npm install -g opencode-ai)?\nThis downloads it from the npm registry."):
            return
        self.oc_install.configure(state="disabled")
        def work():
            try:
                kir.install(self.log)
                self.log("OpenCode installed.")
            except Exception as e:
                self.log(f"Install failed: {e}")
            self._later(self.refresh_opencode)
        threading.Thread(target=work, daemon=True).start()

    def on_rotation(self, _e=None):
        mode = next((k for k, v in kir.ROTATIONS.items() if v == self.rot_var.get()), "on_limit")
        kir.set_rotation(mode)
        self.log("KIR rotation: " + kir.ROTATIONS[mode].lower() + ".")
        self.refresh_opencode()

    def on_model(self, _e=None):
        label = self.model_var.get()
        for m in (self._oc_status or {}).get("models") or []:
            if m["label"] == label:
                kir.set_model(m["provider"], m["model"])
                self.log(f"KIR model set to {label}.")
        self.refresh_opencode()

    @staticmethod
    def _user_rows_now():
        rows = []
        for u in db.list_users():
            doc, _ = db.get_data(u["id"])
            n = len(doc.get("anime", [])) if doc else 0
            rows.append((str(u["id"]), (u["username"], u["display_name"], u.get("email") or "(none)", f"{n} titles" if doc else "empty",
                                        fmt_time(u["last_login"]), fmt_time(u["created"]))))
        return rows

    def refresh_users(self, rows=None):
        rows = self._user_rows_now() if rows is None else rows
        if rows == self._user_rows:
            return
        self._user_rows = rows
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for iid, values in rows:
            self.tree.insert("", "end", iid=iid, values=values)
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])
            self.tree.see(sel[0])

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("ANIKIR", "Select a user first.")
            return None
        return int(sel[0]), self.tree.item(sel[0])["values"]

    def add_user(self):
        d = UserDialog(self, "Add user", [("username", "Username", False), ("name", "Display name", False),
                                          ("email", "Email", False), ("password", "Password", True),
                                          ("password2", "Confirm password", True)])
        def check(v):
            if v["password"] != v["password2"]:
                return "The passwords don't match."
            try:
                db.validate_new_user(v["username"].strip(), v["password"])
                if db.email_taken(db.clean_email(v["email"])):
                    return "That email already has an account."
            except db.UserError as e:
                return str(e)
            return None
        d.validate = check
        self.wait_window(d)
        if not d.result:
            return
        try:
            db.create_user(d.result["username"], d.result["password"], d.result["name"], d.result["email"])
            self.log(f"Added user {d.result['username']}.")
        except db.UserError as e:
            messagebox.showerror("ANIKIR", str(e))
        self.refresh_users()

    def reset_pw(self):
        s = self._selected()
        if not s:
            return
        uid, vals = s
        d = UserDialog(self, f"New password for {vals[0]}", [("password", "Password", True), ("password2", "Confirm", True)])
        d.validate = lambda v: "The passwords don't match." if v["password"] != v["password2"] else (
            db.password_problem(v["password"]))
        self.wait_window(d)
        if d.result:
            db.set_password(uid, d.result["password"])
            self.log(f"Password reset for {vals[0]}. They'll need to sign in again.")

    def edit_email(self):
        s = self._selected()
        if not s:
            return
        uid, vals = s
        cur = str(vals[2]) if len(vals) > 2 and vals[2] != "(none)" else ""
        d = UserDialog(self, f"Email for {vals[0]}", [("email", "Email", False)])
        d.vars["email"].set(cur)
        def check(v):
            try:
                if db.email_taken(db.clean_email(v["email"]), uid):
                    return "That email already has an account."
            except db.UserError as e:
                return str(e)
            return None
        d.validate = check
        self.wait_window(d)
        if not d.result:
            return
        try:
            email = db.set_email(uid, d.result["email"])
            self.log(f"Email for {vals[0]} set to {email}.")
        except db.UserError as e:
            messagebox.showerror("ANIKIR", str(e))
        self.refresh_users()

    def rename_user(self):
        s = self._selected()
        if not s:
            return
        uid, vals = s
        name = simpledialog.askstring("Rename", f"Display name for {vals[0]}:", initialvalue=vals[1], parent=self)
        if name and name.strip():
            db.rename_user(uid, name)
            self.refresh_users()

    def del_user(self):
        s = self._selected()
        if not s:
            return
        uid, vals = s
        if messagebox.askyesno("Delete user", f"Delete {vals[0]} and their whole watch list?\nThis can't be undone.", icon="warning"):
            db.delete_user(uid)
            self.log(f"Deleted user {vals[0]}.")
            self.refresh_users()

    def log(self, msg):
        self.logq.put(f"{time.strftime('%H:%M:%S')}  {msg}")

    def _drain_log(self):
        lines = []
        while not self.logq.empty():
            lines.append(self.logq.get())
        if lines:
            self.logbox.configure(state="normal")
            self.logbox.insert("end", "\n".join(lines) + "\n")
            n = int(self.logbox.index("end-1c").split(".")[0])
            if n > 400:
                self.logbox.delete("1.0", f"{n - 400}.0")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        while not self.uiq.empty():
            fn, args = self.uiq.get()
            try:
                fn(*args)
            except tk.TclError:
                pass
        self.after(150, self._drain_log)

    def _check_update(self):
        if self._update_warned:
            return
        changed = [p.name for p, t in self._code_mtimes.items() if p.exists() and p.stat().st_mtime > t + 1]
        if changed:
            self._update_warned = True
            self.status_lbl.configure(text="● Update ready", fg=WARN)
            self.restart_btn.pack(side="right", padx=(0, 12))
            self.log("ANIKIR was updated (" + ", ".join(changed) + "). Press Restart to update to use the new version.")
            if messagebox.askyesno("ANIKIR update", "ANIKIR was updated.\n\nRestart now to use the new version? The server and "
                                   "OpenCode start again by themselves; people on the site are cut off for a few seconds.\n\n"
                                   "Choose No to restart later with the Restart to update button."):
                self.restart()

    def _tick(self):
        self._check_update()
        if self.server.running and not self._tick_busy:
            self._tick_busy = True

            def work():
                try:
                    rows = self._user_rows_now()
                except Exception:
                    rows = None
                self._later(self._tick_done, rows)
            threading.Thread(target=work, daemon=True).start()
        self.refresh_opencode()
        self._show_sync()
        self.after(5000, self._tick)

    def _tick_done(self, rows):
        self._tick_busy = False
        if rows is not None:
            self.refresh_users(rows)

    def bring_to_front(self):
        if self.state() in ("iconic", "withdrawn"):
            self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(400, lambda: self.attributes("-topmost", False))
        self.focus_force()
        self.log("ANIKIR is already open, so this window was brought to the front.")

    def _release_single(self):
        lock = getattr(self, "_single", None)
        self._single = None
        if lock:
            try:
                lock.close()
            except OSError:
                pass

    def on_close(self):
        if self.server.running and not messagebox.askyesno("ANIKIR", "Stop the server and close? People won't be able to open ANIKIR."):
            return
        self.server.stop()
        try:
            kir.stop()
        except Exception:
            pass
        self._release_single()
        self.destroy()


SINGLE_PORT = 47821


def _ring_open_window():
    try:
        with socket.create_connection(("127.0.0.1", SINGLE_PORT), timeout=1.5) as c:
            c.sendall(b"show")
            return c.recv(16) == b"ok"
    except OSError:
        return False


def _claim_single(wait=0.0):
    end = time.time() + wait
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", SINGLE_PORT))
            s.listen(4)
            return s
        except OSError:
            s.close()
            if time.time() >= end:
                return None
            time.sleep(0.25)


def _serve_single(lock, app):
    while True:
        try:
            c, _ = lock.accept()
        except OSError:
            return
        with c:
            try:
                c.settimeout(2)
                if c.recv(16) == b"show":
                    c.sendall(b"ok")
                    app._later(app.bring_to_front)
            except OSError:
                pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="ANIKIR Server window")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--restarted", action="store_true", help="opened by Restart to update")
    a, _ = ap.parse_known_args()
    lock = _claim_single(wait=15 if a.restarted else 0)
    if lock is None and not a.restarted and _ring_open_window():
        sys.exit(0)
    app = App(port=a.port, restarted=a.restarted)
    app._single = lock
    if lock:
        threading.Thread(target=_serve_single, args=(lock, app), daemon=True).start()
    app.mainloop()
