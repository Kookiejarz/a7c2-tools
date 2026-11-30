"""Region-font command flow with a fake camera and resource worker; no USB."""
import json
from types import SimpleNamespace
from unittest.mock import patch
import zlib
import pytest
from desktopapp import regionfonts, regionfontsdevice
from looktool import resourceworker

BODY = dict(model='ILCE-7CM2', serial_sha256='a' * 64)


@pytest.fixture
def source(tmp_path):
    from hashlib import sha256
    folder = tmp_path / 'source';folder.mkdir();rows = {}
    for i, name in enumerate(regionfonts.NAMES):
        data = (name + ' official ').encode() * (i + 2);(folder / name).write_bytes(data)
        rows[name] = dict(bytes=len(data), crc32='%08x' % (zlib.crc32(data) & 0xffffffff),
                          sha256=sha256(data).hexdigest(), camera_path='/tmp/images/' + name)
    (folder / 'source.private.json').write_text(json.dumps(dict(schema=regionfonts.SCHEMA, model='ILCE-7CM2',
                                                                version='2.01', files=rows)))
    return folder


class Body:
    """Camera-side truth shared by the fake session and fake worker."""
    def __init__(self, language=2, identity=BODY):
        self.files = {};self.language = language;self.identity = dict(identity);self.calls = [];self.fail = None


def fakes(body):
    class Camera:
        def __init__(self, expected=None):
            self.expected = expected;self.identity = dict(body.identity);self.identity_pending = False
        def __enter__(self):
            body.calls.append(('connect', self.expected));return self
        def __exit__(self, *args):return False
        def read(self, path, missing=False):
            assert path in ('/usr/lib/appFw.so', '/cp/cpapp-b.bin');return b'program ' + path.encode()
        def pin_programs(self, ap, cp):body.calls.append('pin')
        def snapshot(self, memory):return b'ram' if memory else b'saved'
        def records(self, raw):
            return [{regionfontsdevice.LANGUAGE: SimpleNamespace(data=bytes([body.language]))}]

    class Resources:
        def __init__(self, camera, owner, kind):
            assert kind == 'fonts' and owner.root.is_dir();self.names = resourceworker.FONT_NAMES
        def inspect(self, *, menu=True):
            body.calls.append('inspect')
            files = [dict(name=n, status=0, bytes=body.files[n][0], sha256=body.files[n][1]) if n in body.files
                     else dict(name=n, status=-2, bytes=0, sha256='00' * 32) for n in self.names]
            return dict(files=files, stages=[dict(name=n, status=-2) for n in self.names])
        def restore(self, folder, targets):
            body.calls.append(('restore', str(folder)))
            if body.fail == 'restore':raise ValueError('unknown worker outcome')
            for name, row in targets.items():body.files[name] = (row['bytes'], row['sha256'])
        def delete(self):
            body.calls.append('delete');body.files.clear()
    return Camera, Resources


def run(body, command, work, **kwargs):
    camera, resources = fakes(body)
    with patch.object(resourceworker, 'Resources', resources):
        return regionfontsdevice.execute(command, work, camera_factory=camera, **kwargs)


def state(work):
    return json.loads((work / 'state.private.json').read_text())


def test_inspect_is_read_only_and_reports_missing_fonts(tmp_path, source):
    body = Body();result = run(body, 'inspect', tmp_path / 'work', source=source)
    assert [row['present'] for row in result['files']] == [False] * 3
    assert result['languages'] == dict(ram=2, saved=2)
    assert not [c for c in body.calls if c in ('delete',) or isinstance(c, tuple) and c[0] == 'restore']
    assert state(tmp_path / 'work')['phase'] == 'inspected'


def test_restore_writes_official_fonts_and_records_the_body(tmp_path, source):
    body = Body();work = tmp_path / 'work'
    result = run(body, 'restore', work, source=source, power_confirmed=True)
    assert all(row['present'] and row['official'] for row in result['files'])
    assert ('restore', str(source)) in body.calls and body.calls.index('pin') < body.calls.index('inspect')
    saved = state(work)
    assert saved['phase'] == 'restored' and saved['restored'] is True and saved['identity'] == BODY
    report = json.loads(open(saved['report']).read())
    assert report['program_writes'] == report['setting_writes'] == report['usr_writes'] == 0


def test_restore_requires_power_and_source_before_connecting(tmp_path, source):
    body = Body()
    with pytest.raises(ValueError, match='power'):run(body, 'restore', tmp_path / 'a', source=source)
    with pytest.raises(ValueError, match='--source'):run(body, 'restore', tmp_path / 'b', power_confirmed=True)
    assert body.calls == []


def test_restore_never_overwrites_a_different_existing_font(tmp_path, source):
    body = Body();body.files[regionfonts.NAMES[0]] = (5, 'ff' * 32)
    with pytest.raises(ValueError, match='不覆盖'):run(body, 'restore', tmp_path / 'w', source=source, power_confirmed=True)
    assert not [c for c in body.calls if isinstance(c, tuple) and c[0] == 'restore']
    assert body.files == {regionfonts.NAMES[0]: (5, 'ff' * 32)}


def test_unknown_restore_outcome_blocks_writes_until_reviewed(tmp_path, source):
    body = Body();work = tmp_path / 'w';body.fail = 'restore'
    with pytest.raises(ValueError, match='unknown worker outcome'):
        run(body, 'restore', work, source=source, power_confirmed=True)
    assert state(work)['phase'] == 'needs_review'
    body.fail = None;calls = len(body.calls)
    with pytest.raises(ValueError, match='inspect'):run(body, 'restore', work, source=source, power_confirmed=True)
    assert len(body.calls) == calls
    assert run(body, 'inspect', work)['files']


def test_remove_requires_a_recorded_restore(tmp_path, source):
    body = Body()
    with pytest.raises(ValueError, match='restore'):run(body, 'remove', tmp_path / 'w', power_confirmed=True)
    assert body.calls == []


def test_remove_undoes_restore_on_the_same_body(tmp_path, source):
    body = Body();work = tmp_path / 'w'
    run(body, 'restore', work, source=source, power_confirmed=True)
    result = run(body, 'remove', work, power_confirmed=True)
    assert not any(row['present'] for row in result['files']) and 'delete' in body.calls
    assert state(work)['phase'] == 'removed' and state(work)['restored'] is False


@pytest.mark.parametrize('language', [8, 9])
def test_remove_refuses_while_the_ui_language_is_chinese(tmp_path, source, language):
    body = Body();work = tmp_path / 'w'
    run(body, 'restore', work, source=source, power_confirmed=True)
    body.language = language
    with pytest.raises(ValueError, match='中文'):run(body, 'remove', work, power_confirmed=True)
    assert 'delete' not in body.calls and len(body.files) == 3


def test_remove_refuses_another_body(tmp_path, source):
    body = Body();work = tmp_path / 'w'
    run(body, 'restore', work, source=source, power_confirmed=True)
    body.identity['serial_sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='机身'):run(body, 'remove', work, power_confirmed=True)
    assert 'delete' not in body.calls and len(body.files) == 3
