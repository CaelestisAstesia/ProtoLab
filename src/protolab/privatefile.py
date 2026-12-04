"""Create a private new trace or instance descriptor, including Windows ACLs."""
import os


def private_file(path):
    if os.name != "nt":
        return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
    import msvcrt
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
    finally:
        token.Close()
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(A;;FA;;;SY)(A;;FA;;;" + win32security.ConvertSidToStringSid(user) + ")",
        win32security.SDDL_REVISION_1)
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    handle = win32file.CreateFile(str(path), win32con.GENERIC_WRITE, win32con.FILE_SHARE_READ,
                                  attributes, win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None)
    return os.fdopen(msvcrt.open_osfhandle(handle.Detach(), os.O_BINARY | os.O_WRONLY), "wb")
