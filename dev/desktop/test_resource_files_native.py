"""Execute the compiled resource worker with a synthetic filesystem and faults."""
from hashlib import sha256
from pathlib import Path
import struct
import sys
import pytest
from looktool import resourceworker,voicelock

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'dev/shutter_sound'))
from verify_probe import execute


class Disk:
    def __init__(self,kind='voice',*,uid=0,gid=0,nlink=1,file_mode=0o100644,present=True,directory=True):
        self.kind=kind;self.directory,self.names=resourceworker.layout(kind)
        self.data={self.directory+'/'+n:(n+' original').encode() for n in self.names} if present else {}
        self.directory_exists=directory
        if directory:self.data[self.directory+'/unrelated.bin']=b'untouched'
        self.readonly=True;self.events=[];self.fault=None
        self.uid,self.gid,self.nlink,self.file_mode=uid,gid,nlink,file_mode
    def run(self,worker,mode=0,index=0,offset=0,payload=None,prefix=None,loaded=True,menu_loaded=True,vertical_off=True):
        request=resourceworker.REQUEST.pack(b'A7RSQ001',mode,index,offset,len(payload or b''),0,prefix or bytes(32))
        chunk='/tmp/jiritsu/resource.chunk'
        if payload is not None:self.data[chunk]=payload
        handles={};injected=set();tmp=self.kind=='fonts'
        # /tmp is Sony's rw FAT work partition; /usr must stay read-only for fonts.
        writable=lambda:tmp or not self.readonly
        def string(cpu,at):return bytes(cpu.mem_read(at,256)).split(b'\0',1)[0].decode()
        def syscall(cpu,no,a):
            if no==56:
                path,flags=string(cpu,a[1]),a[2]
                if not (path.startswith(self.directory+'/') or path in (self.directory,'/tmp/jiritsu/a7c2.install.request',chunk,'/proc/mounts')
                        or tmp and path=='/tmp'):return None
                if path in (self.directory,'/tmp'):
                    assert flags==0x8c000,'AArch64 directory open must not use O_DIRECT'
                    if path==self.directory and self.fault=='directory_symlink':return -40
                    if path==self.directory and not self.directory_exists:return -2
                    self.events.append(('open_directory',flags) if path==self.directory else ('open_parent',flags))
                elif path.startswith(self.directory+'/') or path==chunk:
                    assert flags&0x88000==0x88000,'Resources require AArch64 NOFOLLOW/CLOEXEC'
                    assert not flags&0x10000,'O_DIRECT is not O_DIRECTORY on AArch64'
                if path.startswith(self.directory+'/') and not self.directory_exists:return -2
                if flags==0x880c1:
                    assert writable()
                    if path in self.data:return -17
                    self.data[path]=b'';self.events.append(('create',path))
                elif path not in self.data and path not in (self.directory,'/tmp','/tmp/jiritsu/a7c2.install.request','/proc/mounts'):return -2
                fd=1000+len(handles);handles[fd]=[path,0,False,flags];return fd
            if no==34:
                path=string(cpu,a[1]);assert tmp and path==self.directory and a[2]==0o755
                if self.directory_exists:return -17
                self.directory_exists=True;self.events.append(('mkdir',path));return 0
            if no==40:
                assert not tmp,'Region fonts must never remount /usr'
                assert string(cpu,a[1])=='/usr'
                ro=bool(a[3]&1);self.events.append(('mount',ro))
                if self.fault=='remount_ro' and ro:return -5
                self.readonly=ro;return 0
            if no==43:
                # FAT statfs reports zero inode counts.
                fs=bytearray(128);struct.pack_into('<7Q',fs,0,0x4d44 if tmp else 0xef53,1024,900000,800000,
                    0 if self.fault=='space' else 800000,0 if tmp else 1000,0 if tmp else 900);cpu.mem_write(a[1],bytes(fs));return 0
            if no==35:
                path=string(cpu,a[1])
                if not path.startswith(self.directory+'/'):return None
                assert writable()
                if path not in self.data:return -2
                self.events.append(('unlink',path));del self.data[path];return 0
            if no==38:
                old,new=string(cpu,a[1]),string(cpu,a[3]);assert writable()
                if self.fault=='rename':return -5
                self.events.append(('rename',old,new));self.data[new]=self.data.pop(old);return 0
            if not a or a[0] not in handles:return None
            path,pos,closed,flags=handles[a[0]];assert not closed
            if no==57:handles[a[0]][2]=True;return 0
            if no==80:
                st=bytearray(128);struct.pack_into('<QQIIII',st,0,15,99,self.file_mode,self.nlink,self.uid,self.gid)
                struct.pack_into('<q',st,48,len(self.data[path]));struct.pack_into('<Q',st,64,8)
                cpu.mem_write(a[1],bytes(st));return 0
            if no in (63,67):
                value=(request if path=='/tmp/jiritsu/a7c2.install.request' else
                    b'/dev/nflasha15 /usr ext2 '+(b'ro' if self.readonly else b'rw')+b',sync 0 0\n'+
                    (b'/dev/nflasha10 /tmp vfat '+(b'ro' if self.fault=='tmp_readonly' else b'rw')+b',sync 0 0\n' if tmp else b'')
                    if path=='/proc/mounts' else self.data[path])
                at=a[3] if no==67 else pos;value=value[at:at+a[2]]
                if no==63:handles[a[0]][1]+=len(value)
                cpu.mem_write(a[1],value);return len(value)
            if no==68:
                assert writable() and '/.a7c2-restore-' in path
                if self.fault=='short_write' and 'write' in injected:return -5
                count=a[2]//2 if self.fault=='short_write' else a[2];injected.add('write')
                value=bytes(cpu.mem_read(a[1],count));at=a[3]
                self.data[path]=self.data[path][:at]+value+self.data[path][at+count:]
                self.events.append(('write',path,at,count));return count
            if no==82:
                if self.fault=='fsync' and '/.a7c2-restore-' in path:return -5
                return 0
            raise AssertionError((no,path))
        headers={at:code if loaded and (menu_loaded or at<0x51a7718) else bytes(len(code))
            for at,code in resourceworker.guards(self.kind)}
        if self.kind=='portrait':headers[0x7e732b8]=b'\1\0\0\0' if vertical_off else bytes(4)
        raw=execute(worker,b'',extra_headers=headers,extra_syscall=syscall,
            extra_outputs={'/tmp/jiritsu/a7c2.runtime.result':0x241},
            result_path='/tmp/jiritsu/a7c2.runtime.result',decode=lambda raw:raw)
        assert all(v[2] for v in handles.values())
        assert self.data.get(self.directory+'/unrelated.bin',b'untouched')==b'untouched'
        return resourceworker.parse(raw,self.kind,mode)


