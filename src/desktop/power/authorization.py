"""Optional professional parameter authorization, never usable by automation."""
import threading
import time

from core.power import batch_protocol
from core.platform import elevation


class ParameterGrant:
    """Revocation prevents new steps immediately and drains an in-flight call."""

    def __init__(self):
        self._client = None
        self._lock = threading.Lock()
        self._revoked = threading.Event()
        self._timer = None
        self.expires = 0

    @property
    def active(self):
        return not self._revoked.is_set() and time.time() < self.expires

    def start(self):
        if not elevation.ENTRY_AUTHORIZATION_AVAILABLE:
            raise ValueError("当前版本仅支持保存时按需授权。")
        with self._lock:
            if self._revoked.is_set() or self._client:
                raise ValueError("授权请求已失效。")
            client = elevation.ElevationClient(elevation.SessionConfig(operation="professional"))
            self._client = client.start()
            remaining = client.expires - time.time()
            if self._revoked.is_set() or remaining <= 0:
                self._close_locked()
                raise ValueError("窗口状态已变化或授权到期，请重新确认。")
            self.expires = client.expires
            self._timer = threading.Timer(remaining, self.close)
            self._timer.daemon = True
            self._timer.start()

    def require_budget(self, request):
        if not self.active or self.expires - time.time() < batch_protocol.session_budget(request):
            raise ValueError("剩余授权时间不足，请重新授权并保存。")

    def request(self, command, payload):
        with self._lock:
            if not self.active or not self._client:
                raise elevation.ElevationUnconfirmed("参数授权已结束，需核对本批状态。")
            return self._client.request(command, payload)

    def _close_locked(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._client:
            self._client.close()
            self._client = None
        self.expires = 0

    def close(self):
        self._revoked.set()
        with self._lock:
            self._close_locked()

    def revoke(self):
        # SessionSwitch and VisibleChanged must not block the UI thread.
        self._revoked.set()
        threading.Thread(target=self.close, name="CloseParameterGrant", daemon=True).start()

