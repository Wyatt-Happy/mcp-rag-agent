"""The same bounded receiver source runs through pinned OpenSSH or offline review.

The receiver stores ciphertext only. It does not possess recovery keys, restore
databases, start services, delete generations, or accept arbitrary commands.
"""

RECEIVER_PROGRAM = r'''
import datetime,fcntl,hashlib,json,os,pathlib,re,stat,sys,uuid

def fail(code): raise ValueError(code)
def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def hashed(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}',value) is not None
def identifier(value):
    return type(value) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',value) is not None
def identity(value):
    try: return type(value) is str and str(uuid.UUID(value))==value
    except ValueError: return False
def stable(info):
    return (info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
def opened(parent,name,flags,mode=0o600):
    fd=os.open(name,flags|os.O_NOFOLLOW,mode,dir_fd=parent)
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
        os.close(fd);fail('receiver_file_invalid')
    return fd
def directory(parent,name,create=False):
    if create:
        try: os.mkdir(name,0o700,dir_fd=parent);os.fsync(parent)
        except FileExistsError: pass
    return os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
def existing_root(value,roots):
    path=pathlib.PurePosixPath(value)
    if not path.is_absolute() or str(path)!=value or '..' in path.parts or value=='/':
        fail('target_path_forbidden')
    if not any(path.is_relative_to(pathlib.PurePosixPath(item)) for item in roots):
        fail('target_path_forbidden')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for part in path.parts[1:]:
            child=directory(fd,part);os.close(fd);fd=child
        return fd
    except BaseException: os.close(fd);raise
def read_file(parent,name,maximum):
    fd=opened(parent,name,os.O_RDONLY)
    with os.fdopen(fd,'rb') as reader:
        before=os.fstat(reader.fileno())
        if not 0<=before.st_size<=maximum: fail('receiver_file_invalid')
        raw=reader.read(maximum+1)
        if stable(before)!=stable(os.fstat(reader.fileno())) or len(raw)!=before.st_size: fail('receiver_file_changed')
    return raw
def verify_blob(parent,sha,size):
    if not hashed(sha) or type(size) is not int or not 0<size<=1099511627776: fail('receiver_material_invalid')
    fd=opened(parent,sha,os.O_RDONLY)
    with os.fdopen(fd,'rb') as reader:
        before=os.fstat(reader.fileno());result=hashlib.sha256();count=0
        if before.st_size!=size: fail('receiver_size_mismatch')
        for block in iter(lambda:reader.read(1048576),b''):
            count+=len(block);result.update(block)
        if count!=size or stable(before)!=stable(os.fstat(reader.fileno())) or result.hexdigest()!=sha:
            fail('receiver_hash_mismatch')
def write_file(parent,name,raw):
    fd=opened(parent,name,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    with os.fdopen(fd,'wb') as writer:
        writer.write(raw);writer.flush();os.fsync(writer.fileno())
def read_json(parent,name):
    raw=read_file(parent,name,33554432);value=json.loads(raw)
    if canonical(value)!=raw: fail('receiver_manifest_invalid')
    return value,raw
def marker(generations,backup_id):
    fd=directory(generations,backup_id)
    try:
        value,_=read_json(fd,'COMPLETE')
        if set(value)!={'backup_id','manifest_sha256','source_id','recovery_point_at','restore_verified'} or value['backup_id']!=backup_id or value['restore_verified'] is not False:
            fail('receiver_commit_invalid')
        return value
    finally: os.close(fd)
def material(value):
    if type(value) is not dict or set(value)!={'plain','cipher'}: fail('receiver_material_invalid')
    for name in ('plain','cipher'):
        item=value[name]
        if type(item) is not dict or set(item)!={'sha256','size'} or not hashed(item['sha256']) or type(item['size']) is not int or item['size']<0:
            fail('receiver_material_invalid')
    if value['cipher']['size']!=value['plain']['size']+33: fail('receiver_material_invalid')
    return value['cipher']
def verify_parent_chain(generations,blobs,backup_id,source_id):
    seen=set()
    while backup_id:
        if backup_id in seen or len(seen)>=1000:fail('receiver_parent_invalid')
        seen.add(backup_id)
        committed=marker(generations,backup_id)
        if committed['source_id']!=source_id:fail('receiver_parent_invalid')
        fd=directory(generations,backup_id)
        try: manifest,raw=read_json(fd,'manifest.json')
        finally:os.close(fd)
        if (hashlib.sha256(raw).hexdigest()!=committed['manifest_sha256'] or manifest['backup_id']!=backup_id
                or manifest['source_id']!=source_id or manifest['recovery_point_at']!=committed['recovery_point_at']):
            fail('receiver_parent_invalid')
        for record in [manifest['private_manifest'],*manifest['materials']]:
            item=material({key:record[key] for key in ('plain','cipher')})
            verify_blob(blobs,item['sha256'],item['size'])
        backup_id=manifest['parent_id']
        if backup_id is not None and not identity(backup_id):fail('receiver_parent_invalid')

result={'ok':False,'code':'receiver_unavailable'}
handles=[]
try:
    raw=sys.stdin.buffer.readline(16385)
    if len(raw)>16384: fail('receiver_request_invalid')
    value=json.loads(raw)
    common={'action','root','allowed_roots','source_id'}
    if type(value) is not dict or not common<=set(value) or not identifier(value['source_id']): fail('receiver_request_invalid')
    root=existing_root(value['root'],value['allowed_roots']);handles.append(root)
    if os.fstat(root).st_mode&0o022:fail('target_path_forbidden')
    sources=directory(root,'mcp-rag-backups',True);handles.append(sources)
    source=directory(sources,value['source_id'],True);handles.append(source)
    lock=opened(source,'receiver.lock',os.O_CREAT|os.O_RDWR);handles.append(lock)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    blobs=directory(source,'blobs',True);handles.append(blobs)
    incoming=directory(source,'incoming',True);handles.append(incoming)
    generations=directory(source,'generations',True);handles.append(generations)
    action=value['action']
    if action in {'stat','put'}:
        fields=common|{'sha256','size'}|({'offset','length'} if action=='put' else set())
        if set(value)!=fields or not hashed(value['sha256']) or type(value['size']) is not int or not 0<value['size']<=1099511627776:
            fail('receiver_request_invalid')
        sha,size=value['sha256'],value['size'];partial=sha+'.part'
        complete=False
        try: verify_blob(blobs,sha,size);complete=True;offset=size
        except FileNotFoundError:
            fd=opened(incoming,partial,os.O_CREAT|os.O_RDWR);handles.append(fd)
            offset=os.fstat(fd).st_size
            if not 0<=offset<=size: fail('receiver_size_mismatch')
        if action=='put' and not complete:
            length=value['length']
            if (type(value['offset']) is not int or value['offset']!=offset or type(length) is not int or not 1<=length<=8388608 or offset+length>size):
                fail('receiver_offset_conflict')
            os.lseek(fd,offset,os.SEEK_SET)
            remaining=length
            while remaining:
                block=sys.stdin.buffer.read(min(65536,remaining))
                if not block: fail('receiver_transfer_incomplete')
                position=0
                while position<len(block): position+=os.write(fd,block[position:])
                remaining-=len(block)
            os.fsync(fd);offset+=length
        if not complete and offset==size:
            result_hash=hashlib.sha256();os.lseek(fd,0,os.SEEK_SET)
            for block in iter(lambda:os.read(fd,1048576),b''):result_hash.update(block)
            if result_hash.hexdigest()!=sha:
                os.unlink(partial,dir_fd=incoming);os.fsync(incoming)
                fail('receiver_hash_mismatch')
            os.rename(partial,sha,src_dir_fd=incoming,dst_dir_fd=blobs)
            os.fsync(blobs);os.fsync(incoming);complete=True
        result={'ok':True,'code':'available','offset':offset,'complete':complete}
    elif action=='commit':
        if set(value)!=common|{'manifest_sha256','manifest_size','backup_id'} or not identity(value['backup_id']):
            fail('receiver_request_invalid')
        sha,size=value['manifest_sha256'],value['manifest_size']
        verify_blob(blobs,sha,size)
        manifest,manifest_raw=read_json(blobs,sha)
        if (type(manifest) is not dict or set(manifest)!={'schema_version','backup_id','source_id','parent_id','configuration_sha256','recovery_point_at','key_id','private_manifest','materials'}
                or manifest['schema_version']!='mcp-rag-sealed-backup/v1' or manifest['backup_id']!=value['backup_id']
                or manifest['source_id']!=value['source_id'] or not hashed(manifest['configuration_sha256'])
                or not identifier(manifest['key_id']) or manifest['parent_id'] is not None and not identity(manifest['parent_id'])
                or type(manifest['materials']) is not list or not 1<=len(manifest['materials'])<=200001):
            fail('receiver_manifest_invalid')
        point=datetime.datetime.fromisoformat(manifest['recovery_point_at'])
        if point.utcoffset()!=datetime.timedelta(0): fail('receiver_manifest_invalid')
        labels=set()
        materials=[material(manifest['private_manifest'])]
        for item in manifest['materials']:
            if type(item) is not dict or set(item)!={'label','plain','cipher'} or type(item['label']) is not str or item['label'] in labels:
                fail('receiver_manifest_invalid')
            labels.add(item['label']);materials.append(material({key:item[key] for key in ('plain','cipher')}))
        if 'database' not in labels:fail('receiver_manifest_invalid')
        for item in materials:verify_blob(blobs,item['sha256'],item['size'])
        parent=manifest['parent_id']
        if parent:
            verify_parent_chain(generations,blobs,parent,value['source_id'])
        committed={'backup_id':value['backup_id'],'manifest_sha256':sha,'source_id':value['source_id'],
            'recovery_point_at':manifest['recovery_point_at'],'restore_verified':False}
        try: latest,_=read_json(source,'latest.json')
        except FileNotFoundError:latest=None
        try:
            previous=marker(generations,value['backup_id'])
            if previous!=committed:fail('receiver_identity_conflict')
        except FileNotFoundError:
            if latest is not None and ((parent is not None and latest['backup_id']!=parent)
                    or parent is None and datetime.datetime.fromisoformat(latest['recovery_point_at'])>point):
                fail('receiver_parent_conflict')
            stage_name='generation-'+value['backup_id']
            stage=directory(incoming,stage_name,True);handles.append(stage)
            for name,content in [('manifest.json',manifest_raw),('COMPLETE',canonical(committed))]:
                try:write_file(stage,name,content)
                except FileExistsError:
                    if read_file(stage,name,33554432)!=content:fail('receiver_identity_conflict')
            os.fsync(stage)
            os.rename(stage_name,value['backup_id'],src_dir_fd=incoming,dst_dir_fd=generations)
            os.fsync(generations);os.fsync(incoming)
        if latest is None or latest['backup_id']==parent or latest==committed or (
                parent is None and datetime.datetime.fromisoformat(latest['recovery_point_at'])<=point):
            temporary='latest-'+str(uuid.uuid4())
            write_file(source,temporary,canonical(committed))
            os.replace(temporary,'latest.json',src_dir_fd=source,dst_dir_fd=source);os.fsync(source)
        elif datetime.datetime.fromisoformat(latest['recovery_point_at'])<point:
            fail('receiver_parent_conflict')
        result={'ok':True,'code':'remote_committed',**committed}
    else:fail('receiver_request_invalid')
except (ValueError,TypeError,KeyError,UnicodeError) as error:
    code=str(error)
    allowed={'target_path_forbidden','receiver_request_invalid','receiver_file_invalid','receiver_file_changed',
        'receiver_material_invalid','receiver_size_mismatch','receiver_hash_mismatch','receiver_manifest_invalid',
        'receiver_commit_invalid','receiver_offset_conflict','receiver_transfer_incomplete','receiver_parent_invalid',
        'receiver_identity_conflict','receiver_parent_conflict'}
    result={'ok':False,'code':code if code in allowed else 'receiver_request_invalid'}
except BlockingIOError:result={'ok':False,'code':'receiver_busy'}
except FileNotFoundError:result={'ok':False,'code':'receiver_dependency_missing'}
except OSError:result={'ok':False,'code':'receiver_storage_unavailable'}
finally:
    for fd in reversed(handles):
        try:os.close(fd)
        except OSError:pass
print(json.dumps(result,sort_keys=True,separators=(',',':')))
'''
