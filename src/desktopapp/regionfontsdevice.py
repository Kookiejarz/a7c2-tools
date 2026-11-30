"""Inspect, restore or remove Sony's /tmp/images fonts on one connected body.

Only the three official 2.01 files are touched, through the fixed-allowlist
resource worker. Programs, /usr, backup settings and language flags are never
written. Unknown outcomes stop; nothing is replayed automatically.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import uuid

from .paths import write_json

SCHEMA = 'a7c2-region-fonts-job/1'
LANGUAGE = 0x010d008e
CHINESE_LANGUAGES = (8, 9)  # 1-based ids of Simplified and Traditional Chinese
COMMANDS = ('inspect', 'restore', 'remove')


class Journal:
    """Per-work-directory state plus one private report per run."""
    def __init__(self, folder, command, *, zig=None):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_path = self.folder / 'state.private.json'
        self.previous = json.loads(self.state_path.read_text(encoding='utf-8')) if self.state_path.exists() else {}
        if command != 'inspect' and self.previous.get('phase') in ('running', 'needs_review'):
            raise ValueError('上次字体操作结果未确认（%s）；请保留工作目录，先运行 inspect 查看。' % self.previous['phase'])
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        self.root = self.folder / (stamp + '-' + command + '-' + uuid.uuid4().hex[:8])
        self.root.mkdir()
        self.zig = zig
        self.path = self.root / 'report.private.json'
        self.state = dict(schema=SCHEMA, command=command, program_writes=0, setting_writes=0,
                          usr_writes=0, journal=[])
        self.record('started')

    def record(self, event, **values):
        self.state['journal'].append(dict(event=event, **values))
        write_json(self.path, self.state)

    def raw(self, name, raw):
        folder = self.root / 'evidence'
        folder.mkdir(exist_ok=True)
        (folder / (uuid.uuid4().hex[:8] + '-' + name)).write_bytes(raw)

    def phase(self, phase, **values):
        self.state.update(values, phase=phase)
        write_json(self.path, self.state)
        previous = dict(self.previous)
        previous.update(values, schema=SCHEMA, phase=phase, report=str(self.path))
        write_json(self.state_path, previous)
        self.previous = previous


def prepare_camera(camera, journal):
    """Pin the current programs and prove the native model before any worker."""
    camera.byte_checks = True
    camera.pin_programs(camera.read('/usr/lib/appFw.so'), camera.read('/cp/cpapp-b.bin'))
    if camera.identity_pending:
        from looktool.devicesession import invoke
        from looktool.nativebuild import ROOT
        blob = (ROOT / 'src/fl23/assets/runtime.so').read_bytes()

        def decode(raw):
            parsed = camera.core.parse_native('runtime', raw)
            parsed['model_index'] = struct.unpack_from('<I', raw, 48)[0]
            return parsed

        runtime = invoke(camera, blob, stage='lut-runtime-staged.so', request=None,
                         result='a7c2.runtime.result', contents=None, mode=0, decode=decode,
                         record=journal.record, save_raw=lambda raw: journal.raw('identity.bin', raw),
                         extras=('a7c2.probe.result',))
        camera.confirm_identity(runtime)


def languages(camera):
    """Current UI language in RAM and saved settings (read-only)."""
    result = {}
    for label, memory in (('ram', True), ('saved', False)):
        record = camera.records(camera.snapshot(memory))[0].get(LANGUAGE)
        result[label] = record.data[0] if record is not None and len(record.data) == 1 else None
    return result


def summary(inventory, targets=None):
    rows = []
    for row in inventory['files']:
        item = dict(name=row['name'], present=row['status'] == 0, bytes=row['bytes'] if row['status'] == 0 else 0)
        if targets and row['status'] == 0:
            item['official'] = (row['bytes'], row['sha256']) == (targets[row['name']]['bytes'], targets[row['name']]['sha256'])
        rows.append(item)
    stages = [row['name'] for row in inventory['stages'] if row['status'] == 0]
    return dict(files=rows, stages=stages)


def execute(command, folder, *, source=None, power_confirmed=False, camera_factory=None, zig=None):
    if command not in COMMANDS:
        raise ValueError('Unknown region-font command')
    from looktool.devicesession import Camera
    from looktool.power import require_power
    from looktool.resourceworker import Resources
    from . import regionfonts
    folder_source = targets = None
    if source is not None:
        path = Path(source).expanduser()
        folder_source = path if path.is_dir() else Path(regionfonts.prepare(path))
        targets = regionfonts.targets(regionfonts.load(folder_source))
    if command == 'restore' and targets is None:
        raise ValueError('restore 需要 --source：官方 2.01 BODYDATA.DAT 或已准备的字体来源目录')
    if command != 'inspect':
        require_power(confirmed=power_confirmed)
    journal = Journal(folder, command, zig=zig)
    expected = journal.previous.get('identity')
    if command == 'remove':
        if journal.previous.get('restored') is not True or not expected:
            raise ValueError('remove 只撤销本工具在这个工作目录里完成的 restore；没有找到对应记录，未连接相机。')
        targets = targets or journal.previous.get('targets')
    journal.phase('connecting', command=command)
    try:
        with (camera_factory or Camera)(expected) as camera:
            if expected and {k: camera.identity.get(k) for k in ('model', 'serial_sha256')} != \
                    {k: expected.get(k) for k in ('model', 'serial_sha256')}:
                raise ValueError('连接的不是这个工作目录记录的机身；未写入。')
            prepare_camera(camera, journal)
            identity = {k: camera.identity[k] for k in ('model', 'serial_sha256') if k in camera.identity}
            current_language = languages(camera)
            journal.record('language_read', languages=current_language)
            resources = Resources(camera, journal, 'fonts')
            before = resources.inspect()
            journal.record('inventory_before', summary=summary(before, targets))
            if command == 'inspect':
                result = dict(summary(before, targets), languages=current_language)
                journal.phase('inspected', identity=identity)
                return dict(result, report=str(journal.path))
            if command == 'restore':
                for row in before['files']:
                    target = targets[row['name']]
                    if row['status'] == 0 and (row['bytes'], row['sha256']) != (target['bytes'], target['sha256']):
                        raise ValueError('相机上已有内容不同的 %s；不覆盖未知文件，未写入。' % row['name'])
                journal.phase('running', identity=identity, targets=targets)
                regionfonts.load(folder_source)
                resources.restore(folder_source, targets)
            else:
                if current_language['ram'] in CHINESE_LANGUAGES or current_language['saved'] in CHINESE_LANGUAGES:
                    raise ValueError('相机界面语言是中文；删除中文字体会让界面无法显示。请先在相机上切回日文或英文；未写入。')
                for row in before['files']:
                    target = targets[row['name']]
                    if row['status'] == 0 and (row['bytes'], row['sha256']) != (target['bytes'], target['sha256']):
                        raise ValueError('%s 已不是本工具写入的官方文件；不删除，未写入。' % row['name'])
                journal.phase('running', identity=identity)
                resources.delete()
            after = resources.inspect()
            result = summary(after, targets)
            journal.record('inventory_after', summary=result)
            if command == 'restore':
                if not all(row['present'] and row['official'] for row in result['files']) or result['stages']:
                    raise ValueError('字体写入后的盘点与官方文件不一致')
                journal.phase('restored', identity=identity, targets=targets, restored=True)
            else:
                if any(row['present'] for row in result['files']) or result['stages']:
                    raise ValueError('字体删除后的盘点不完整')
                journal.phase('removed', identity=identity, restored=False)
            return dict(result, languages=current_language, report=str(journal.path))
    except BaseException as error:
        if journal.previous.get('phase') == 'running':
            journal.phase('needs_review', error=type(error).__name__ + ': ' + str(error))
        else:
            journal.phase('stopped', error=type(error).__name__ + ': ' + str(error))
        raise
