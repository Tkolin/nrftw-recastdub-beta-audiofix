"""
NRftW Recast Dub — Beta Hotfix
==============================

Неофициальный хотфикс русской озвучки Recast Dub для бета-версии No Rest for the Wicked.

Проблема: пакет Recast Dub собран под сборку игры на Wwise 2022 (банки версии 145). Бета перешла на
Wwise 2025 (банки версии 172). Установщик дубляжа целиком заменяет звуковые пакеты .pck, бета не может
загрузить старые банки, и в игре пропадает весь звук.

Решение: хотфикс оставляет банки и пакеты самой беты и переносит в них из дубляжа только
русские реплики (PCM-дорожки), переключая ссылающиеся на них звуки (CAkSound) на PCM-кодек и тот же
способ хранения (в банке / prefetch / стрим), что был в дубляже. Остальной звук не трогается.

Источник дубляжа — оригинальный RecastDub_NoRestForTheWicked_Setup.exe: данные читаются прямо из него,
ничего не распаковывается. В хотфиксе нет ни аудио дубляжа, ни файлов игры.

Оригинальный дубляж: https://boosty.to/recastdub/posts/9577c2b8-d397-4c07-ad22-f1a4adeea9d0

Использование:
  без аргументов                 — интерактивное меню
  apply   [--game DIR] [--setup EXE | --dub-dir DIR] [--yes]
  restore [--game DIR] [--yes]
  status  [--game DIR] [--setup EXE]
"""
import argparse
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

VERSION = '1.0.0'
APP_ID = '1371980'
GAME_EXE = 'NoRestForTheWicked.exe'
ORIGINAL_URL = 'https://boosty.to/recastdub/posts/9577c2b8-d397-4c07-ad22-f1a4adeea9d0'
REL_PACKAGES = Path('NoRestForTheWicked_Data/StreamingAssets/Audio/GeneratedSoundBanks/Windows/Packages')
BACKUP_DIR = '_recast_beta_hotfix_backup'
DUB_INSTALLER_BACKUP = '_recast_dub_backup'
TRAILER_MAGIC = b'RDUBPAK1'
PCM = 0x00010001
PCM_TAGS = (0x0001, 0xFFFE)
SUPPORTED_BANK = 172
ALIGN = 16


class HotfixError(Exception):
    pass


_UI = dict(log=lambda m: print(m, flush=True), prog=None)


def set_ui(log=None, prog=None):
    if log:
        _UI['log'] = log
    _UI['prog'] = prog


def log(msg=''):
    _UI['log'](msg)


def fmt_size(n):
    return f'{n / 2**30:.2f} ГБ' if n >= 2**30 else f'{n / 2**20:.0f} МБ'