def workers(tmp_path,disk,targets=None):
    reader=resourceworker.build(disk.kind,tmp_path/'inspect')
    before=disk.run(reader)
    writer=resourceworker.build(disk.kind,tmp_path/'writer',inventory=before,targets=targets)
    return reader,writer,before


def test_delete_audio_preserves_all_indices_and_unrelated_files(tmp_path):
    disk=Disk();reader,writer,before=workers(tmp_path,disk)
    for i,name in enumerate(disk.names):
        if name.endswith('.bin'):disk.run(writer,1,i)
    result=disk.run(reader)
    assert all(r['status']==(-2 if r['name'].endswith('.bin') else 0) for r in result['files'])
    assert disk.readonly


def test_factory_owned_audio_and_indices_use_real_target_flags(tmp_path):
    disk=Disk(uid=57285,gid=1000);reader,writer,_=workers(tmp_path,disk)
    for i,name in enumerate(disk.names):
        if name.endswith('.bin'):disk.run(writer,1,i)
    result=disk.run(reader)
    assert all(r['status']==(-2 if r['name'].endswith('.bin') else 0) for r in result['files'])
    assert sum(event[0]=='open_directory' for event in disk.events)==10
    assert disk.readonly


@pytest.mark.parametrize('options',[dict(nlink=2),dict(file_mode=0o040755)])
def test_unexpected_resource_type_or_hardlinks_still_refuse(tmp_path,options):
    disk=Disk(uid=57285,gid=1000,**options)
    reader=resourceworker.build('voice',tmp_path/'inspect');before=dict(disk.data)
    with pytest.raises(ValueError,match='status=-22'):disk.run(reader)
    assert disk.data==before and not disk.events


def test_loaded_disable_guard_is_mandatory_before_deletion(tmp_path):
    disk=Disk();_,writer,_=workers(tmp_path,disk);before=dict(disk.data)
    with pytest.raises(ValueError,match='status=-84'):disk.run(writer,1,loaded=False)
    assert disk.data==before and not disk.events


def test_code_only_candidate_can_restore_but_must_load_gray_menu_before_deleting(tmp_path):
    disk=Disk();name=disk.names[0];target=b'restored voice'
    reader=resourceworker.build('voice',tmp_path/'legacy-inspect',menu=False)
    before=disk.run(reader,menu_loaded=False)
    writer=resourceworker.build('voice',tmp_path/'legacy-restore',inventory=before,
        targets={name:dict(bytes=len(target),sha256=sha256(target).hexdigest())},menu=False)
    disk.run(writer,2,payload=target,menu_loaded=False)
    disk.run(writer,3,menu_loaded=False)
    assert disk.data[disk.directory+'/'+name]==target and disk.readonly
    _,writer,_=workers(tmp_path/'new',disk);disk.events=[];before=dict(disk.data)
    with pytest.raises(ValueError,match='status=-84'):disk.run(writer,1,menu_loaded=False)
    assert disk.data==before and not disk.events


