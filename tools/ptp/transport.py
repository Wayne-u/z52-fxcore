"""Unified PTP 1.1 transport layer: base protocol, QEMU USB/IP, Linux PyUSB, and SSH stdio (WPD in wpd_bridge.py)."""
from __future__ import annotations

import base64
import json
import shlex
import socket
import struct
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

# USB/IP constants
USBIP_VERSION = 0x0111
USBIP_BUSID = b"1-1"

# PTP 1.1 container types & standard opcodes / response codes
PTP_CMD, PTP_DATA, PTP_RESP = 1, 2, 3
OP_GET_DEVICE_INFO = 0x1001
OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003
OP_GET_STORAGE_IDS = 0x1004

RC_OK = 0x2001
RC_GENERAL_ERROR = 0x2002
RC_SESSION_NOT_OPEN = 0x2003
RC_OP_NOT_SUPPORTED = 0x2005
RC_PARAM_NOT_SUPPORTED = 0x2006
RC_INCOMPLETE_TRANSFER = 0x2007
RC_DEVICE_BUSY = 0x2019
RC_INVALID_PARAM = 0x201D
RC_SESSION_OPEN = 0x201E

NIKON_VID = 0x04B0
Z52_PID = 0x0456


class PtpError(RuntimeError):
    """Raised on PTP transport or protocol errors."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PtpResponse:
    code: int
    params: tuple[int, ...] = ()
    data: bytes = b""


@dataclass(frozen=True)
class PtpDeviceInfo:
    manufacturer: str
    model: str
    version: str
    serial: str
    extension: str
    operations: tuple[int, ...]
    events: tuple[int, ...]


def _ptp_string(buf: bytes, off: int) -> tuple[str, int]:
    if off >= len(buf):
        return "", off
    n = buf[off]
    end = off + 1 + 2 * n
    s = buf[off + 1 : end].decode("utf-16-le", "replace").rstrip("\x00")
    return s, end


def _ptp_array(buf: bytes, off: int, fmt: str = "H") -> tuple[tuple[int, ...], int]:
    n = struct.unpack_from("<I", buf, off)[0]
    w = struct.calcsize(fmt)
    vals = struct.unpack_from(f"<{n}{fmt}", buf, off + 4)
    return tuple(int(v) for v in vals), off + 4 + n * w


def parse_device_info(data: bytes) -> PtpDeviceInfo:
    """Parse a standard PTP 1.1 GetDeviceInfo payload."""
    if len(data) < 12:
        raise PtpError(f"GetDeviceInfo payload too short ({len(data)} B)")
    off = 8
    ext, off = _ptp_string(data, off)
    off += 2  # functional mode
    ops, off = _ptp_array(data, off, "H")
    events, off = _ptp_array(data, off, "H")
    _props, off = _ptp_array(data, off, "H")
    _capf, off = _ptp_array(data, off, "H")
    _imgf, off = _ptp_array(data, off, "H")
    manuf, off = _ptp_string(data, off)
    model, off = _ptp_string(data, off)
    version, off = _ptp_string(data, off)
    serial, off = _ptp_string(data, off)
    return PtpDeviceInfo(
        manufacturer=manuf,
        model=model,
        version=version,
        serial=serial,
        extension=ext,
        operations=ops,
        events=events,
    )


class PtpTransport(ABC):
    """Abstract base class for PTP 1.1 transports."""

    def __init__(self) -> None:
        self._session_open = False

    def __enter__(self) -> PtpTransport:
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @abstractmethod
    def open(self) -> None:
        """Establish low-level transport connection and open PTP session."""

    @abstractmethod
    def close(self) -> None:
        """Close PTP session and underlying transport."""

    @abstractmethod
    def transaction(
        self,
        opcode: int,
        params: Sequence[int] = (),
        *,
        data: bytes | None = None,
        expect_data: bool = False,
    ) -> PtpResponse:
        """Execute one PTP 1.1 operation (CMD -> optional DATA -> RESP)."""

    def get_device_info(self) -> PtpDeviceInfo:
        resp = self.transaction(OP_GET_DEVICE_INFO, expect_data=True)
        if resp.code != RC_OK:
            raise PtpError(f"GetDeviceInfo failed: {resp.code:#06x}", code=resp.code)
        return parse_device_info(resp.data)

    def reopen_session(self, session_id: int = 1) -> None:
        """Close and reopen the PTP session (used to test disconnect/session reset)."""
        if self._session_open:
            try:
                self.transaction(OP_CLOSE_SESSION)
            except Exception:
                pass
            self._session_open = False
        resp = self.transaction(OP_OPEN_SESSION, (session_id,))
        if resp.code not in (RC_OK, RC_SESSION_OPEN):
            raise PtpError(f"OpenSession failed: {resp.code:#06x}", code=resp.code)
        self._session_open = True


class QemuUsbIpTransport(PtpTransport):
    """Direct USB/IP PTP transport talking to QEMU DWC3 (`-machine ...,usbip=unix:<sock>`)."""

    def __init__(self, endpoint: str, *, timeout: float = 20.0, session_id: int = 1) -> None:
        super().__init__()
        self.endpoint = endpoint
        self.timeout = timeout
        self.session_id = session_id
        self._sock: socket.socket | None = None
        self._seq = 0
        self._tid = 0
        self.vid = 0
        self.pid = 0
        self.iface = 0
        self.ep_in = 0
        self.ep_out = 0
        self.ep_int = 0

    def _recvn(self, n: int) -> bytes:
        assert self._sock is not None
        chunks = bytearray()
        while len(chunks) < n:
            part = self._sock.recv(n - len(chunks))
            if not part:
                raise PtpError("USB/IP server closed connection")
            chunks.extend(part)
        return bytes(chunks)

    def _submit(
        self,
        ep: int,
        direction: int,
        length: int = 0,
        setup: bytes = b"\x00" * 8,
        data: bytes = b"",
    ) -> tuple[int, bytes]:
        assert self._sock is not None
        self._seq += 1
        seq = self._seq
        hdr = struct.pack(">IIIII", 1, seq, 0x00010002, direction, ep)
        hdr += struct.pack(">IiiiI", 0, length if direction else len(data), 0, 0, 0) + setup
        self._sock.sendall(hdr + (b"" if direction else data))
        while True:
            r = self._recvn(48)
            cmd, rseq = struct.unpack(">II", r[:8])
            status, actual = struct.unpack(">ii", r[20:28])
            payload = self._recvn(actual) if (direction and actual > 0) else b""
            if cmd == 3 and rseq == seq:
                return status, payload

    def _control(
        self, bm_req: int, b_req: int, w_val: int, w_idx: int, data_or_len: int | bytes
    ) -> bytes:
        setup_in = bool(bm_req & 0x80)
        if setup_in:
            assert isinstance(data_or_len, int)
            length = data_or_len
            out_data = b""
        else:
            assert isinstance(data_or_len, bytes)
            length = len(data_or_len)
            out_data = data_or_len
        setup = struct.pack("<BBHHH", bm_req, b_req, w_val, w_idx, length)
        st, d = self._submit(0, 1 if setup_in else 0, length, setup, out_data)
        if st != 0:
            raise PtpError(f"USB/IP control {bm_req:#04x}/{b_req:#04x} failed: {st}")
        return d

    def _bulk_out(self, data: bytes) -> None:
        st, _ = self._submit(self.ep_out, 0, data=data)
        if st != 0:
            raise PtpError(f"USB/IP bulk OUT ep={self.ep_out} failed: {st}")

    def _bulk_in(self, length: int) -> bytes:
        st, d = self._submit(self.ep_in, 1, length=length)
        if st != 0:
            raise PtpError(f"USB/IP bulk IN ep={self.ep_in} failed: {st}")
        return d

    def open(self) -> None:
        where = self.endpoint
        if where.startswith("unix:"):
            where = where[5:]
        elif where.startswith("tcp:"):
            where = where[4:]
        if "/" in where or ":" not in where:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            sock.connect(where)
        else:
            host, port = where.rsplit(":", 1)
            sock = socket.create_connection((host, int(port)), timeout=self.timeout)
        self._sock = sock
        self._seq = 0
        self._tid = 0

        try:
            # USB/IP OP_REQ_IMPORT (0x8003)
            sock.sendall(struct.pack(">HHI", USBIP_VERSION, 0x8003, 0) + USBIP_BUSID.ljust(32, b"\x00"))
            _ver, _code, status = struct.unpack(">HHI", self._recvn(8))
            if status != 0:
                raise PtpError(f"USB/IP import refused (status={status})")
            _dev_info = self._recvn(312)

            dev = self._control(0x80, 6, 0x0100, 0, 18)
            self.vid, self.pid = struct.unpack("<HH", dev[8:12])
            cfg0 = self._control(0x80, 6, 0x0200, 0, 9)
            total = struct.unpack("<H", cfg0[2:4])[0]
            cfg = self._control(0x80, 6, 0x0200, 0, total)
            config_val = cfg[5]
            self.ep_in = self.ep_out = self.ep_int = 0
            i = 0
            still = False
            while i + 2 <= len(cfg) and cfg[i]:
                ln, ty = cfg[i], cfg[i + 1]
                if ty == 4:
                    still = cfg[i + 5] == 6 or (cfg[i + 5] == 0xFF and self.ep_in == 0)
                    if still:
                        self.iface = cfg[i + 2]
                elif ty == 5 and still:
                    addr, attr = cfg[i + 2], cfg[i + 3] & 3
                    if attr == 2 and (addr & 0x80):
                        self.ep_in = addr & 0x0F
                    elif attr == 2:
                        self.ep_out = addr & 0x0F
                    elif attr == 3:
                        self.ep_int = addr & 0x0F
                i += ln
            if not self.ep_in or not self.ep_out:
                raise PtpError("No Still Image interface with bulk IN/OUT endpoints found")
            self._control(0x00, 9, config_val, 0, b"")

            resp = self.transaction(OP_OPEN_SESSION, (self.session_id,))
            if resp.code not in (RC_OK, RC_SESSION_OPEN):
                raise PtpError(f"OpenSession failed: {resp.code:#06x}", code=resp.code)
            self._session_open = True
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._sock is not None:
            if self._session_open:
                try:
                    self.transaction(OP_CLOSE_SESSION)
                except Exception:
                    pass
                self._session_open = False
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def transaction(
        self,
        opcode: int,
        params: Sequence[int] = (),
        *,
        data: bytes | None = None,
        expect_data: bool = False,
    ) -> PtpResponse:
        if self._sock is None:
            raise PtpError("QemuUsbIpTransport is not open")
        self._tid += 1
        tid = self._tid
        cmd = struct.pack("<IHHI", 12 + 4 * len(params), PTP_CMD, opcode, tid) + b"".join(
            struct.pack("<I", p & 0xFFFFFFFF) for p in params
        )
        self._bulk_out(cmd)
        if data is not None:
            self._bulk_out(struct.pack("<IHHI", 12 + len(data), PTP_DATA, opcode, tid) + data)

        payload = b""
        while True:
            chunk = self._bulk_in(512 * 1024)
            if len(chunk) < 12:
                continue
            ln, ty, code, _rtid = struct.unpack("<IHHI", chunk[:12])
            if ty == PTP_DATA:
                buf = bytearray(chunk)
                while len(buf) < ln:
                    more = self._bulk_in(min(ln - len(buf), 4 << 20))
                    if not more:
                        break
                    buf.extend(more)
                payload = bytes(buf[12:ln])
                continue
            if ty == PTP_RESP:
                nparams = max(0, (ln - 12) // 4)
                rparams = struct.unpack(f"<{nparams}I", chunk[12 : 12 + nparams * 4]) if nparams else ()
                return PtpResponse(code=code, params=tuple(rparams), data=payload)




class LibUsbTransport(PtpTransport):
    """Direct Linux/macOS PyUSB Still Image bulk transport (optional pyusb dependency)."""

    def __init__(
        self, *, vid: int = NIKON_VID, pid: int | None = Z52_PID, timeout_ms: int = 10000, session_id: int = 1
    ) -> None:
        super().__init__()
        self.vid = vid
        self.pid = pid
        self.timeout_ms = timeout_ms
        self.session_id = session_id
        self._dev = None
        self._ep_in = None
        self._ep_out = None
        self._intf_num: int | None = None
        self._detached_kernel_driver = False
        self._tid = 0

    def open(self) -> None:
        try:
            import usb.core  # type: ignore[import-not-found]
            import usb.util  # type: ignore[import-not-found]
        except ImportError as exc:
            raise PtpError("LibUsbTransport requires 'pyusb' (pip install pyusb)") from exc

        kwargs = {"idVendor": self.vid}
        if self.pid is not None:
            kwargs["idProduct"] = self.pid
        dev = usb.core.find(**kwargs)
        if dev is None:
            raise PtpError(f"No USB camera found (vid={self.vid:#06x}, pid={self.pid})")
        try:
            cfg = dev.get_active_configuration()
        except usb.core.USBError:
            dev.set_configuration()
            cfg = dev.get_active_configuration()
        ep_in = ep_out = None
        intf_num: int | None = None
        for intf in cfg:
            if intf.bInterfaceClass == 6:
                for ep in intf:
                    if usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK:
                        if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                            ep_in = ep
                        else:
                            ep_out = ep
                if ep_in is not None and ep_out is not None:
                    intf_num = int(intf.bInterfaceNumber)
                    break
        if ep_in is None or ep_out is None or intf_num is None:
            raise PtpError("No Still Image bulk endpoints found on USB device")

        detached = False
        try:
            if dev.is_kernel_driver_active(intf_num):
                dev.detach_kernel_driver(intf_num)
                detached = True
        except (NotImplementedError, usb.core.USBError):
            pass
        try:
            usb.util.claim_interface(dev, intf_num)
        except usb.core.USBError as exc:
            raise PtpError(
                f"Failed to claim USB Still Image interface {intf_num}: {exc} "
                "(stop gvfs-gphoto2 or check udev permissions)"
            ) from exc

        self._dev = dev
        self._ep_in = ep_in
        self._ep_out = ep_out
        self._intf_num = intf_num
        self._detached_kernel_driver = detached
        self._tid = 0
        try:
            resp = self.transaction(OP_OPEN_SESSION, (self.session_id,))
            if resp.code not in (RC_OK, RC_SESSION_OPEN):
                raise PtpError(f"OpenSession failed: {resp.code:#06x}", code=resp.code)
            self._session_open = True
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._dev is not None:
            dev = self._dev
            intf_num = self._intf_num
            detached = self._detached_kernel_driver
            if self._session_open:
                try:
                    self.transaction(OP_CLOSE_SESSION)
                except Exception:
                    pass
                self._session_open = False
            try:
                import usb.util  # type: ignore[import-not-found]

                if intf_num is not None:
                    try:
                        usb.util.release_interface(dev, intf_num)
                    except Exception:
                        pass
                if detached and intf_num is not None:
                    try:
                        dev.attach_kernel_driver(intf_num)
                    except Exception:
                        pass
                try:
                    usb.util.dispose_resources(dev)
                except Exception:
                    pass
            except ImportError:
                pass
            self._dev = None
            self._ep_in = None
            self._ep_out = None
            self._intf_num = None
            self._detached_kernel_driver = False

    def transaction(
        self,
        opcode: int,
        params: Sequence[int] = (),
        *,
        data: bytes | None = None,
        expect_data: bool = False,
    ) -> PtpResponse:
        if self._ep_in is None or self._ep_out is None:
            raise PtpError("LibUsbTransport is not open")
        self._tid += 1
        tid = self._tid
        cmd = struct.pack("<IHHI", 12 + 4 * len(params), PTP_CMD, opcode, tid) + b"".join(
            struct.pack("<I", p & 0xFFFFFFFF) for p in params
        )
        self._ep_out.write(cmd, timeout=self.timeout_ms)
        if data is not None:
            self._ep_out.write(
                struct.pack("<IHHI", 12 + len(data), PTP_DATA, opcode, tid) + data,
                timeout=self.timeout_ms,
            )
        payload = b""
        while True:
            chunk = bytes(self._ep_in.read(512 * 1024, timeout=self.timeout_ms))
            if len(chunk) < 12:
                continue
            ln, ty, code, _rtid = struct.unpack("<IHHI", chunk[:12])
            if ty == PTP_DATA:
                buf = bytearray(chunk)
                while len(buf) < ln:
                    buf.extend(bytes(self._ep_in.read(min(ln - len(buf), 4 << 20), timeout=self.timeout_ms)))
                payload = bytes(buf[12:ln])
                continue
            if ty == PTP_RESP:
                nparams = max(0, (ln - 12) // 4)
                rparams = struct.unpack(f"<{nparams}I", chunk[12 : 12 + nparams * 4]) if nparams else ()
                return PtpResponse(code=code, params=tuple(rparams), data=payload)


class ProcessTransport(PtpTransport):
    """JSON-line subprocess/SSH transport forwarding PTP transactions to a remote `--stdio` server."""

    def __init__(self, command: str | Sequence[str]) -> None:
        super().__init__()
        self.argv = shlex.split(command) if isinstance(command, str) else list(command)
        self._proc: subprocess.Popen[str] | None = None

    def open(self) -> None:
        self._proc = subprocess.Popen(
            self.argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert self._proc.stdout is not None
        ready = self._proc.stdout.readline().strip()
        if ready != "READY":
            err = self._proc.stderr.read() if self._proc.stderr else ""
            self.close()
            raise PtpError(f"ProcessTransport failed to start: {ready!r} {err}")
        self._session_open = True

    def close(self) -> None:
        if self._proc is not None:
            if self._proc.stdin:
                try:
                    self._proc.stdin.write(json.dumps({"quit": True}) + "\n")
                    self._proc.stdin.flush()
                except OSError:
                    pass
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None
        self._session_open = False

    def transaction(
        self,
        opcode: int,
        params: Sequence[int] = (),
        *,
        data: bytes | None = None,
        expect_data: bool = False,
    ) -> PtpResponse:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise PtpError("ProcessTransport is not open")
        req = {
            "op": int(opcode),
            "params": [int(p) & 0xFFFFFFFF for p in params],
            "data_b64": base64.b64encode(data).decode("ascii") if data is not None else None,
            "expect_data": bool(expect_data),
        }
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise PtpError("ProcessTransport peer closed")
        resp = json.loads(line)
        if not resp.get("ok"):
            raise PtpError(f"Remote PTP error: {resp.get('error')}")
        return PtpResponse(
            code=int(resp["code"]),
            params=tuple(int(x) for x in resp.get("params", ())),
            data=base64.b64decode(resp.get("data_b64", "")),
        )