# ====================================================================== AKPK packages
class Pck:
    """Wwise file package (AKPK v1, 32-bit ids). `base` = offset of the package inside a larger file."""

    def __init__(self, path, base=0, name=None):
        self.path = str(path)
        self.base = base
        self.name = name or Path(path).name
        self.f = open(path, 'rb')
        self.f.seek(base)
        hdr = self.f.read(8)
        if hdr[:4] != b'AKPK':
            raise HotfixError(f'{self.name}: это не Wwise-пакет (нет сигнатуры AKPK)')
        hsize = struct.unpack('<I', hdr[4:])[0]
        h = self.f.read(hsize)
        if len(h) != hsize:
            raise HotfixError(f'{self.name}: файл обрезан')
        self.ver, lm, bl, sl, el = struct.unpack_from('<5I', h, 0)
        self.langmap = h[20:20 + lm]
        p = 20 + lm
        self.banks = self._lut(h, p, bl); p += bl
        self.stm = self._lut(h, p, sl); p += sl
        self.ext_raw = h[p:p + el]
        if el >= 4 and struct.unpack_from('<I', h, p)[0] != 0:
            raise HotfixError(f'{self.name}: внешние файлы в пакете не поддерживаются')
        n = struct.unpack_from('<I', self.langmap, 0)[0] if len(self.langmap) >= 4 else 0
        if n != 1 or self.langmap[12:20] != 's\0f\0x\0\0\0'.encode('latin-1'):
            raise HotfixError(f'{self.name}: неожиданная таблица языков')
        for e in self.banks + self.stm:
            if e['block'] != 1 or e['lang'] != 0:
                raise HotfixError(f'{self.name}: неподдерживаемый формат записи (block/lang)')

    def _lut(self, h, off, size):
        n = struct.unpack_from('<I', h, off)[0]
        if size != 4 + 20 * n:
            raise HotfixError(f'{self.name}: неподдерживаемый формат таблицы файлов')
        out = []
        for i in range(n):
            fid, bs, sz, sb, lang = struct.unpack_from('<5I', h, off + 4 + 20 * i)
            out.append(dict(id=fid, block=bs, size=sz, start=sb, lang=lang))
        return out

    def offset(self, e):
        return self.base + e['start'] * e['block']

    def read(self, e):
        self.f.seek(self.offset(e))
        d = self.f.read(e['size'])
        if len(d) != e['size']:
            raise HotfixError(f'{self.name}: файл обрезан')
        return d

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def write_pck(dst, langmap, ext_raw, ver, banks, stms, progress=None):
    """banks/stms: dict(id, lang, src) with src = ('bytes', b) | ('file', path, offset, size)."""
    banks = sorted(banks, key=lambda e: (e['id'], e['lang']))
    stms = sorted(stms, key=lambda e: (e['id'], e['lang']))
    ext = ext_raw if ext_raw else struct.pack('<I', 0)
    bl, sl = 4 + 20 * len(banks), 4 + 20 * len(stms)
    hsize = 20 + len(langmap) + bl + sl + len(ext)

    def size_of(e):
        return len(e['src'][1]) if e['src'][0] == 'bytes' else e['src'][3]

    pos = 8 + hsize
    for e in banks + stms:
        pos = (pos + ALIGN - 1) // ALIGN * ALIGN
        e['off'] = pos
        pos += size_of(e)
    if pos > 0xFFFFFFFF:
        raise HotfixError(f'{Path(dst).name}: пакет превысил бы 4 ГБ')
    total = pos

    def lut(lst):
        b = bytearray(struct.pack('<I', len(lst)))
        for e in lst:
            b += struct.pack('<5I', e['id'], 1, size_of(e), e['off'], e['lang'])
        return bytes(b)

    header = (b'AKPK' + struct.pack('<I', hsize) + struct.pack('<5I', ver, len(langmap), bl, sl, len(ext))
              + langmap + lut(banks) + lut(stms) + ext)
    handles = {}
    try:
        with open(dst, 'wb') as out:
            out.write(header)
            for e in banks + stms:
                cur = out.tell()
                if cur < e['off']:
                    out.write(b'\0' * (e['off'] - cur))
                if e['src'][0] == 'bytes':
                    out.write(e['src'][1])
                else:
                    _, path, off, size = e['src']
                    fh = handles.get(path) or handles.setdefault(path, open(path, 'rb'))
                    fh.seek(off)
                    left = size
                    while left:
                        chunk = fh.read(min(left, 8 << 20))
                        if not chunk:
                            raise HotfixError(f'неожиданный конец файла {path}')
                        out.write(chunk)
                        left -= len(chunk)
                if progress:
                    progress(out.tell(), total)
    finally:
        for fh in handles.values():
            fh.close()


