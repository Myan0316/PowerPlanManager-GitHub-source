"""Test helpers for the T003 elevation transport and server loop."""

import os
import socket
import struct
import time
import uuid

from core.platform import elevation

PLAN_A = "11111111-1111-4111-8111-111111111111"
PLAN_B = "22222222-2222-4222-8222-222222222222"
PLAN_C = "33333333-3333-4333-8333-333333333333"
GROUP = "7516b95f-f776-4464-8c53-06167f40cc99"
SETTING = "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"
OTHER_SETTING = "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"


class SocketChannel:
    """Same length-prefixed JSON framing as the pipe, over a socket pair."""

    def __init__(self, sock):
        self.sock = sock
        self._buffer = b""
        self.closed = False

    def _recv_exact(self, size):
        while len(self._buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("socket closed")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def read_frame(self):
        header = self._recv_exact(4)
        (length,) = struct.unpack("<I", header)
        if length < 2 or length > elevation.MAX_MESSAGE:
            raise elevation.ElevationProtocolError("bad length")
        return elevation.decode_json(self._recv_exact(length))

    def write_frame(self, message):
        self.sock.sendall(elevation.encode_frame(message))

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


class RecordingExecutor:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def __call__(self, session, command, payload):
        self.calls.append((command, payload))
        result = self.results.get(command, {"Changed": True})
        if isinstance(result, Exception):
            raise result
        return result


def helper_config(operation="activate", *, parent_pid=None,
                  parent_created=None, **binding):
    session = elevation.SessionConfig(
        operation=operation, **binding
    ).validate()
    identity = elevation.current_identity()
    return elevation_server_config(
        session,
        pipe=elevation.new_pipe_name(),
        session_id=str(uuid.uuid4()),
        expires=int(time.time()) + 60,
        parent_pid=identity["pid"] if parent_pid is None else parent_pid,
        parent_created=(
            identity["created"] if parent_created is None else parent_created
        ),
    )


def elevation_server_config(session, **values):
    from core.platform.elevation_server import HelperConfig
    return HelperConfig(session=session, **values)


def request(config, seq, command, payload, *, session_id=None,
            expires=None, request_id=None):
    message = elevator_request(
        config.session_id if session_id is None else session_id,
        seq,
        config.expires if expires is None else expires,
        command,
        payload,
    )
    if request_id is not None:
        message["RequestId"] = request_id
    return message


def elevator_request(session_id, seq, expires, command, payload):
    return elevation.request_message(session_id, seq, expires, command, payload)


def socket_pair():
    left, right = socket.socketpair()
    return SocketChannel(left), SocketChannel(right)
