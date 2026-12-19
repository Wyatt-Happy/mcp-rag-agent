"""Prepare empty Docker volumes. All keys are local to one Compose project."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import json
import os
from pathlib import Path
import secrets

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


APP_UID = 10001
POSTGRES_UID = 70  # postgres:17.6-alpine3.22
INSTANCE = Path('/instance')
RUNTIME = Path('/runtime')


def write(path, data, uid=APP_UID, mode=0o400):
    with path.open('xb') as stream:
        stream.write(data)
    os.chown(path, uid, uid)
    path.chmod(mode)


def certificate(folder, name, hosts, uid):
    # Sign each leaf with a separate, short-lived-in-memory CA key.
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f'Workspace {name} local CA')])
    common = (x509.CertificateBuilder().issuer_name(ca_name)
              .not_valid_before(now - timedelta(minutes=10)).not_valid_after(now + timedelta(days=3650)))
    ca = (common.subject_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number())
          .add_extension(issuer, critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                         key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None),
                         critical=True)
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (common.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(issuer),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(hosts), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    write(folder / 'server.key', key.private_bytes(serialization.Encoding.PEM,
          serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), uid)
    write(folder / 'server.crt', leaf.public_bytes(serialization.Encoding.PEM), uid)
    write(INSTANCE / f'{name}-ca.crt', ca.public_bytes(serialization.Encoding.PEM))


def initialize():
    os.umask(0o077)
    marker = RUNTIME / '.instance'
    if marker.exists():
        config = json.loads((INSTANCE / 'keys.json').read_text())
        if config['id'] != marker.read_text():
            raise RuntimeError('Instance volumes do not match. Restore the matching set.')
        print('Existing instance retained')
        return
    for folder in (RUNTIME, INSTANCE, Path('/signer'), Path('/anchors'), Path('/https'), Path('/db-auth'),
                   Path('/redis-auth')):
        if any(folder.iterdir()):
            raise RuntimeError('Incomplete installation. Check the volumes before retrying.')
        os.chown(folder, APP_UID, APP_UID)
        folder.chmod(0o700)
    db = Path('/db-auth')
    os.chown(db, POSTGRES_UID, POSTGRES_UID)
    config = {'id': 'ws-' + secrets.token_hex(8), 'django': secrets.token_urlsafe(64),
              'mfa': Fernet.generate_key().decode(), 'db': secrets.token_hex(32),
              'redis': secrets.token_hex(32)}
    write(INSTANCE / 'keys.json', json.dumps(config).encode())
    write(INSTANCE / 'machine-id', secrets.token_hex(16).encode())
    write(db / 'admin', secrets.token_hex(32).encode(), POSTGRES_UID)
    write(db / 'client', config['db'].encode(), POSTGRES_UID)
    # Only the Redis service mounts this read-only volume.
    Path('/redis-auth').chmod(0o755)
    write(Path('/redis-auth/redis.conf'), (
        'bind 0.0.0.0\nprotected-mode yes\nsave ""\nappendonly no\nmaxmemory 256mb\n'
        'maxmemory-policy noeviction\nrequirepass ' + config['redis'] + '\n').encode(), mode=0o444)
    certificate(db, 'database', [x509.DNSName('database')], POSTGRES_UID)
    certificate(Path('/https'), 'localhost', [x509.DNSName('localhost'),
                x509.IPAddress(ip_address('127.0.0.1'))], APP_UID)
    write(marker, config['id'].encode())
    print('Created per-instance credentials. Create the first administrator in the web browser.')


if __name__ == '__main__':
    initialize()