# ====================================================================== soundbanks
class Bank:
    def __init__(self, data):
        self.data = bytearray(data)
        self.chunks = []
        o = 0
        while o + 8 <= len(data):
            tag = bytes(data[o:o + 4]); sz = struct.unpack_from('<I', data, o + 4)[0]
            self.chunks.append((tag, o + 8, sz)); o += 8 + sz
        if o != len(data) or not self.chunks or self.chunks[0][0] != b'BKHD':
            raise HotfixError('повреждённый саундбанк')
        self.ver = struct.unpack_from('<I', data, 8)[0]
        self.bank_id = struct.unpack_from('<I', data, 12)[0]

    def chunk(self, tag):
        for t, o, s in self.chunks:
            if t == tag:
                return o, s
        return None

    def media(self):
        """{media id: (offset in bank, size)} from DIDX/DATA."""
        di, da = self.chunk(b'DIDX'), self.chunk(b'DATA')
        if not di:
            return {}
        if not da:
            raise HotfixError('саундбанк: DIDX без DATA')
        o, s = di; out = {}
        for i in range(0, s, 12):
            mid, off, ln = struct.unpack_from('<III', self.data, o + i)
            if off + ln > da[1]:
                raise HotfixError('саундбанк: запись DIDX за пределами DATA')
            out[mid] = (da[0] + off, ln)
        return out

    def _layout(self):
        # CAkSound: id, pluginID, streamType, sourceID, [cacheID (v>150)], inMemoryMediaSize, sourceBits
        if self.ver > 150:
            return dict(plug=4, st=8, src=9, mem=17, bits=21)
        return dict(plug=4, st=8, src=9, mem=13, bits=17)

    def sounds(self):
        h = self.chunk(b'HIRC')
        if not h:
            return []
        o, s = h; L = self._layout(); d = self.data
        n = struct.unpack_from('<I', d, o)[0]; p = o + 4; out = []
        for _ in range(n):
            t = d[p]; sz = struct.unpack_from('<I', d, p + 1)[0]; b = p + 5
            if t == 2:
                out.append(dict(pos=b, oid=struct.unpack_from('<I', d, b)[0],
                                plug=struct.unpack_from('<I', d, b + L['plug'])[0], st=d[b + L['st']],
                                src=struct.unpack_from('<I', d, b + L['src'])[0],
                                mem=struct.unpack_from('<I', d, b + L['mem'])[0], bits=d[b + L['bits']]))
            p = b + sz
        if p != o + s:
            raise HotfixError('саундбанк: не удалось разобрать HIRC')
        return out

    def patch_sound(self, snd, plug, st, mem, bits):
        L = self._layout(); b = snd['pos']
        struct.pack_into('<I', self.data, b + L['plug'], plug)
        self.data[b + L['st']] = st
        struct.pack_into('<I', self.data, b + L['mem'], mem)
        self.data[b + L['bits']] = bits

    def rebuild_media(self, replace, remove):
        """replace: {id: bytes} (replace or add); remove: set of ids. Returns new bank bytes."""
        cur = self.media()
        entries = []
        for mid in cur:
            if mid in replace:
                entries.append((mid, replace[mid]))
            elif mid not in remove:
                o, ln = cur[mid]; entries.append((mid, bytes(self.data[o:o + ln])))
        for mid, blob in replace.items():
            if mid not in cur:
                entries.append((mid, blob))
        entries.sort(key=lambda x: x[0])  # Wwise binary-searches DIDX
        didx, data = bytearray(), bytearray()
        for i, (mid, blob) in enumerate(entries):
            if i:
                data += b'\0' * ((-len(data)) % ALIGN)
            didx += struct.pack('<III', mid, len(data), len(blob))
            data += blob
        media_chunks = (b'DIDX' + struct.pack('<I', len(didx)) + didx
                        + b'DATA' + struct.pack('<I', len(data)) + data) if entries else b''
        out = bytearray()
        placed = False
        for tag, o, s in self.chunks:
            if tag in (b'DIDX', b'DATA'):
                if not placed:
                    out += media_chunks; placed = True
                continue
            out += self.data[o - 8:o + s]
            if tag == b'BKHD' and not self.chunk(b'DIDX'):
                out += media_chunks; placed = True
        return bytes(out)


# ====================================================================== dub source
def _wem_codec(path, off, size):
    with open(path, 'rb') as f:
        f.seek(off); head = f.read(min(size, 512))
    if head[:4] != b'RIFF':
        return None
    i = head.find(b'fmt ')
    return struct.unpack_from('<H', head, i + 8)[0] if i >= 0 else None


def _read_blob(loc):
    path, off, size = loc
    with open(path, 'rb') as f:
        f.seek(off); d = f.read(size)
    if len(d) != size:
        raise HotfixError(f'неожиданный конец файла {path}')
    return d


class _Slice(io.RawIOBase):
    def __init__(self, f, off, length):
        self.f, self.off, self.len, self.p = f, off, length, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.p

    def seek(self, o, w=0):
        self.p = max(0, min(self.len, o if w == 0 else (self.p + o if w == 1 else self.len + o)))
        return self.p

    def readinto(self, b):
        self.f.seek(self.off + self.p)
        d = self.f.read(min(len(b), self.len - self.p))
        b[:len(d)] = d; self.p += len(d)
        return len(d)


def open_setup_exe(exe):
    """Locate the dub .pck files stored inside the Recast Dub Setup.exe. Returns (list of Pck, info)."""
    exe = Path(exe)
    with open(exe, 'rb') as f:
        f.seek(0, 2); sz = f.tell()
        if sz < 24:
            raise HotfixError(f'{exe.name}: это не установщик Recast Dub')
        f.seek(sz - 24); t = f.read(24)
        if t[16:] != TRAILER_MAGIC:
            raise HotfixError(f'{exe.name}: это не установщик Recast Dub (нет встроенного пакета)')
        off, ln = struct.unpack('<QQ', t[:16])
        if off + ln + 24 != sz:
            raise HotfixError(f'{exe.name}: встроенный пакет повреждён или файл скачан не полностью')
        z = zipfile.ZipFile(io.BufferedReader(_Slice(f, off, ln)))
        manifest = json.loads(z.read('manifest.json').decode('utf-8'))
        sizes = {Path(x['path'].replace('\\', '/')).as_posix().lower(): x for x in manifest.get('files', [])}
        found = []
        for zi in z.infolist():
            name = zi.filename
            if not name.lower().startswith('files/') or not name.lower().endswith('.pck'):
                continue
            if zi.compress_type != zipfile.ZIP_STORED:
                raise HotfixError(f'{name}: сжатые файлы в установщике не поддерживаются')
            f.seek(off + zi.header_offset)
            lh = f.read(30)
            if lh[:4] != b'PK\x03\x04':
                raise HotfixError('встроенный пакет повреждён')
            n, m = struct.unpack_from('<HH', lh, 26)
            data_off = off + zi.header_offset + 30 + n + m
            rel = name[len('files/'):]
            exp = sizes.get(rel.lower())
            if exp and int(exp.get('size', -1)) != zi.file_size:
                raise HotfixError(f'{rel}: размер не совпадает с манифестом')
            found.append((rel, data_off, zi.file_size))
    if not found:
        raise HotfixError(f'{exe.name}: в установщике нет звуковых пакетов')
    pcks = [Pck(exe, data_off, name=Path(rel).name) for rel, data_off, _ in sorted(found)]
    return pcks, manifest


