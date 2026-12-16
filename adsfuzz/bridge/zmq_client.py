"""ZeroMQ client for the C++ ``adsfuzz_bridge`` ROS 2 node."""
from __future__ import annotations

import json
import time
from typing import Any, Dict

from .base import Bridge, BridgeError


class ZmqBridge(Bridge):
    backend_name = "ss2"

    def __init__(self, endpoint: str = "tcp://127.0.0.1:7777", timeout_s: float = 600.0, **_):
        import zmq  # imported lazily so the lite backend has no hard dependency

        self._zmq = zmq
        self.endpoint = endpoint
        self.timeout_ms = int(timeout_s * 1000)
        self.ctx = zmq.Context.instance()
        self._connect()

    def _connect(self):
        zmq = self._zmq
        self.sock = self.ctx.socket(zmq.REQ)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        self.sock.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        self.sock.connect(self.endpoint)

    def request(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        try:
            self.sock.send_string(json.dumps(msg))
            return json.loads(self.sock.recv_string())
        except self._zmq.error.Again as e:
            # REQ socket is now in a bad state: recreate so callers may retry
            self.sock.close()
            self._connect()
            raise BridgeError(f"bridge timeout on op {msg.get('op')!r}") from e

    def wait_ready(self, timeout_s: float = 300.0, poll_s: float = 2.0) -> dict:
        """Poll ``hello`` until the bridge answers (stack start-up can be slow)."""
        deadline = time.time() + timeout_s
        old = self.timeout_ms
        self.timeout_ms = int(poll_s * 1000)
        self.sock.close()
        self._connect()
        try:
            while time.time() < deadline:
                try:
                    return self.hello()
                except BridgeError:
                    continue
            raise BridgeError(f"bridge at {self.endpoint} not ready after {timeout_s}s")
        finally:
            self.timeout_ms = old
            self.sock.close()
            self._connect()
