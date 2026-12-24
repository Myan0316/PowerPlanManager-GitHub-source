"""The ordinary user's independent, nonvolatile v2 owner anchor publisher.

Only the enrollment transaction uses this private port. It cannot reopen an
existing anchor for writing and never deletes, repairs, or changes ACLs.
"""

from contextlib import ExitStack, contextmanager
import ctypes as C

from desktop.rules.rule_native_profile import _ObjectAttributes, _UnicodeString, _UTF16, _bind, _complete, _needed
from desktop.rules.rule_owner_anchor import AnchorStatus, Phase, _MAX_BYTES, _ANCHOR_VALUE, read_anchor


_HANDLE, _U32, _I32, _W = C.c_void_p, C.c_uint32, C.c_int32, C.c_wchar_p
_QUERY, _SET, _CREATE, _ENUMERATE, _READ_CONTROL = 1, 2, 4, 8, 0x20000
_OPEN_LINK = 8
_NOT_FOUND, _CREATED_NEW_KEY, _OPENED_EXISTING_KEY = 2, 1, 2
_NAMES = ("Software", "PowerPlanManager", "RuleJournalOwnershipV2")


class _FixedRecord:
    def __init__(self, raw):
        self.raw = raw

    def read_value(self):
        return self.raw


class NativeEnrollmentAnchor:
    def __init__(self, profile):
        self.profile = profile
        a, n = C.WinDLL("advapi32.dll", winmode=0x800), C.WinDLL("ntdll.dll", winmode=0x800)
        p, d = C.POINTER(_HANDLE), C.POINTER(_U32)
        self._current = _bind(a, "RegOpenCurrentUser", _I32, _U32, p)
        self._open = _bind(a, "RegOpenKeyExW", _I32, _HANDLE, _W, _U32, _U32, p)
        self._create = _bind(n, "NtCreateKey", _I32, p, _U32, C.POINTER(_ObjectAttributes),
                             _U32, _HANDLE, _U32, d)
        self._get = _bind(a, "RegQueryValueExW", _I32, _HANDLE, _W, d, d, _HANDLE, d)
        self._set = _bind(a, "RegSetValueExW", _I32, _HANDLE, _W, _U32, _U32, _HANDLE, _U32)
        self._flush = _bind(a, "RegFlushKey", _I32, _HANDLE)
        self._close = _bind(a, "RegCloseKey", _I32, _HANDLE)
        self._name = _bind(n, "NtQueryKey", _I32, _HANDLE, _I32, _HANDLE, _U32, d)
        self.root = "\\REGISTRY\\USER\\" + profile.caller.sid

    def _keep(self, stack, handle):
        _needed(type(handle) is int and 0 < handle < C.c_void_p(-16).value)
        stack.callback(lambda: _needed(self._close(handle) == 0))
        return handle

    def _verify(self, handle, expected):
        self.profile.verify()
        buffer = C.create_string_buffer(2048)
        actual = _U32()
        # KeyNameInformation: ULONG byte length followed by counted UTF-16.
        rc = self._name(handle, 3, buffer, len(buffer), C.byref(actual))
        _needed(rc == 0 and 4 < actual.value <= len(buffer))
        count = _U32.from_buffer_copy(buffer).value
        _needed(count == actual.value - 4 and count % 2 == 0)
        name = buffer.raw[4:actual.value].decode("utf-16-le", "strict")
        _needed(name.casefold() == expected.casefold())
        # Native canonical name alone does not exclude a just-opened link.
        length = _U32()
        _needed(self._get(handle, "SymbolicLinkValue", None, None, None, C.byref(length)) == _NOT_FOUND)

    def _root_key(self, stack):
        self.profile.verify()
        out = _HANDLE()
        _needed(self._current(_QUERY | _ENUMERATE, C.byref(out)) == 0)
        key = self._keep(stack, out.value)
        self._verify(key, self.root)
        return key

    def _subkey(self, stack, parent, name, access):
        out = _HANDLE()
        status = self._open(parent, name, _OPEN_LINK, access, C.byref(out))
        if status == _NOT_FOUND and not out.value:
            return None
        _needed(status == 0)
        return self._keep(stack, out.value)

    def _create_key(self, stack, parent, name, access, still_consented):
        out, disposition = _HANDLE(), _U32()
        _needed(name in _NAMES[1:])
        wire = (_UTF16 * (len(name) + 1))(*(ord(ch) for ch in name))
        text = _UnicodeString(2 * len(name), C.sizeof(wire), wire)
        # Pinned direct parent and leaf only. Refuse reparsing, rather than
        # using path-based RegCreateKeyEx after a separate link check.
        attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(text), 0x1140, None, None)
        still_consented()
        status = _complete(self._create(C.byref(out), access, C.byref(attrs), 0, None, 0,
                                        C.byref(disposition)),
                           out, disposition, attrs, text, wire)
        _needed(status == 0)
        key = self._keep(stack, out.value)
        _needed(disposition.value in (_CREATED_NEW_KEY, _OPENED_EXISTING_KEY))
        return key, disposition.value == _CREATED_NEW_KEY

    def _value(self, handle):
        raw, length, kind = C.create_string_buffer(_MAX_BYTES), _U32(_MAX_BYTES), _U32()
        rc = self._get(handle, _ANCHOR_VALUE, None, C.byref(kind), raw, C.byref(length))
        if rc == _NOT_FOUND:
            return None
        _needed(rc == 0 and kind.value == 3 and 0 < length.value <= _MAX_BYTES)  # REG_BINARY
        return raw.raw[:length.value]

    def _locate(self, stack):
        key, name = self._root_key(stack), self.root
        for index, component in enumerate(_NAMES):
            owner_checked = index > 0
            key = self._subkey(stack, key, component, _QUERY | (_ENUMERATE if index < 2 else 0)
                               | (_READ_CONTROL if owner_checked else 0))
            if key is None:
                return None
            name += "\\" + component
            self._verify(key, name)
            if owner_checked:
                self.profile.windows.descriptor(key, self.profile.caller.sid, registry=True)
        return key

    def absent(self):
        """Distinguish proven absent key from an existing empty/invalid value."""
        with ExitStack() as stack:
            return self._locate(stack) is None

    def read_value(self):
        with ExitStack() as stack:
            key = self._locate(stack)
            if key is None:
                return None
            raw = self._value(key)
            _needed(raw is not None)
            return raw

    @contextmanager
    def create_new(self, still_consented):
        """Yield a narrowly scoped fresh-key writer, never an existing anchor."""
        with ExitStack() as stack:
            root = self._root_key(stack)
            software = self._subkey(stack, root, _NAMES[0], _QUERY | _CREATE | _ENUMERATE)
            _needed(software is not None)
            software_name = self.root + "\\" + _NAMES[0]
            self._verify(software, software_name)
            access = _QUERY | _CREATE | _ENUMERATE | _READ_CONTROL
            app = self._subkey(stack, software, _NAMES[1], access)
            if app is None:
                app, created = self._create_key(stack, software, _NAMES[1], access, still_consented)
                _needed(created)
            app_name = software_name + "\\" + _NAMES[1]
            self._verify(app, app_name)
            acl = self.profile.windows.descriptor(app, self.profile.caller.sid, registry=True)

            def checked_app():
                self._verify(app, app_name)
                _needed(self.profile.windows.descriptor(app, self.profile.caller.sid, registry=True) == acl)

            checked_app()
            key, new = self._create_key(stack, app, _NAMES[2], _QUERY | _SET | _READ_CONTROL, still_consented)
            _needed(new)
            key_name = app_name + "\\" + _NAMES[2]
            self._verify(key, key_name)
            security = self.profile.windows.descriptor(key, self.profile.caller.sid, registry=True)
            expected, live = None, True

            def verify():
                _needed(live)
                checked_app()
                self._verify(key, key_name)
                _needed(self.profile.windows.descriptor(key, self.profile.caller.sid, registry=True) == security)

            def put(raw):
                nonlocal expected
                new = read_anchor(_FixedRecord(raw))
                before = read_anchor(_FixedRecord(expected))
                _needed(new.status is AnchorStatus.PRESENT)
                record = new._record
                _needed(record.profile_binding == self.profile.binding)
                if expected is None:
                    _needed(record.phase is Phase.PROVISIONING_UNARMED)
                else:
                    prior = before._record
                    _needed(prior is not None and prior.phase is Phase.PROVISIONING_UNARMED
                            and record.phase is Phase.ENROLLED_UNARMED
                            and prior.owner_id == record.owner_id)
                verify()
                _needed(self._value(key) == expected)
                buffer = C.create_string_buffer(raw)
                still_consented()
                _needed(self._set(key, _ANCHOR_VALUE, 0, 3, buffer, len(raw)) == 0)
                _needed(self._flush(key) == 0)
                verify()
                _needed(self._value(key) == raw and self.read_value() == raw)
                expected = raw

            try:
                yield put
            finally:
                live = False