def test_native_portrait_files_publish_then_remove_with_loaded_original_code(tmp_path):
    disk=Disk('portrait');name=disk.names[0];payload=b'independent portrait bank'
    target={name:dict(bytes=len(payload),sha256=sha256(payload).hexdigest())}
    _,writer,_=workers(tmp_path,disk,target)
    disk.run(writer,2,payload=payload);disk.run(writer,3)
    assert disk.data[disk.directory+'/'+name]==payload and disk.readonly
    _,deleter,_=workers(tmp_path/'cleanup',disk)
    for index in range(3):disk.run(deleter,1,index)
    assert all(disk.directory+'/'+name not in disk.data for name in disk.names)


def test_native_portrait_mutation_requires_display_off(tmp_path):
    disk=Disk('portrait');reader,writer,_=workers(tmp_path,disk)
    assert disk.run(reader,vertical_off=False)['files']
    before=dict(disk.data)
    with pytest.raises(ValueError,match='status=-84'):disk.run(writer,1,vertical_off=False)
    assert disk.data==before and not disk.events


def test_changed_file_is_not_deleted_after_preflight(tmp_path):
    disk=Disk();_,writer,_=workers(tmp_path,disk)
    path=disk.directory+'/'+disk.names[0];disk.data[path]=b'changed after snapshot'
    with pytest.raises(ValueError,match='status=-116'):disk.run(writer,1)
    assert disk.data[path]==b'changed after snapshot' and not disk.events


def test_chunk_restore_publishes_only_complete_hash_verified_file(tmp_path):
    disk=Disk();name=disk.names[0];path=disk.directory+'/'+name;original=disk.data.pop(path)
    target=b'new audio '*17;targets={name:dict(bytes=len(target),sha256=sha256(target).hexdigest())}
    _,writer,_=workers(tmp_path,disk,targets)
    first=target[:73];disk.run(writer,2,payload=first)
    assert path not in disk.data
    with pytest.raises(ValueError,match='status=-84'):disk.run(writer,3)
    assert path not in disk.data
    disk.run(writer,2,offset=len(first),payload=target[len(first):],prefix=sha256(first).digest())
    assert path not in disk.data
    disk.run(writer,3)
    assert disk.data[path]==target and disk.readonly


@pytest.mark.parametrize('fault',['short_write','space','fsync','rename','remount_ro'])
def test_faults_never_publish_incomplete_voice_audio(tmp_path,fault):
    disk=Disk();name=disk.names[0];path=disk.directory+'/'+name;old=disk.data[path]
    target=b'replacement'*10;targets={name:dict(bytes=len(target),sha256=sha256(target).hexdigest())}
    _,writer,_=workers(tmp_path,disk,targets);disk.fault=fault
    if fault=='rename':
        disk.fault=None;disk.run(writer,2,payload=target);disk.fault='rename'
        with pytest.raises(ValueError):disk.run(writer,3)
    else:
        with pytest.raises(ValueError):disk.run(writer,2,payload=target)
    assert disk.data[path]==old
    if fault!='remount_ro':assert disk.readonly


def test_wrong_prefix_cannot_append_to_a_stale_stage(tmp_path):
    disk=Disk();name=disk.names[0];target=b'abcdefgh';targets={name:dict(bytes=8,sha256=sha256(target).hexdigest())}
    _,writer,_=workers(tmp_path,disk,targets);disk.run(writer,2,payload=target[:4])
    with pytest.raises(ValueError):disk.run(writer,2,offset=4,payload=target[4:],prefix=bytes(32))
    assert disk.data[disk.directory+'/.a7c2-restore-'+name+'.tmp']==target[:4]


def test_abandoned_stage_cleanup_checks_its_captured_hash(tmp_path):
    disk=Disk();stage=disk.directory+'/.a7c2-restore-'+disk.names[0]+'.tmp'
    disk.data[stage]=b'old staged bytes';_,writer,_=workers(tmp_path,disk)
    disk.data[stage]=b'changed staged bytes'
    with pytest.raises(ValueError,match='status=-116'):disk.run(writer,4)
    assert disk.data[stage]==b'changed staged bytes'


