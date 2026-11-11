"""The Cloudflare Access service token in front of the custom server.

A server of one's own put behind Cloudflare Access lets a request through
only when it carries the two headers of a service token, beside whatever key
the server itself asks for. The token is kept apart from the settings and
their keys - in Windows' Credential Manager, encrypted to this account and
this machine and never roaming with the profile - so that one file leaking
is not both locks open.

The tests point DIKTE_CREDENTIAL_FILE at a file in their sandbox, since no
folder they redirect reaches the Credential Manager.
"""

import json
import os
import sys

TARGET = "Dikte/custom-server-access"
_COMMENT = "Dikte: Cloudflare Access service token for the custom server"


def store_file():
    """The file standing in for the Credential Manager, or "" where it is
    the Credential Manager itself."""
    return os.environ.get("DIKTE_CREDENTIAL_FILE", "")


def supported():
    return bool(store_file()) or sys.platform == "win32"


def load():
    """(client id, client secret), or two empty strings: nothing is stored,
    or the store could not be read, which is said on stderr - a request then
    goes without the token, and Cloudflare's refusal names the problem."""
    try:
        if store_file():
            try:
                with open(store_file(), encoding="utf-8") as fh:
                    stored = json.load(fh)
            except FileNotFoundError:
                return "", ""
            return stored.get("id", ""), stored.get("secret", "")
        if sys.platform == "win32":
            return _cred_read(TARGET)
    except (OSError, ValueError) as exc:
        print(f"dikte: the Cloudflare Access token could not be read ({exc})",
              file=sys.stderr)
    return "", ""


def save(client_id, secret):
    """Store the token; both halves empty removes it. Raises OSError."""
    client_id, secret = client_id.strip(), secret.strip()
    if store_file():
        if client_id or secret:
            with open(store_file(), "w", encoding="utf-8") as fh:
                json.dump({"id": client_id, "secret": secret}, fh)
        elif os.path.exists(store_file()):
            os.remove(store_file())
    elif sys.platform == "win32":
        if client_id or secret:
            _cred_write(TARGET, client_id, secret)
        else:
            _cred_delete(TARGET)


def headers():
    """The two headers Cloudflare Access reads, or none while either half is
    missing: half a token is turned away as surely as none."""
    client_id, secret = load()
    if not (client_id and secret):
        return {}
    return {"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": secret}


# --- Windows' Credential Manager -------------------------------------------

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def _advapi():
    import ctypes
    from ctypes import wintypes

    class Credential(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                    ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                    ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD),
                    ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                    ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                    ("UserName", wintypes.LPWSTR)]

    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    pointer = ctypes.POINTER(Credential)
    dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(pointer)]
    dll.CredReadW.restype = wintypes.BOOL
    dll.CredWriteW.argtypes = [pointer, wintypes.DWORD]
    dll.CredWriteW.restype = wintypes.BOOL
    dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    dll.CredDeleteW.restype = wintypes.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return ctypes, dll, Credential


def _failed(ctypes, what):
    code = ctypes.get_last_error()
    return OSError(code, f"{what}: {ctypes.FormatError(code).strip()}")


def _cred_read(target):
    ctypes, dll, Credential = _advapi()
    found = ctypes.POINTER(Credential)()
    if not dll.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
        if ctypes.get_last_error() == _ERROR_NOT_FOUND:
            return "", ""
        raise _failed(ctypes, "Credential Manager read")
    try:
        entry = found.contents
        blob = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
        return entry.UserName or "", blob.decode("utf-16-le")
    finally:
        dll.CredFree(found)


def _cred_write(target, user, secret):
    ctypes, dll, Credential = _advapi()
    blob = secret.encode("utf-16-le")
    buffer = (ctypes.c_ubyte * max(1, len(blob))).from_buffer_copy(blob or b"\0")
    entry = Credential(Type=_CRED_TYPE_GENERIC, TargetName=target, Comment=_COMMENT,
                       CredentialBlobSize=len(blob),
                       CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=_CRED_PERSIST_LOCAL_MACHINE, UserName=user)
    if not dll.CredWriteW(ctypes.byref(entry), 0):
        raise _failed(ctypes, "Credential Manager write")


def _cred_delete(target):
    ctypes, dll, _ = _advapi()
    if not dll.CredDeleteW(target, _CRED_TYPE_GENERIC, 0) \
            and ctypes.get_last_error() != _ERROR_NOT_FOUND:
        raise _failed(ctypes, "Credential Manager delete")
