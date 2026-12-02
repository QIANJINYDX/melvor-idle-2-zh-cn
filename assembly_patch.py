"""Narrow, reversible fixes for text that bypasses the game's PO catalog."""
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile

import dnfile
from unit_preferences import preserve_units

DATA_DIR = 'data_GamesByMalcs.Melvor2_windows_x86_64'
GAME_DLL = 'GamesByMalcs.Melvor2.dll'
TIME_DLL = 'SmartFormat.Extensions.Time.dll'


def workqueue_base(game, name, current_hash):
    """Accept only a hash-verified WorkQueue installation layered on this patch."""
    game = Path(game).resolve()
    manifest = game / 'workqueue-install.json'
    if not manifest.exists():
        return None
    state = json.loads(manifest.read_text('utf-8'))
    if state.get('status') != 'Installed':
        return None
    for entry in state.get('files', []):
        if entry.get('relativePath', '').replace('\\', '/') != DATA_DIR + '/' + name:
            continue
        if entry.get('installedSha256', '').lower() != current_hash:
            return None
        backup_file = entry.get('backupFile')
        if not backup_file:
            return None
        backup = (game / state['backupDirectory'] / backup_file).resolve()
        if not backup.is_relative_to(game):
            raise ValueError('工作队列备份路径异常。')
        payload = backup.read_bytes()
        if hashlib.sha256(payload).hexdigest() != entry.get('originalSha256', '').lower():
            raise ValueError('工作队列原始程序集备份校验失败。')
        return payload
    return None


def patch_time(data):
    # Install uses the verified original backup, restoring earlier Chinese units.
    return data


def patch_game(data):
    pe = dnfile.dnPE(data=data, clr_lazy_load=True)
    heap = pe.net.user_strings
    payload = heap.__data__
    wanted = {'[center][b]You were away for {0:numbertime(ms):auto}[/b][/center]':
              '[center][b]你已离线 {0:numbertime(ms):auto}[/b][/center]'}
    wanted.update(json.loads(Path(__file__).with_name('assembly_translations.json').read_text('utf-8')))
    wanted = {source: preserve_units(source, target) for source, target in wanted.items()}
    result = bytearray(data)
    found = set()
    pos = 1
    while pos < len(payload):
        first = payload[pos]
        if first < 0x80:
            width, size = 1, first
        elif first < 0xc0:
            width, size = 2, ((first & 0x3f) << 8) | payload[pos+1]
        else:
            width, size = 4, int.from_bytes(payload[pos:pos+4], 'big') & 0x1fffffff
        if not size:
            pos += width
            continue
        if pos + width + size > len(payload) or size % 2 != 1:
            raise ValueError('程序集字符串表损坏。')
        source = payload[pos+width:pos+width+size-1].decode('utf-16-le')
        if source in wanted:
            translated = wanted[source].encode('utf-16-le') + b'\x01'
            if len(translated) > size:
                raise ValueError('程序集译文超出容量。')
            # Keep token offsets fixed; encode new byte count using the original prefix width.
            length = len(translated)
            prefix = bytes([length]) if width == 1 else ((length | (0x8000 if width == 2 else 0xc0000000)).to_bytes(width, 'big'))
            start = heap.file_offset + pos
            result[start:start+width+size] = prefix + translated + bytes(size-length)
            found.add(source)
        pos += width + size
    if found != set(wanted):
        raise ValueError('未找到预期的显示文本模板，停止修改程序集。')
    return bytes(result)


def install(game):
    from patcher import ensure_closed, atomic_json
    ensure_closed()
    root = Path(game) / DATA_DIR
    manifest = root / 'melvor-zh-assemblies.json'
    previous = json.loads(manifest.read_text('utf-8')) if manifest.exists() else {}
    staged, state = {}, {}
    keep_hooked = set()
    for name, transform in [(GAME_DLL, patch_game), (TIME_DLL, patch_time)]:
        target = root / name
        backup = root / (name + '.before-zh.bak')
        current = target.read_bytes()
        digest = hashlib.sha256(current).hexdigest()
        old = previous.get(name)
        source = current
        queue_base = None
        if old:
            if digest not in (old['original'], old['patched'], old.get('previous')):
                queue_base = workqueue_base(game, name, digest)
                if queue_base is None or hashlib.sha256(queue_base).hexdigest() != old['patched']:
                    raise ValueError(f'{name} 已更新或被修改，停止安装。')
            source = backup.read_bytes()
            if hashlib.sha256(source).hexdigest() != old['original']:
                raise ValueError(f'{name} 备份校验失败。')
        elif backup.exists() and backup.read_bytes() != current:
            raise ValueError(f'{name} 已有不同版本备份。')
        patched = transform(source)
        if queue_base is not None:
            if patched != queue_base:
                raise ValueError('汉化程序集需要更新，请先卸载工作队列插件，再安装汉化并重新安装插件。')
            keep_hooked.add(name)
        state[name] = {'original': hashlib.sha256(source).hexdigest(), 'patched': hashlib.sha256(patched).hexdigest(), 'previous': digest}
        if name in keep_hooked:
            state[name]['previous'] = old['patched']
        staged[name] = (source, patched)
    for name, (source, _) in staged.items():
        backup = root / (name + '.before-zh.bak')
        if not backup.exists():
            with backup.open('xb') as f:
                f.write(source)
                f.flush()
                os.fsync(f.fileno())
        if backup.read_bytes() != source:
            raise ValueError(f'{name} 备份校验失败。')
    atomic_json(manifest, state)
    for name, (_, patched) in staged.items():
        if name in keep_hooked:
            continue
        ensure_closed()
        current_hash = hashlib.sha256((root / name).read_bytes()).hexdigest()
        if current_hash != state[name]['previous']:
            raise ValueError(f'{name} 在安装期间发生变化，停止写入。')
        atomic_bytes(root / name, patched)
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != state[name]['patched']:
            raise ValueError(f'{name} 安装后校验失败。')
    return '已修复显示提示，钱和时间单位保留原版。'


def atomic_bytes(path, data):
    fd, temp = tempfile.mkstemp(prefix=path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def restore(game):
    from patcher import ensure_closed
    ensure_closed()
    root = Path(game) / DATA_DIR
    manifest = root / 'melvor-zh-assemblies.json'
    if not manifest.exists():
        return '未安装程序集补丁。'
    state = json.loads(manifest.read_text('utf-8'))
    payloads = {}
    if set(state) != {GAME_DLL, TIME_DLL}:
        raise ValueError('程序集备份记录损坏。')
    for name, hashes in state.items():
        current = (root / name).read_bytes()
        digest = hashlib.sha256(current).hexdigest()
        if workqueue_base(game, name, digest) is not None:
            raise ValueError('工作队列插件仍在使用汉化程序集。请先卸载工作队列，再恢复原版汉化。')
        original = (root / (name + '.before-zh.bak')).read_bytes()
        if hashlib.sha256(current).hexdigest() not in (hashes['original'], hashes['patched'], hashes.get('previous')):
            raise ValueError(f'{name} 已发生变化，不能用旧备份覆盖。')
        if hashlib.sha256(original).hexdigest() != hashes['original']:
            raise ValueError(f'{name} 备份校验失败。')
        payloads[name] = original
    for name, data in payloads.items():
        ensure_closed()
        atomic_bytes(root / name, data)
    manifest.unlink()
    return '已恢复原版程序集，备份保留。'