def test_offset_overflow_is_rejected_without_creating_a_stage(tmp_path):
    disk=Disk();name=disk.names[0];targets={name:dict(bytes=8,sha256=sha256(b'12345678').hexdigest())}
    _,writer,_=workers(tmp_path,disk,targets)
    with pytest.raises(ValueError,match='status=-22'):disk.run(writer,2,offset=(1<<64)-1,payload=b'12')
    assert disk.directory+'/.a7c2-restore-'+name+'.tmp' not in disk.data


def test_one_mib_chunk_uses_bounded_native_writes_without_publishing(tmp_path):
    disk=Disk();name=disk.names[0];path=disk.directory+'/'+name;old=disk.data[path]
    payload=bytes(range(256))*4096
    target=payload+b'end';targets={name:dict(bytes=len(target),sha256=sha256(target).hexdigest())}
    _,writer,_=workers(tmp_path,disk,targets)
    result=disk.run(writer,2,payload=payload)
    assert result['progress_bytes']==1024*1024 and disk.data[path]==old
    assert disk.data[disk.directory+'/.a7c2-restore-'+name+'.tmp']==payload
    assert max(event[3] for event in disk.events if event[0]=='write')<=65536


def test_only_resource_chunk_mailbox_accepts_one_mib():
    from unittest.mock import Mock
    from looktool.devicesession import Camera
    camera=Camera();camera.programs_pinned=True;camera.service_only=False;camera.link=Mock()
    camera.temp_write('resource.chunk',bytes(1024*1024))
    with pytest.raises(ValueError):camera.temp_write('resource.chunk',bytes(1024*1024+1))
    with pytest.raises(ValueError):camera.temp_write('libJit.so',bytes(65537))


def font_targets(payloads):
    return {name:dict(bytes=len(data),sha256=sha256(data).hexdigest()) for name,data in payloads.items()}


def test_region_fonts_restore_into_missing_directory_without_touching_usr(tmp_path):
    from desktopapp import regionfonts
    assert resourceworker.FONT_NAMES==regionfonts.NAMES
    disk=Disk('fonts',present=False,directory=False)
    payloads={name:(name+' sony font ').encode()*(i+5) for i,name in enumerate(disk.names)}
    reader,writer,before=workers(tmp_path,disk,font_targets(payloads))
    assert all(r['status']==-2 for r in before['files']+before['stages'])
    for i,name in enumerate(disk.names):
        data=payloads[name];first=data[:17]
        disk.run(writer,2,i,payload=first)
        disk.run(writer,2,i,offset=len(first),payload=data[len(first):],prefix=sha256(first).digest())
        assert disk.directory+'/'+name not in disk.data
        disk.run(writer,3,i)
        assert disk.data[disk.directory+'/'+name]==data
    assert [e for e in disk.events if e[0]=='mkdir']==[('mkdir','/tmp/images')]
    assert not [e for e in disk.events if e[0]=='mount'] and disk.readonly
    after=disk.run(reader)
    assert [(r['status'],r['bytes']) for r in after['files']]==[(0,len(payloads[n])) for n in disk.names]
    assert all(r['status']==-2 for r in after['stages'])


def test_region_fonts_remove_returns_to_the_missing_state(tmp_path):
    disk=Disk('fonts');reader,deleter,_=workers(tmp_path,disk)
    for index in range(3):disk.run(deleter,1,index)
    assert all(r['status']==-2 for r in disk.run(reader)['files'])
    assert disk.data[disk.directory+'/unrelated.bin']==b'untouched' and disk.readonly


@pytest.mark.parametrize('fault,status',[('tmp_readonly','-30'),('directory_symlink','-40')])
def test_region_fonts_refuse_unexpected_tmp_state_before_any_change(tmp_path,fault,status):
    disk=Disk('fonts',present=False);disk.fault=fault;before=dict(disk.data)
    reader=resourceworker.build('fonts',tmp_path/'inspect')
    with pytest.raises(ValueError,match='status='+status):disk.run(reader)
    assert disk.data==before and not [e for e in disk.events if e[0]!='open_directory']


@pytest.mark.parametrize('fault',['space','short_write','fsync','rename'])
def test_region_font_faults_never_publish_a_partial_font(tmp_path,fault):
    disk=Disk('fonts',present=False,directory=False);name=disk.names[0];data=b'font'*64
    _,writer,_=workers(tmp_path,disk,font_targets({name:data}))
    if fault=='rename':
        disk.run(writer,2,payload=data);disk.fault=fault
        with pytest.raises(ValueError):disk.run(writer,3)
    else:
        disk.fault=fault
        with pytest.raises(ValueError):disk.run(writer,2,payload=data)
    assert disk.directory+'/'+name not in disk.data and disk.readonly