def open_dub_dir(d):
    pcks = [Pck(p) for p in sorted(Path(d).rglob('*.pck'))]
    if not pcks:
        raise HotfixError(f'в папке {d} нет .pck файлов')
    return pcks, {}


def index_dub(pcks):
    """Build {media id: decision} for every dubbed (PCM) source in the dub packages.
    decision = dict(mode 0/1/2, blob (path, off, size) | None, mem, bits, stm (path, off, size) | None)."""
    recs, blobs, stm = {}, {}, {}
    for p in pcks:
        for e in p.stm:
            stm.setdefault(e['id'], (p.path, p.offset(e), e['size']))
        for be in p.banks:
            bank = Bank(p.read(be))
            med = bank.media()
            for mid, (o, ln) in med.items():
                blobs.setdefault(mid, []).append((p.path, p.offset(be) + o, ln))
            for snd in bank.sounds():
                if snd['plug'] != PCM:
                    continue
                same = med.get(snd['src'])
                loc = (p.path, p.offset(be) + same[0], same[1]) if same else None
                recs.setdefault(snd['src'], []).append((snd, loc))

    def is_pcm(loc):
        return loc is not None and _wem_codec(*loc) in PCM_TAGS

    decisions, bad = {}, 0
    for src, lst in recs.items():
        s_loc = stm.get(src)
        if not is_pcm(s_loc):
            s_loc = None
        full = next((loc for snd, loc in lst if snd['st'] == 0 and is_pcm(loc)), None)
        pref = next((loc for snd, loc in lst if snd['st'] == 1 and loc), None)
        if not full and not s_loc:  # media may live in another (media-only) bank
            cands = [l for l in blobs.get(src, []) if is_pcm(l)]
            full = max(cands, key=lambda l: l[2]) if cands else None
        main = lst[0][0]
        if main['st'] == 0 and full:
            d = dict(mode=0, blob=full, mem=full[2])
        elif main['st'] == 1 and pref and s_loc:
            d = dict(mode=1, blob=pref, mem=pref[2])
        elif s_loc:
            d = dict(mode=2, blob=None, mem=main['mem'] if main['st'] == 2 else 0)
        elif full:
            d = dict(mode=0, blob=full, mem=full[2])
        else:
            bad += 1
            continue
        d['bits'] = main['bits'] if d['mode'] == 1 else main['bits'] & ~0x02
        d['stm'] = s_loc if d['mode'] in (1, 2) else None
        decisions[src] = d
    return decisions, bad


