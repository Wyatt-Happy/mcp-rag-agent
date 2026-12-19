"""Pinned OpenSSH transport; neither API input nor paths become shell code."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
from threading import Event, Thread

from django.conf import settings
from documents.verification import _file_identity


class BackupUnavailable(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def target_path(value):
    if (type(value) is not str or not 1 <= len(value) <= 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or '\\' in value or not value.startswith('/')
            or '..' in PurePosixPath(value).parts):
        raise ValueError('Invalid backup destination')
    normalized = str(PurePosixPath(value))
    if normalized == '/' or normalized != value.rstrip('/'):
        raise ValueError('Invalid backup destination')
    return normalized


def profiles():
    values = getattr(settings, 'MCP_RAG_BACKUP_TARGET_PROFILES', [])
    if type(values) not in {list, tuple} or len(values) > 20:
        raise BackupUnavailable('target_profile_invalid')
    rows, seen = [], set()
    for value in values:
        if (type(value) is not dict or type(value.get('id')) is not str
                or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value['id']) is None
                or value['id'] in seen or type(value.get('label')) is not str
                or not 1 <= len(value['label']) <= 120
                or any(ord(char) < 32 for char in value['label'])):
            raise BackupUnavailable('target_profile_invalid')
        seen.add(value['id'])
        rows.append(value)
    return rows


def _private_file(value, *, secret=False):
    if (type(value) is not str or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or any(char in value for char in ('%', '"'))):
        raise BackupUnavailable('transport_configuration_invalid')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise BackupUnavailable('transport_configuration_invalid')
    try:
        if any(item.is_symlink() or item.is_junction() for item in (path, *path.parents)):
            raise BackupUnavailable('transport_configuration_invalid')
        metadata = path.stat()
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                or not 1 <= metadata.st_size <= 65536
                or secret and os.name != 'nt' and metadata.st_mode & 0o077):
            raise BackupUnavailable('transport_configuration_invalid')
        data = path.read_bytes()
        if len(data) != metadata.st_size or _file_identity(path.stat()) != _file_identity(metadata):
            raise BackupUnavailable('transport_configuration_changed')
        return path, data
    except OSError:
        raise BackupUnavailable('transport_configuration_unavailable') from None


def target_profile(profile_id):
    profile = next((item for item in profiles() if item['id'] == profile_id), None)
    if profile is None:
        raise BackupUnavailable('target_not_configured')
    required = {'id', 'label', 'host', 'port', 'username', 'identity_file',
                'known_hosts_file', 'host_key_sha256', 'credential_revision', 'allowed_roots'}
    if (set(profile) != required or type(profile['host']) is not str
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}', profile['host']) is None
            or type(profile['port']) is not int or not 1 <= profile['port'] <= 65535
            or type(profile['username']) is not str
            or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,63}', profile['username']) is None
            or type(profile['credential_revision']) is not int or profile['credential_revision'] < 1
            or type(profile['allowed_roots']) is not list or not 1 <= len(profile['allowed_roots']) <= 20):
        raise BackupUnavailable('target_profile_invalid')
    try:
        roots = [target_path(item) for item in profile['allowed_roots']]
    except ValueError:
        raise BackupUnavailable('target_profile_invalid') from None
    key_path, key_bytes = _private_file(profile['identity_file'], secret=True)
    known_path, known_bytes = _private_file(profile['known_hosts_file'])
    hostname = profile['host'] if profile['port'] == 22 else f"[{profile['host']}]:{profile['port']}"
    matched = False
    try:
        for line in known_bytes.decode('ascii').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            fields = line.split()
            if len(fields) < 3 or fields[0] != hostname:
                raise BackupUnavailable('host_identity_not_pinned')
            key = base64.b64decode(fields[2], validate=True)
            observed = 'SHA256:' + base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip('=')
            if observed != profile['host_key_sha256']:
                raise BackupUnavailable('host_identity_mismatch')
            matched = True
    except (UnicodeError, ValueError, TypeError):
        raise BackupUnavailable('host_identity_not_pinned') from None
    if not matched:
        raise BackupUnavailable('host_identity_not_pinned')
    executable = getattr(settings, 'MCP_RAG_BACKUP_SSH_EXECUTABLE', '') or shutil.which('ssh')
    if not executable or not Path(executable).is_file():
        raise BackupUnavailable('ssh_runtime_unavailable')
    result = {**profile, 'allowed_roots': roots, 'identity_file': str(key_path),
              'known_hosts_file': str(known_path), 'ssh_executable': str(executable)}
    result['fingerprint'] = digest({
        **profile, 'identity_file_sha256': hashlib.sha256(key_bytes).hexdigest(),
        'known_hosts_sha256': hashlib.sha256(known_bytes).hexdigest()})
    return result


def allowed_destination(profile, root):
    path = PurePosixPath(target_path(root))
    if not any(path.is_relative_to(PurePosixPath(item)) for item in profile['allowed_roots']):
        raise ValueError('Backup destination outside controlled roots')
    return str(path)


def _ssh_arguments(profile, program):
    return [profile['ssh_executable'], '-F', 'NUL' if os.name == 'nt' else '/dev/null',
        '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', 'UserKnownHostsFile="' + Path(profile['known_hosts_file']).as_posix() + '"',
        '-o', 'GlobalKnownHostsFile=' + ('NUL' if os.name == 'nt' else '/dev/null'),
        '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none',
        '-o', 'PasswordAuthentication=no', '-o', 'KbdInteractiveAuthentication=no',
        '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
        '-o', 'ClearAllForwardings=yes', '-o', 'RequestTTY=no',
        '-o', 'ConnectTimeout=10', '-o', 'ConnectionAttempts=1',
        '-i', profile['identity_file'], '-p', str(profile['port']),
        '-l', profile['username'], profile['host'], 'python3 -c ' + shlex.quote(program)]


def exchange(profile, program, payload, *, stream=None, length=0, timeout_seconds=None):
    """Bounded subprocess I/O. Remote program is a source constant, never input."""
    raw = canonical(payload)
    if len(raw) > 16384 or type(length) is not int or not 0 <= length <= 8 * 1024 * 1024:
        raise ValueError('Backup transport request too large')
    if stream is not None:
        raw += b'\n'
    timeout_seconds = timeout_seconds or (120 if stream is not None else 25)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 900:
        raise ValueError('Backup transport deadline invalid')
    environment = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR',
        'TEMP', 'TMP') if key in os.environ}
    environment.update(LANG='C', LC_ALL='C')
    try:
        process = subprocess.Popen(_ssh_arguments(profile, program), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except OSError:
        raise BackupUnavailable('ssh_runtime_unavailable') from None
    output, errors, overflow = bytearray(), bytearray(), Event()

    def read(stream, destination, maximum):
        try:
            while block := stream.read(4096):
                if len(destination) + len(block) > maximum:
                    overflow.set()
                    process.kill()
                    return
                destination.extend(block)
        except OSError:
            overflow.set()
        finally:
            stream.close()

    def write():
        try:
            process.stdin.write(raw)
            remaining = length
            while stream is not None and remaining:
                block = stream.read(min(65536, remaining))
                if not block:
                    overflow.set()
                    break
                process.stdin.write(block)
                remaining -= len(block)
            process.stdin.close()
        except (OSError, ValueError):
            pass

    threads = [Thread(target=read, args=(process.stdout, output, 65536), daemon=True),
               Thread(target=read, args=(process.stderr, errors, 8192), daemon=True),
               Thread(target=write, daemon=True)]
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        process.wait(timeout=3)
    finally:
        for thread in threads:
            thread.join(timeout=1)
    if timed_out:
        raise BackupUnavailable('connection_timeout')
    if overflow.is_set() or any(thread.is_alive() for thread in threads):
        raise BackupUnavailable('transport_response_invalid')
    if process.returncode != 0:
        message = bytes(errors).lower()
        code = ('host_identity_mismatch' if b'host key' in message or b'host identification' in message
                else 'authentication_failed' if b'permission denied' in message
                else 'remote_runtime_unavailable' if b'python3' in message and b'not found' in message
                else 'connection_unavailable')
        raise BackupUnavailable(code)
    try:
        result = json.loads(bytes(output))
    except (ValueError, UnicodeError):
        raise BackupUnavailable('transport_response_invalid') from None
    if type(result) is not dict:
        raise BackupUnavailable('transport_response_invalid')
    return result


PROBE_PROGRAM = r'''
import json,os,pathlib,stat,sys,uuid
result={'ok':False,'code':'target_probe_failed'}
probe=None
owned=None
directory=None
try:
    value=json.loads(sys.stdin.buffer.read(16385))
    if set(value)!={'root','allowed_roots','probe_id','minimum_bytes'}:
        raise ValueError('target_probe_invalid')
    token=str(uuid.UUID(value['probe_id']))
    if token!=value['probe_id'] or type(value['minimum_bytes']) is not int or value['minimum_bytes']<1:
        raise ValueError('target_probe_invalid')
    root=pathlib.PurePosixPath(value['root'])
    if not root.is_absolute() or '..' in root.parts or str(root)!=value['root'] or str(root)=='/':
        raise ValueError('target_path_forbidden')
    if not any(root.is_relative_to(pathlib.PurePosixPath(item)) for item in value['allowed_roots']):
        raise ValueError('target_path_forbidden')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    directory=os.open('/',flags)
    for part in root.parts[1:]:
        child=os.open(part,flags,dir_fd=directory)
        os.close(directory);directory=child
    if os.fstat(directory).st_mode&0o022:
        raise ValueError('target_path_forbidden')
    usage=os.fstatvfs(directory)
    free,total=usage.f_bavail*usage.f_frsize,usage.f_blocks*usage.f_frsize
    if free<value['minimum_bytes']:
        raise ValueError('target_space_insufficient')
    probe='.mcp-rag-probe-'+token
    data=('mcp-rag-probe:'+token).encode('ascii')
    fd=os.open(probe,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=directory)
    with os.fdopen(fd,'wb') as writer:
        owned=os.fstat(writer.fileno())
        writer.write(data);writer.flush();os.fsync(writer.fileno())
    renamed=probe+'-commit'
    try:
        os.stat(renamed,dir_fd=directory,follow_symlinks=False)
        raise ValueError('target_probe_changed')
    except FileNotFoundError:pass
    os.rename(probe,renamed,src_dir_fd=directory,dst_dir_fd=directory);probe=renamed
    os.fsync(directory)
    with os.fdopen(os.open(probe,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory),'rb') as reader:
        if reader.read(len(data)+1)!=data:
            raise ValueError('target_probe_readback_failed')
    current=os.stat(probe,dir_fd=directory,follow_symlinks=False)
    if (current.st_dev,current.st_ino)!=(owned.st_dev,owned.st_ino):
        raise ValueError('target_probe_changed')
    os.unlink(probe,dir_fd=directory);probe=None
    os.fsync(directory)
    result={'ok':True,'code':'available','root':str(root),'free_bytes':free,
            'total_bytes':total,'probe_removed':True}
except ValueError as error:
    code=str(error)
    allowed={'target_probe_invalid','target_path_forbidden','target_directory_missing',
        'target_not_directory','target_space_insufficient','target_probe_readback_failed','target_probe_changed'}
    result={'ok':False,'code':code if code in allowed else 'target_probe_failed'}
except PermissionError:
    result={'ok':False,'code':'target_not_writable'}
except FileNotFoundError:
    result={'ok':False,'code':'target_directory_missing'}
except NotADirectoryError:
    result={'ok':False,'code':'target_not_directory'}
except (OSError,TypeError,KeyError):
    result={'ok':False,'code':'target_probe_failed'}
finally:
    if probe is not None and owned is not None:
        try:
            current=os.stat(probe,dir_fd=directory,follow_symlinks=False)
            if (current.st_dev,current.st_ino)!=(owned.st_dev,owned.st_ino):
                raise OSError()
            os.unlink(probe,dir_fd=directory);os.fsync(directory)
        except OSError:
            result={'ok':False,'code':'target_probe_cleanup_failed'}
    if directory is not None:
        os.close(directory)
print(json.dumps(result,sort_keys=True,separators=(',',':')))
'''


def probe_destination(profile, root, *, probe_id, minimum_bytes):
    root = allowed_destination(profile, root)
    result = exchange(profile, PROBE_PROGRAM, {'root': root,
        'allowed_roots': profile['allowed_roots'], 'probe_id': str(probe_id),
        'minimum_bytes': minimum_bytes})
    if type(result.get('ok')) is not bool or type(result.get('code')) is not str:
        raise BackupUnavailable('transport_response_invalid')
    if result['ok'] and (set(result) != {'ok', 'code', 'root', 'free_bytes', 'total_bytes', 'probe_removed'}
            or result['root'] != root or result['code'] != 'available' or result['probe_removed'] is not True
            or any(type(result[key]) is not int for key in ('free_bytes', 'total_bytes'))
            or not 0 < minimum_bytes <= result['free_bytes'] <= result['total_bytes']):
        raise BackupUnavailable('transport_response_invalid')
    allowed = {'available', 'target_probe_invalid', 'target_path_forbidden', 'target_directory_missing',
        'target_not_directory', 'target_space_insufficient', 'target_probe_readback_failed',
        'target_probe_changed', 'target_probe_failed', 'target_not_writable', 'target_probe_cleanup_failed'}
    if result['code'] not in allowed or not result['ok'] and set(result) != {'ok', 'code'}:
        raise BackupUnavailable('transport_response_invalid')
    return result
