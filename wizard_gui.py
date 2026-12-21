"""Small step-by-step Tkinter wizard shared by the NRftW hotfix tools.

Backend contract (a dict):
  title, subtitle, about (text), links: [(label, url)]
  find_game() -> Path | None
  is_game_dir(path) -> bool
  setup_file: None | dict(label, pattern, find() -> Path | None, check(path) -> str | None (error))
  inspect(game, setup) -> dict(text, can_apply, can_restore, verify_hint)
  apply(game, setup, log, progress) ; restore(game, log)
  done_text
"""
import os
import queue
import threading
import traceback
import webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

PAD = 12


class Wizard(tk.Tk):
    def __init__(self, backend):
        super().__init__()
        self.b = backend
        self.title(backend['title'])
        self.geometry('720x520')
        self.minsize(640, 480)
        try:
            self.tk.call('tk', 'scaling', 1.25)
        except tk.TclError:
            pass
        style = ttk.Style(self)
        if 'vista' in style.theme_names():
            style.theme_use('vista')
        style.configure('H.TLabel', font=('Segoe UI', 15, 'bold'))
        style.configure('S.TLabel', font=('Segoe UI', 10), foreground='#555')
        self.q = queue.Queue()
        self.game = tk.StringVar(value=str(backend['find_game']() or ''))
        self.setup = tk.StringVar(value=str((backend['setup_file'] or {}).get('find', lambda: '')() or '') if backend['setup_file'] else '')
        self.mode = None
        self.busy = False

        head = ttk.Frame(self, padding=(PAD, PAD, PAD, 0)); head.pack(fill='x')
        ttk.Label(head, text=backend['title'], style='H.TLabel').pack(anchor='w')
        ttk.Label(head, text=backend['subtitle'], style='S.TLabel').pack(anchor='w')
        ttk.Separator(self).pack(fill='x', pady=(8, 0))
        self.body = ttk.Frame(self, padding=PAD); self.body.pack(fill='both', expand=True)
        ttk.Separator(self).pack(fill='x')
        nav = ttk.Frame(self, padding=PAD); nav.pack(fill='x')
        self.btn_back = ttk.Button(nav, text='< Назад', command=self.back)
        self.btn_next = ttk.Button(nav, text='Далее >', command=self.next)
        self.btn_close = ttk.Button(nav, text='Закрыть', command=self.on_close)
        self.btn_close.pack(side='right'); self.btn_next.pack(side='right', padx=6); self.btn_back.pack(side='right')
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.pages = [self.page_welcome, self.page_folder, self.page_action, self.page_run]
        self.idx = 0
        self.show()
        self.after(100, self.pump)

    # ------------------------------------------------------------------ navigation
    def clear(self):
        for w in self.body.winfo_children():
            w.destroy()

    def show(self):
        self.clear()
        self.pages[self.idx]()
        self.btn_back.state(['!disabled'] if 0 < self.idx < 3 else ['disabled'])

    def back(self):
        if self.idx > 0 and not self.busy:
            self.idx -= 1; self.show()

    def next(self):
        if self.busy:
            return
        if self.idx == 1 and not self.validate_folder():
            return
        if self.idx == 2 and not self.mode:
            messagebox.showinfo(self.b['title'], 'Выберите действие.'); return
        if self.idx < len(self.pages) - 1:
            self.idx += 1; self.show()

    def on_close(self):
        if self.busy and not messagebox.askyesno(self.b['title'], 'Идёт работа с файлами игры. Прервать нельзя без риска — всё равно закрыть?'):
            return
        self.destroy()

    # ------------------------------------------------------------------ pages
    def page_welcome(self):
        t = tk.Text(self.body, wrap='word', height=14, relief='flat', bg=self.cget('bg'), font=('Segoe UI', 10))
        t.insert('1.0', self.b['about']); t.configure(state='disabled'); t.pack(fill='both', expand=True)
        for label, url in self.b['links']:
            l = ttk.Label(self.body, text=label, foreground='#0a58ca', cursor='hand2', font=('Segoe UI', 10, 'underline'))
            l.pack(anchor='w', pady=2); l.bind('<Button-1>', lambda e, u=url: webbrowser.open(u))
        self.btn_next.configure(text='Далее >'); self.btn_next.state(['!disabled'])

    def page_folder(self):
        ttk.Label(self.body, text='Папка с игрой No Rest for the Wicked:').pack(anchor='w')
        row = ttk.Frame(self.body); row.pack(fill='x', pady=(2, 10))
        ttk.Entry(row, textvariable=self.game).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='Обзор...', command=self.browse_game).pack(side='left', padx=(6, 0))
        if self.b['setup_file']:
            sf = self.b['setup_file']
            ttk.Label(self.body, text=sf['label']).pack(anchor='w')
            row2 = ttk.Frame(self.body); row2.pack(fill='x', pady=(2, 10))
            ttk.Entry(row2, textvariable=self.setup).pack(side='left', fill='x', expand=True)
            ttk.Button(row2, text='Обзор...', command=self.browse_setup).pack(side='left', padx=(6, 0))
        ttk.Label(self.body, text='Папка определяется автоматически через Steam. Если не нашлась — укажите вручную.',
                  style='S.TLabel').pack(anchor='w')
        self.btn_next.configure(text='Далее >')

    def page_action(self):
        try:
            info = self.b['inspect'](Path(self.game.get()), Path(self.setup.get()) if self.setup.get() else None)
        except Exception as e:
            info = dict(text=f'Не удалось проверить игру: {e}', can_apply=False, can_restore=False, verify_hint=False)
        box = ttk.LabelFrame(self.body, text='Состояние', padding=8); box.pack(fill='x')
        ttk.Label(box, text=info['text'], justify='left', wraplength=640).pack(anchor='w')
        self.mode = None
        var = tk.StringVar(value='')

        def pick():
            self.mode = var.get()
        opts = ttk.Frame(self.body, padding=(0, 12)); opts.pack(fill='x')
        ra = ttk.Radiobutton(opts, text='Установить хотфикс', value='apply', variable=var, command=pick)
        rr = ttk.Radiobutton(opts, text='Откатить хотфикс (вернуть оригинальные файлы)', value='restore', variable=var, command=pick)
        ra.pack(anchor='w', pady=2); rr.pack(anchor='w', pady=2)
        if not info['can_apply']:
            ra.state(['disabled'])
        if not info['can_restore']:
            rr.state(['disabled'])
        if info['can_apply']:
            var.set('apply'); self.mode = 'apply'
        elif info['can_restore']:
            var.set('restore'); self.mode = 'restore'
        if info.get('verify_hint'):
            ttk.Button(self.body, text='Открыть «Проверить целостность файлов» в Steam',
                       command=lambda: os.startfile('steam://validate/1371980')).pack(anchor='w', pady=(6, 0))
        self.btn_next.configure(text='Начать')
        self.btn_next.state(['!disabled'] if (info['can_apply'] or info['can_restore']) else ['disabled'])

    def page_run(self):
        self.status = ttk.Label(self.body, text='Подготовка...'); self.status.pack(anchor='w')
        self.pb = ttk.Progressbar(self.body, maximum=1000); self.pb.pack(fill='x', pady=6)
        frame = ttk.Frame(self.body); frame.pack(fill='both', expand=True)
        self.logbox = tk.Text(frame, height=14, wrap='word', font=('Consolas', 9))
        sb = ttk.Scrollbar(frame, command=self.logbox.yview); self.logbox.configure(yscrollcommand=sb.set)
        self.logbox.pack(side='left', fill='both', expand=True); sb.pack(side='right', fill='y')
        self.btn_next.state(['disabled']); self.btn_back.state(['disabled'])
        self.busy = True
        threading.Thread(target=self.worker, daemon=True).start()

    # ------------------------------------------------------------------ work
    def worker(self):
        log = lambda m: self.q.put(('log', str(m)))
        prog = lambda d, t, label=None: self.q.put(('prog', (d / t if t else 0, label)))
        try:
            g = Path(self.game.get())
            if self.mode == 'apply':
                self.b['apply'](g, Path(self.setup.get()) if self.setup.get() else None, log, prog)
                self.q.put(('done', self.b['done_text']))
            else:
                self.b['restore'](g, log)
                self.q.put(('done', 'Хотфикс откачен, оригинальные файлы возвращены.'))
        except Exception as e:
            self.q.put(('log', ''.join(traceback.format_exception_only(type(e), e)).strip()))
            self.q.put(('fail', str(e)))

    def pump(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == 'log':
                    self.logbox.insert('end', val + '\n'); self.logbox.see('end')
                elif kind == 'prog':
                    frac, label = val
                    self.pb['value'] = max(0, min(1000, int(frac * 1000)))
                    if label:
                        self.status.configure(text=label)
                elif kind in ('done', 'fail'):
                    self.busy = False
                    self.pb['value'] = 1000 if kind == 'done' else self.pb['value']
                    self.status.configure(text='Готово' if kind == 'done' else 'Ошибка')
                    self.btn_close.configure(text='Готово' if kind == 'done' else 'Закрыть')
                    (messagebox.showinfo if kind == 'done' else messagebox.showerror)(self.b['title'], val)
        except queue.Empty:
            pass
        self.after(100, self.pump)

    # ------------------------------------------------------------------ helpers
    def browse_game(self):
        d = filedialog.askdirectory(title='Папка NoRestForTheWicked', initialdir=self.game.get() or None)
        if d:
            self.game.set(d)

    def browse_setup(self):
        f = filedialog.askopenfilename(title=self.b['setup_file']['label'], filetypes=[('exe', '*.exe'), ('все файлы', '*.*')])
        if f:
            self.setup.set(f)

    def validate_folder(self):
        g = self.game.get().strip().strip('"')
        if not g or not self.b['is_game_dir'](Path(g)):
            messagebox.showerror(self.b['title'], 'В этой папке не найдена игра (NoRestForTheWicked.exe).'); return False
        if self.b['setup_file']:
            err = self.b['setup_file']['check'](Path(self.setup.get().strip().strip('"'))) if self.setup.get().strip() else 'Укажите файл установщика.'
            if err:
                messagebox.showerror(self.b['title'], err); return False
        return True


def run_audio_wizard():
    import nrftw_recastdub_audiofix as A

    def check_setup(p):
        try:
            pcks, _ = A.open_setup_exe(p)
            for x in pcks:
                x.close()
            return None
        except Exception as e:
            return f'Это не подходящий установщик Recast Dub:\n{e}'

    def inspect(game, setup):
        state, _ = A.hotfix_state(game)
        kind, info = A.diagnose(game)
        lines = [f'Игра: {game}', f'Сборка Steam: {A.steam_build_id(game) or "?"}',
                 'Хотфикс: ' + {'none': 'не установлен', 'applied': 'установлен',
                                'stale': 'был установлен, но Steam обновил файлы — установите заново'}[state]]
        verify = False
        can_apply = True
        if kind == 'ok':
            lines.append('Звуковые файлы: оригинальные файлы беты (Wwise 2025) — можно ставить хотфикс.')
        elif kind == 'dub_installed':
            lines.append('Звуковые файлы: поверх беты установлен обычный дубляж Recast Dub, поэтому в игре нет звука.\n'
                         'Сначала верните оригинальные файлы: Steam → ПКМ по игре → Свойства → Установленные файлы → '
                         '«Проверить целостность файлов игры» (кнопка ниже), затем запустите мастер снова.')
            verify = True; can_apply = False
        elif kind == 'old_game':
            lines.append(f'Звуковые файлы: {info}. Хотфикс не нужен — используйте обычный установщик Recast Dub.')
            can_apply = False
        else:
            lines.append(f'Звуковые файлы: {info}'); can_apply = False
        if state == 'applied':
            can_apply = True  # reinstall
        if A.game_running():
            lines.append('\nИгра запущена — закройте её.'); can_apply = False
        return dict(text='\n'.join(lines), can_apply=can_apply, can_restore=state != 'none' and not A.game_running(),
                    verify_hint=verify)

    def apply(game, setup, log, prog):
        A.set_ui(log, lambda d, t, label=None: prog(d, t, label))
        if A.game_running():
            raise A.HotfixError('игра запущена — закройте её')
        state, _ = A.hotfix_state(game)
        if state == 'applied':
            log('Хотфикс уже установлен — откатываю старую версию...'); A.restore(game)
        elif state == 'stale':
            log('Steam обновил файлы после прошлой установки — старый бэкап удалён.'); A.drop_stale_backup(game)
        kind, info = A.diagnose(game)
        if kind != 'ok':
            raise A.HotfixError(info or 'файлы игры не подходят для хотфикса')
        pcks, manifest = A.open_setup_exe(setup)
        log(f'Дубляж: {setup.name} (Recast Dub v{manifest.get("version", "?")})')
        try:
            A.plan_and_apply(game, pcks)
        finally:
            for p in pcks:
                p.close()

    def restore(game, log):
        A.set_ui(log, None)
        A.restore(game)
        log('Готово.')

    backend = dict(
        title='Recast Dub — Beta AudioFix',
        subtitle=f'Неофициальный хотфикс озвучки Recast Dub для беты No Rest for the Wicked — v{A.VERSION}',
        about=('Если поставить русскую озвучку Recast Dub на бета-версию No Rest for the Wicked, в игре пропадает '
               'весь звук: дубляж собран под старую версию игры (Wwise 2022), а бета перешла на Wwise 2025.\n\n'
               'Этот хотфикс берёт оригинальные звуковые файлы беты и переносит в них только русские реплики '
               'из установщика Recast Dub. Сам дубляж в хотфиксе не содержится — нужен ваш файл '
               'RecastDub_NoRestForTheWicked_Setup.exe.\n\n'
               'Порядок:\n'
               '  1. Если вы уже ставили дубляж установщиком — сделайте в Steam «Проверить целостность файлов».\n'
               '  2. Закройте игру и пройдите шаги мастера.\n'
               '  3. После обновления беты — повторите.\n\n'
               'Хотфикс делает резервную копию и откатывается одной кнопкой.'),
        links=[('Оригинальный дубляж Recast Dub (Boosty)', A.ORIGINAL_URL),
               ('Исходный код и инструкция (GitHub)', 'https://github.com/Tkolin/nrftw-recastdub-beta-audiofix')],
        find_game=lambda: (A.find_game_dirs() or [None])[0],
        is_game_dir=A.is_game_dir,
        setup_file=dict(label='Файл установщика RecastDub_NoRestForTheWicked_Setup.exe:',
                        find=lambda: _find_setup(A), check=check_setup),
        inspect=inspect, apply=apply, restore=restore,
        done_text='Готово! Русская озвучка установлена на бету. Можно запускать игру.',
    )
    Wizard(backend).mainloop()
    return 0


def _find_setup(A):
    import sys as _s
    here = Path(_s.executable if getattr(_s, 'frozen', False) else __file__).resolve().parent
    for d in (here, Path.cwd(), Path.home() / 'Downloads'):
        for c in sorted(d.glob('RecastDub*Setup*.exe')):
            try:
                with open(c, 'rb') as f:
                    f.seek(-8, 2)
                    if f.read(8) == A.TRAILER_MAGIC:
                        return c
            except OSError:
                pass
    return None