# ====================================================================== game state
def find_game_dirs():
    roots = []
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam'),
                          (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam')):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for val in ('SteamPath', 'InstallPath'):
                        try:
                            roots.append(Path(winreg.QueryValueEx(k, val)[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    roots += [Path(r'C:\Program Files (x86)\Steam'), Path(r'C:\Program Files\Steam')]
    libs = []
    for r in roots:
        vdf = r / 'steamapps' / 'libraryfolders.vdf'
        if (r / 'steamapps').is_dir() and r not in libs:
            libs.append(r)
        if vdf.is_file():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding='utf-8', errors='ignore')):
                lp = Path(m.group(1).replace('\\\\', '\\'))
                if lp not in libs:
                    libs.append(lp)
    out = []
    for lib in libs:
        acf = lib / 'steamapps' / f'appmanifest_{APP_ID}.acf'
        if acf.is_file():
            m = re.search(r'"installdir"\s+"([^"]+)"', acf.read_text(encoding='utf-8', errors='ignore'))
            if m:
                g = lib / 'steamapps' / 'common' / m.group(1)
                if is_game_dir(g) and g not in out:
                    out.append(g)
    return out


def is_game_dir(g):
    return (Path(g) / GAME_EXE).is_file() and (Path(g) / REL_PACKAGES).is_dir()


def steam_build_id(game):
    acf = Path(game).parent.parent / f'appmanifest_{APP_ID}.acf'
    if acf.is_file():
        m = re.search(r'"buildid"\s+"(\d+)"', acf.read_text(encoding='utf-8', errors='ignore'))
        return m.group(1) if m else None
    return None


def game_running():
    try:
        r = subprocess.run(['tasklist', '/FI', f'IMAGENAME eq {GAME_EXE}', '/NH'], capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return GAME_EXE.lower().encode() in (r.stdout or b'').lower()
    except OSError:
        return False


def bank_versions(path):
    with Pck(path) as p:
        out = set()
        for be in p.banks:
            p.f.seek(p.offset(be) + 8)
            out.add(struct.unpack('<I', p.f.read(4))[0])
        return out


def read_journal(game):
    j = Path(game) / BACKUP_DIR / 'hotfix.json'
    if j.is_file():
        try:
            return json.loads(j.read_text(encoding='utf-8'))
        except ValueError:
            raise HotfixError(f'повреждён журнал {j}. Удалите папку {BACKUP_DIR} и проверьте целостность файлов в Steam.')
    return None


def write_journal(game, journal):
    root = Path(game) / BACKUP_DIR
    root.mkdir(exist_ok=True)
    tmp = root / 'hotfix.json.tmp'
    tmp.write_text(json.dumps(journal, indent=1, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, root / 'hotfix.json')


def hotfix_state(game):
    """'none' | 'applied' | 'stale' (Steam replaced patched files after the hotfix)."""
    j = read_journal(game)
    if not j:
        return 'none', None
    files = j.get('files', [])
    applied = [e for e in files if (Path(game) / e['path']).is_file()
               and (Path(game) / e['path']).stat().st_size == e['patched_size']]
    if files and len(applied) == len(files):
        return 'applied', j
    return 'stale', j


def diagnose(game):
    """Return (kind, details). kind: 'ok' | 'dub_installed' | 'old_game' | 'unsupported'."""
    pk = Path(game) / REL_PACKAGES
    main, ref = pk / 'Main.pck', pk / 'Combat.pck'
    if not main.is_file() or not ref.is_file():
        return 'unsupported', 'не найдены звуковые пакеты игры (Main.pck / Combat.pck)'
    vm, vr = bank_versions(main), bank_versions(ref)
    if vr == {SUPPORTED_BANK} and vm == {SUPPORTED_BANK}:
        return 'ok', ''
    if vr == {SUPPORTED_BANK} and vm != {SUPPORTED_BANK}:
        return 'dub_installed', f'игра на банках v{SUPPORTED_BANK}, а в Main.pck лежат банки v{min(vm)} из дубляжа'
    if vr and max(vr) < SUPPORTED_BANK:
        return 'old_game', f'у игры банки v{max(vr)} — это не бета на Wwise 2025'
    return 'unsupported', f'неизвестная версия банков игры: {sorted(vr)}'


# ====================================================================== apply / restore
def plan_and_apply(game, dub_pcks, dry=False):
    game = Path(game); pk_dir = game / REL_PACKAGES
    log('Анализ пакетов дубляжа...')
    dec, bad = index_dub(dub_pcks)
    if not dec:
        raise HotfixError('в установщике не найдено ни одной реплики дубляжа')
    log(f'  реплик дубляжа: {len(dec)}' + (f' (без данных: {bad})' if bad else ''))

    log('Анализ пакетов игры...')
    pcks = sorted(pk_dir.rglob('*.pck'))
    used, ref_by, stm_have = set(), {}, set()
    for path in pcks:
        with Pck(path, name=str(path.relative_to(pk_dir))) as p:
            stm_have.update(e['id'] for e in p.stm)
            for be in p.banks:
                bank = Bank(p.read(be))
                for snd in bank.sounds():
                    if snd['src'] in dec:
                        if bank.ver != SUPPORTED_BANK:
                            raise HotfixError(f'{p.name}: банк версии {bank.ver} не поддерживается')
                        used.add(snd['src']); ref_by.setdefault(snd['src'], set()).add(path)
    if not used:
        raise HotfixError('в игре не найдено ни одной реплики из дубляжа — несовместимая версия?')
    log(f'  реплик, найденных в этой сборке игры: {len(used)} из {len(dec)}')

    plans = {}
    for path in pcks:
        with Pck(path, name=str(path.relative_to(pk_dir))) as p:
            bank_bytes = {}
            for be in p.banks:
                bank = Bank(p.read(be))
                if bank.ver != SUPPORTED_BANK:
                    continue
                n = 0
                replace, remove = {}, set()
                for snd in bank.sounds():
                    d = dec.get(snd['src'])
                    if d and snd['src'] in used:
                        bank.patch_sound(snd, PCM, d['mode'], d['mem'], d['bits']); n += 1
                        if d['mode'] in (0, 1):
                            replace[snd['src']] = None
                for mid in bank.media():
                    if mid in used:
                        if dec[mid]['mode'] == 2:
                            remove.add(mid)
                        else:
                            replace[mid] = None
                if n or replace or remove:
                    replace = {mid: _read_blob(dec[mid]['blob']) for mid in replace}
                    bank_bytes[be['id']] = bank.rebuild_media(replace, remove)
            ids = {e['id'] for e in p.stm}
            rep = {i for i in ids if i in used and dec[i]['stm']}
            add = sorted(s for s in used if dec[s]['stm'] and path in ref_by[s] and s not in stm_have)
            if bank_bytes or rep or add:
                plans[path] = dict(banks=bank_bytes, rep=rep, add=add)
    missing = [s for s in used if dec[s]['stm'] and s not in stm_have and not any(s in pl['add'] for pl in plans.values())]
    if missing:
        raise HotfixError(f'внутренняя ошибка: нет стрима для {len(missing)} реплик')
    log(f'  будет пересобрано пакетов: {len(plans)}')
    if dry:
        for path, pl in plans.items():
            log(f'    {path.relative_to(pk_dir)}: банков {len(pl["banks"])}, стримов {len(pl["rep"]) + len(pl["add"])}')
        return

    need = sum(path.stat().st_size for path in plans) * 2 + (512 << 20)
    free = shutil.disk_usage(pk_dir).free
    if free < need:
        raise HotfixError(f'мало места на диске: свободно {fmt_size(free)}, нужно около {fmt_size(need)}')

    journal = dict(tool_version=VERSION, build_id=steam_build_id(game), files=[])
    for i, (path, pl) in enumerate(plans.items(), 1):
        rel = path.relative_to(game).as_posix()
        tmp = path.with_name(path.name + '.hotfix_tmp')
        with Pck(path) as p:
            banks = [dict(id=e['id'], lang=e['lang'],
                          src=('bytes', pl['banks'][e['id']]) if e['id'] in pl['banks'] else ('file', p.path, p.offset(e), e['size']))
                     for e in p.banks]
            stms = [dict(id=e['id'], lang=e['lang'],
                         src=('file',) + dec[e['id']]['stm'] if e['id'] in pl['rep'] else ('file', p.path, p.offset(e), e['size']))
                    for e in p.stm]
            stms += [dict(id=s, lang=0, src=('file',) + dec[s]['stm']) for s in pl['add']]
            last = [-1]

            def prog(done, total, name=path.name):
                if _UI['prog']:
                    _UI['prog'](i - 1 + done / total, len(plans), f'Запись {name} ({i}/{len(plans)})')
                    return
                pct = done * 100 // total
                if pct >= last[0] + 5:
                    last[0] = pct
                    print(f'\r  [{i}/{len(plans)}] {name}: {pct}%   ', end='', flush=True)
            try:
                write_pck(tmp, p.langmap, p.ext_raw, p.ver, banks, stms, prog)
                Pck(tmp).close()
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        if not _UI['prog']:
            print()
        bak = game / BACKUP_DIR / rel
        bak.parent.mkdir(parents=True, exist_ok=True)
        journal['files'].append(dict(path=rel, original_size=path.stat().st_size, patched_size=tmp.stat().st_size))
        write_journal(game, journal)  # journal first, then swap
        os.replace(path, bak)
        os.replace(tmp, path)
    log('Проверка результата...')
    verify(game)


def verify(game):
    pk = Path(game) / REL_PACKAGES
    stm, errors, pcm = {}, 0, 0
    pcks = sorted(pk.rglob('*.pck'))
    for path in pcks:
        with Pck(path) as p:
            for e in p.stm:
                stm.setdefault(e['id'], (p.path, p.offset(e), e['size']))
    for path in pcks:
        with Pck(path) as p:
            for be in p.banks:
                bank = Bank(p.read(be)); med = bank.media()
                for s in bank.sounds():
                    if s['plug'] != PCM:
                        continue
                    pcm += 1
                    if s['st'] in (0, 1):
                        m = med.get(s['src'])
                        if not m or m[1] != s['mem'] or _wem_codec(p.path, p.offset(be) + m[0], m[1]) not in PCM_TAGS:
                            errors += 1
                    if s['st'] in (1, 2):
                        if s['src'] not in stm or _wem_codec(*stm[s['src']]) not in PCM_TAGS:
                            errors += 1
    if errors:
        raise HotfixError(f'проверка нашла {errors} ошибок — откатите хотфикс (пункт «Откатить»)')
    log(f'  ок: {pcm} звуков с русской озвучкой, ошибок нет')


def restore(game):
    game = Path(game); root = game / BACKUP_DIR
    state, j = hotfix_state(game)
    if state == 'none':
        raise HotfixError('хотфикс не установлен — откатывать нечего')
    left = []
    for e in j['files']:
        t, b = game / e['path'], root / e['path']
        cur = t.stat().st_size if t.is_file() else -1
        if cur == e['patched_size'] and b.is_file():
            os.replace(b, t); log(f'  восстановлен {Path(e["path"]).name}')
        elif cur != e['patched_size'] and t.is_file():
            # Steam already replaced this file (update / verify) — the backup is outdated
            b.unlink(missing_ok=True); log(f'  {Path(e["path"]).name}: уже обновлён Steam, бэкап не нужен')
        else:
            left.append(e); log(f'  !! нет бэкапа для {Path(e["path"]).name}')
    for tmp in (game / REL_PACKAGES).rglob('*.hotfix_tmp'):
        tmp.unlink(missing_ok=True)
    if left:
        write_journal(game, dict(j, files=left))
        raise HotfixError('не все файлы удалось вернуть — сделайте «Проверить целостность файлов» в Steam')
    (root / 'hotfix.json').unlink(missing_ok=True)
    if not any(x.is_file() for x in root.rglob('*')):
        shutil.rmtree(root, ignore_errors=True)


def drop_stale_backup(game):
    """Steam overwrote (some) patched files: drop the outdated backups so a fresh apply can run."""
    game = Path(game); root = game / BACKUP_DIR
    _, j = hotfix_state(game)
    for e in j.get('files', []):
        t = game / e['path']
        if t.is_file() and t.stat().st_size == e['patched_size']:
            raise HotfixError(f'{Path(e["path"]).name} всё ещё пропатчен, а другие файлы уже обновлены Steam.\n'
                              '  Сделайте «Проверить целостность файлов» в Steam и запустите хотфикс снова.')
    shutil.rmtree(root, ignore_errors=True)


# ====================================================================== UI
def ask(prompt, yes):
    if yes:
        return True
    try:
        return input(f'{prompt} [д/н]: ').strip().lower() in ('д', 'да', 'y', 'yes', 'l')
    except EOFError:
        return False


def pick_game(arg):
    if arg:
        g = Path(arg)
        if not is_game_dir(g):
            raise HotfixError(f'в папке {g} не найдена игра ({GAME_EXE})')
        return g
    found = find_game_dirs()
    if found:
        return found[0]
    try:
        s = input('Игра не найдена автоматически. Вставьте путь к папке NoRestForTheWicked: ').strip().strip('"')
    except EOFError:
        s = ''
    if s and is_game_dir(s):
        return Path(s)
    raise HotfixError('папка с игрой не найдена')


def pick_setup(arg):
    if arg:
        return Path(arg)
    here = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent
    cands = []
    for d in (here, Path.cwd(), Path.home() / 'Downloads'):
        cands += sorted(d.glob('RecastDub*NoRestForTheWicked*Setup*.exe')) + sorted(d.glob('RecastDub*Setup*.exe'))
    for c in cands:
        try:
            with open(c, 'rb') as f:
                f.seek(-8, 2)
                if f.read(8) == TRAILER_MAGIC:
                    return c
        except OSError:
            pass
    try:
        s = input('Не найден RecastDub_NoRestForTheWicked_Setup.exe. Вставьте путь к нему: ').strip().strip('"')
    except EOFError:
        s = ''
    if s and Path(s).is_file():
        return Path(s)
    raise HotfixError('не найден установщик Recast Dub. Положите хотфикс рядом с RecastDub_NoRestForTheWicked_Setup.exe')


def cmd_apply(args):
    game = pick_game(args.game)
    log(f'Игра: {game}  (Steam build {steam_build_id(game) or "?"})')
    if game_running():
        raise HotfixError('игра запущена — закройте её')
    state, _ = hotfix_state(game)
    if state == 'applied':
        log('Хотфикс уже установлен.')
        if not ask('Переустановить (сначала откатить, потом применить заново)?', args.yes):
            return
        restore(game)
    elif state == 'stale':
        log('Найден старый бэкап хотфикса, но Steam уже обновил файлы игры (вышел патч беты).')
        drop_stale_backup(game)
    kind, info = diagnose(game)
    if kind == 'dub_installed':
        log(f'В папке игры уже стоит дубляж, установленный обычным установщиком ({info}).')
        log('Хотфиксу нужны оригинальные файлы беты. Сделайте в Steam:')
        log('  ПКМ по игре → Свойства → Установленные файлы → Проверить целостность файлов игры')
        log('и запустите хотфикс снова.')
        if not args.yes and ask('Открыть проверку целостности в Steam сейчас?', False):
            os.startfile(f'steam://validate/{APP_ID}')
        return
    if kind == 'old_game':
        raise HotfixError(f'{info}. Для этой версии хотфикс не нужен — используйте обычный установщик Recast Dub.')
    if kind != 'ok':
        raise HotfixError(info)
    if args.dub_dir:
        dub, manifest = open_dub_dir(args.dub_dir)
        log(f'Дубляж: папка {args.dub_dir}')
    else:
        setup = pick_setup(args.setup)
        dub, manifest = open_setup_exe(setup)
        log(f'Дубляж: {setup.name}  (Recast Dub v{manifest.get("version", "?")})')
    try:
        if not args.yes and not args.dry_run and not ask('Применить хотфикс?', False):
            return
        plan_and_apply(game, dub, dry=args.dry_run)
    finally:
        for p in dub:
            p.close()
    if not args.dry_run:
        log('')
        log('Готово! Русская озвучка установлена на бету.')
        log('После обновления беты в Steam звук дубляжа может слететь — просто запустите хотфикс ещё раз.')


def cmd_restore(args):
    game = pick_game(args.game)
    if game_running():
        raise HotfixError('игра запущена — закройте её')
    if not ask('Откатить хотфикс и вернуть оригинальную озвучку беты?', args.yes):
        return
    restore(game)
    log('Готово, оригинальные файлы беты возвращены.')


def cmd_status(args):
    game = pick_game(args.game)
    log(f'Игра: {game}  (Steam build {steam_build_id(game) or "?"})')
    state, _ = hotfix_state(game)
    log(f'Хотфикс: ' + {'none': 'не установлен', 'applied': 'установлен',
                         'stale': 'был установлен, но Steam обновил файлы — запустите хотфикс снова'}[state])
    kind, info = diagnose(game)
    log('Звуковые пакеты: ' + {'ok': f'бета (Wwise 2025, банки v{SUPPORTED_BANK})',
                               'dub_installed': 'стоит дубляж поверх беты — звука не будет',
                               'old_game': 'старая версия игры', 'unsupported': 'неизвестно'}[kind]
        + (f' — {info}' if info else ''))


def interactive():
    log(f'NRftW Recast Dub — Beta Hotfix v{VERSION} (неофициальный)')
    log(f'Оригинальный дубляж: {ORIGINAL_URL}')
    log('')
    log('  1 — Установить хотфикс')
    log('  2 — Откатить хотфикс')
    log('  3 — Статус')
    log('  0 — Выход')
    try:
        c = input('Выбор: ').strip()
    except EOFError:
        return
    ns = argparse.Namespace(game=None, setup=None, dub_dir=None, yes=False, dry_run=False)
    {'1': cmd_apply, '2': cmd_restore, '3': cmd_status}.get(c, lambda a: None)(ns)


def main():
    ap = argparse.ArgumentParser(description='NRftW Recast Dub — Beta Hotfix')
    sub = ap.add_subparsers(dest='cmd')
    for name in ('apply', 'restore', 'status'):
        s = sub.add_parser(name)
        s.add_argument('--game', help='папка игры NoRestForTheWicked')
        s.add_argument('--yes', action='store_true', help='не задавать вопросов')
        if name in ('apply', 'status'):
            s.add_argument('--setup', help='путь к RecastDub_NoRestForTheWicked_Setup.exe')
        if name == 'apply':
            s.add_argument('--dub-dir', help='папка с .pck файлами дубляжа вместо Setup.exe')
            s.add_argument('--dry-run', action='store_true', help='только анализ, без изменений')
    args = ap.parse_args()
    if args.cmd is None and not os.environ.get('NRFTW_CONSOLE'):
        from wizard_gui import run_audio_wizard
        return run_audio_wizard()
    interactive_mode = args.cmd is None
    code = 0
    try:
        if interactive_mode:
            interactive()
        else:
            {'apply': cmd_apply, 'restore': cmd_restore, 'status': cmd_status}[args.cmd](args)
    except HotfixError as e:
        log(f'\nОШИБКА: {e}'); code = 1
    except KeyboardInterrupt:
        log('\nПрервано.'); code = 1
    except Exception as e:  # noqa
        log(f'\nНеожиданная ошибка: {type(e).__name__}: {e}'); code = 2
    if interactive_mode or getattr(sys, 'frozen', False) and len(sys.argv) == 1:
        try:
            input('\nНажмите Enter, чтобы закрыть...')
        except EOFError:
            pass
    return code


if __name__ == '__main__':
    if sys.stdout is None:  # windowed exe: no console
        sys.stdout = sys.stderr = open(os.devnull, 'w', encoding='utf-8')
    sys.exit(main())
