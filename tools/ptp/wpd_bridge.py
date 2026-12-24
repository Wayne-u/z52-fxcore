"""Windows WPD (WSL2 -> pwsh.exe) USB/PTP transport bridge with cached C# binary-framed DLL."""
from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import time
from collections.abc import Sequence

from .transport import (
    PtpDeviceInfo,
    PtpError,
    PtpResponse,
    PtpTransport,
    RC_DEVICE_BUSY,
)

_WPD_BANNER = b"Z52WPD1\n"
_WPD_REQ_QUIT = 0
_WPD_REQ_DEVINFO = 1
_WPD_REQ_EXEC = 2
_WPD_FLAG_HAS_OUT = 1 << 0
_WPD_FLAG_EXPECT_IN = 1 << 1
_WPD_EXEC_HDR_STRUCT = struct.Struct("<BBBBII")
_WPD_RESP_HDR_STRUCT = struct.Struct("<BBHI")


class _WpdPipeError(PtpError):
    """Raised when the WPD binary pipe closes or desynchronizes and must be torn down."""


def _read_exact(stream, n: int) -> bytes:
    """Read exactly `n` bytes from a binary pipe, handling short reads cleanly."""
    if n == 0:
        return b""
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError(f"WPD bridge pipe closed (got {len(buf)}/{n} B)")
        buf.extend(chunk)
    return bytes(buf)

# PowerShell WPD bridge script using IPortableDeviceValues SetBufferValue/GetBufferValue
# (modeled after Fenestra host/ptp_wpd.py, with cached compiled DLL and 0x2019 backoff retry).
_WPD_PS_BRIDGE = r"""
param([string]$DllPath)
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$src = @"
using System;
using System.Runtime.InteropServices;

namespace Z52Wpd {
    [StructLayout(LayoutKind.Sequential)]
    public struct PROPERTYKEY {
        public Guid fmtid;
        public uint pid;
    }

    [ComImport, Guid("a1567595-4c2f-4574-a6fa-ecef917b9a40"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IPortableDeviceManager {
        void GetDevices([In, Out, MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] ids, ref uint count);
        void RefreshDeviceList();
        void GetDeviceFriendlyName([MarshalAs(UnmanagedType.LPWStr)] string id, [Out, MarshalAs(UnmanagedType.LPArray)] char[] buf, ref uint len);
        void GetDeviceDescription([MarshalAs(UnmanagedType.LPWStr)] string id, [Out, MarshalAs(UnmanagedType.LPArray)] char[] buf, ref uint len);
        void GetDeviceManufacturer([MarshalAs(UnmanagedType.LPWStr)] string id, [Out, MarshalAs(UnmanagedType.LPArray)] char[] buf, ref uint len);
    }

    [ComImport, Guid("625e2df8-6392-4cf0-9ad1-3cfa5f17775c"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IPortableDevice {
        void Open([MarshalAs(UnmanagedType.LPWStr)] string id, IPortableDeviceValues clientInfo);
        void SendCommand(uint flags, IPortableDeviceValues parameters, out IPortableDeviceValues results);
        void Content(out IntPtr content);
        void Capabilities(out IntPtr caps);
        void Cancel();
        void Close();
    }

    [ComImport, Guid("6848f6f2-3155-4f86-b6f5-263eeeab3143"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IPortableDeviceValues {
        void GetCount(ref uint count);
        void GetAt(uint index, ref PROPERTYKEY key, IntPtr val);
        void SetValue(ref PROPERTYKEY key, IntPtr val);
        void GetValue(ref PROPERTYKEY key, IntPtr val);
        void SetStringValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.LPWStr)] string val);
        void GetStringValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.LPWStr)] out string val);
        void SetUnsignedIntegerValue(ref PROPERTYKEY key, uint val);
        void GetUnsignedIntegerValue(ref PROPERTYKEY key, out uint val);
        void SetSignedIntegerValue(ref PROPERTYKEY key, int val);
        void GetSignedIntegerValue(ref PROPERTYKEY key, out int val);
        void SetUnsignedLargeIntegerValue(ref PROPERTYKEY key, ulong val);
        void GetUnsignedLargeIntegerValue(ref PROPERTYKEY key, out ulong val);
        void SetSignedLargeIntegerValue(ref PROPERTYKEY key, long val);
        void GetSignedLargeIntegerValue(ref PROPERTYKEY key, out long val);
        void SetFloatValue(ref PROPERTYKEY key, float val);
        void GetFloatValue(ref PROPERTYKEY key, out float val);
        void SetErrorValue(ref PROPERTYKEY key, int val);
        void GetErrorValue(ref PROPERTYKEY key, out int val);
        void SetKeyValue(ref PROPERTYKEY key, ref PROPERTYKEY val);
        void GetKeyValue(ref PROPERTYKEY key, out PROPERTYKEY val);
        void SetBoolValue(ref PROPERTYKEY key, int val);
        void GetBoolValue(ref PROPERTYKEY key, out int val);
        void SetIUnknownValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.IUnknown)] object val);
        void GetIUnknownValue(ref PROPERTYKEY key, [MarshalAs(UnmanagedType.IUnknown)] out object val);
        void SetGuidValue(ref PROPERTYKEY key, ref Guid val);
        void GetGuidValue(ref PROPERTYKEY key, out Guid val);
        void SetBufferValue(ref PROPERTYKEY key, [In, MarshalAs(UnmanagedType.LPArray)] byte[] val, uint size);
        void GetBufferValue(ref PROPERTYKEY key, out IntPtr val, out uint size);
        void SetIPortableDeviceValuesValue(ref PROPERTYKEY key, IPortableDeviceValues val);
        void GetIPortableDeviceValuesValue(ref PROPERTYKEY key, out IPortableDeviceValues val);
        void SetIPortableDevicePropVariantCollectionValue(ref PROPERTYKEY key, IPortableDevicePropVariantCollection val);
        void GetIPortableDevicePropVariantCollectionValue(ref PROPERTYKEY key, out IPortableDevicePropVariantCollection val);
    }

    [ComImport, Guid("89b2e422-4f1b-4316-bcef-a44afea83eb3"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IPortableDevicePropVariantCollection {
        void GetCount(ref uint count);
        void GetAt(uint index, IntPtr val);
        void Add(IntPtr val);
        void GetType(out ushort vt);
        void ChangeType(ushort vt);
        void Clear();
        void RemoveAt(uint index);
    }

    public static class WpdHelper {
        public static readonly Guid CLSID_PortableDeviceManager = new Guid("0af10cec-2ecd-4b92-9581-34f6ae0637f3");
        public static readonly Guid CLSID_PortableDevice = new Guid("728a21c5-3d9e-48d7-9810-864848f0f404");
        public static readonly Guid CLSID_PortableDeviceValues = new Guid("0c15d503-d017-47ce-9016-7b3f978721cc");
        public static readonly Guid CLSID_PortableDevicePropVariantCollection = new Guid("08a99e2f-6d6d-4b80-af5a-baf2bcbe4cb9");

        public static readonly PROPERTYKEY WPD_PROPERTY_COMMON_COMMAND_CATEGORY = new PROPERTYKEY { fmtid = new Guid("f0422a9c-5dc8-4440-b5bd-5df28835658a"), pid = 1001 };
        public static readonly PROPERTYKEY WPD_PROPERTY_COMMON_COMMAND_ID = new PROPERTYKEY { fmtid = new Guid("f0422a9c-5dc8-4440-b5bd-5df28835658a"), pid = 1002 };
        public static readonly PROPERTYKEY WPD_PROPERTY_COMMON_HRESULT = new PROPERTYKEY { fmtid = new Guid("f0422a9c-5dc8-4440-b5bd-5df28835658a"), pid = 1003 };

        public static readonly Guid WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS = new Guid("4d545058-1a2e-4106-a357-771e0819fc56");
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_OPERATION_CODE = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1001 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_OPERATION_PARAMS = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1002 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_RESPONSE_CODE = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1003 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_RESPONSE_PARAMS = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1004 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_VENDOR_OPERATION_CODES = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1005 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1006 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1007 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_READ = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1008 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_READ = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1009 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_WRITE = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1010 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_WRITTEN = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1011 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_TRANSFER_DATA = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1012 };
        public static readonly PROPERTYKEY WPD_PROPERTY_MTP_EXT_OPTIMAL_TRANSFER_BUFFER_SIZE = new PROPERTYKEY { fmtid = new Guid("4d545058-1a2e-4106-a357-771e0819fc56"), pid = 1013 };

        private static IPortableDevice _dev = null;
        private static string _devId = "";
        private static string _manuf = "";
        private static string _model = "";

        public static void OpenFirstNikon() {
            var mgr = (IPortableDeviceManager)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceManager));
            uint count = 0;
            mgr.GetDevices(null, ref count);
            if (count == 0) throw new Exception("No WPD devices found");
            var ids = new string[count];
            mgr.GetDevices(ids, ref count);
            string chosen = ids[0];
            foreach (var id in ids) {
                if (id != null && (id.IndexOf("vid_04b0", StringComparison.OrdinalIgnoreCase) >= 0)) {
                    chosen = id; break;
                }
            }
            _devId = chosen;
            uint mlen = 256; var mbuf = new char[256];
            try { mgr.GetDeviceManufacturer(chosen, mbuf, ref mlen); _manuf = new string(mbuf, 0, (int)Math.Max(0, (int)mlen - 1)); } catch { _manuf = "Nikon"; }
            uint flen = 256; var fbuf = new char[256];
            try { mgr.GetDeviceFriendlyName(chosen, fbuf, ref flen); _model = new string(fbuf, 0, (int)Math.Max(0, (int)flen - 1)); } catch { _model = "Z5_2"; }
            var dev = (IPortableDevice)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDevice));
            var ci = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
            dev.Open(chosen, ci);
            _dev = dev;
        }

        public static string GetDeviceInfoJson() {
            var p = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
            Guid cat = WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS;
            var kCat = WPD_PROPERTY_COMMON_COMMAND_CATEGORY;
            var kId = WPD_PROPERTY_COMMON_COMMAND_ID;
            p.SetGuidValue(ref kCat, ref cat);
            p.SetUnsignedIntegerValue(ref kId, 11u); // GET_SUPPORTED_VENDOR_OPCODES
            IPortableDeviceValues res;
            _dev.SendCommand(0, p, out res);
            var kOps = WPD_PROPERTY_MTP_EXT_VENDOR_OPERATION_CODES;
            IPortableDevicePropVariantCollection coll = null;
            var ops = new System.Collections.Generic.List<string>();
            try {
                res.GetIPortableDevicePropVariantCollectionValue(ref kOps, out coll);
                if (coll != null) {
                    uint cnt = 0; coll.GetCount(ref cnt);
                    for (uint i = 0; i < cnt; i++) {
                        IntPtr pv = Marshal.AllocCoTaskMem(24);
                        try {
                            coll.GetAt(i, pv);
                            uint v = unchecked((uint)Marshal.ReadInt32(pv, 8));
                            ops.Add(v.ToString());
                        } finally { Marshal.FreeCoTaskMem(pv); }
                    }
                }
            } catch { }
            return _manuf + "|" + _model + "|" + string.Join(",", ops.ToArray());
        }

        public static string GetDeviceSummary() {
            return _manuf + "|" + _model + "|" + _devId;
        }

        public static void CloseDevice() {
            if (_dev != null) {
                try { _dev.Close(); } catch { }
                _dev = null;
            }
        }

        private static IPortableDevicePropVariantCollection MakeParams(uint[] vals) {
            var coll = (IPortableDevicePropVariantCollection)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDevicePropVariantCollection));
            foreach (var v in vals) {
                IntPtr pv = Marshal.AllocCoTaskMem(24);
                try {
                    for (int i = 0; i < 24; i++) Marshal.WriteByte(pv, i, 0);
                    Marshal.WriteInt16(pv, 0, 19); // VT_UI4
                    Marshal.WriteInt32(pv, 8, unchecked((int)v));
                    coll.Add(pv);
                } finally {
                    Marshal.FreeCoTaskMem(pv);
                }
            }
            return coll;
        }

        private static void CheckHr(IPortableDeviceValues res, string stage) {
            var kHr = WPD_PROPERTY_COMMON_HRESULT;
            int hr = 0;
            try { res.GetErrorValue(ref kHr, out hr); } catch { return; }
            if (hr < 0) throw new Exception(stage + " HRESULT=0x" + hr.ToString("X8"));
        }

        private static uint[] ReadRespParamsArray(IPortableDeviceValues res) {
            var kRp = WPD_PROPERTY_MTP_EXT_RESPONSE_PARAMS;
            IPortableDevicePropVariantCollection coll = null;
            try { res.GetIPortableDevicePropVariantCollectionValue(ref kRp, out coll); } catch { return new uint[0]; }
            if (coll == null) return new uint[0];
            uint cnt = 0; coll.GetCount(ref cnt);
            var arr = new uint[cnt];
            for (uint i = 0; i < cnt; i++) {
                IntPtr pv = Marshal.AllocCoTaskMem(24);
                try {
                    coll.GetAt(i, pv);
                    arr[i] = unchecked((uint)Marshal.ReadInt32(pv, 8));
                } finally {
                    Marshal.FreeCoTaskMem(pv);
                }
            }
            return arr;
        }

        private static bool ReadExact(System.IO.Stream s, byte[] buf, int count) {
            int off = 0;
            while (off < count) {
                int got = s.Read(buf, off, count - off);
                if (got <= 0) return false;
                off += got;
            }
            return true;
        }

        private static void WriteRespFrame(System.IO.Stream s, byte ok, uint respCode, uint[] rparams, byte[] payload) {
            int np = (rparams != null) ? Math.Min(rparams.Length, 255) : 0;
            int dlen = (payload != null) ? payload.Length : 0;
            var hdr = new byte[8 + np * 4];
            hdr[0] = ok;
            hdr[1] = (byte)np;
            hdr[2] = (byte)(respCode & 0xFFu);
            hdr[3] = (byte)((respCode >> 8) & 0xFFu);
            hdr[4] = (byte)(dlen & 0xFF);
            hdr[5] = (byte)((dlen >> 8) & 0xFF);
            hdr[6] = (byte)((dlen >> 16) & 0xFF);
            hdr[7] = (byte)((dlen >> 24) & 0xFF);
            for (int i = 0; i < np; i++) {
                uint v = rparams[i];
                int o = 8 + i * 4;
                hdr[o] = (byte)(v & 0xFFu);
                hdr[o + 1] = (byte)((v >> 8) & 0xFFu);
                hdr[o + 2] = (byte)((v >> 16) & 0xFFu);
                hdr[o + 3] = (byte)((v >> 24) & 0xFFu);
            }
            s.Write(hdr, 0, hdr.Length);
            if (dlen > 0) s.Write(payload, 0, dlen);
            s.Flush();
        }

        public static void ExecRaw(
            uint opcode, uint[] opParams, byte[] outData, bool expectData,
            out uint respCode, out uint[] rparams, out byte[] inData
        ) {
            var dev = _dev;
            if (dev == null) throw new Exception("WPD device is not open");
            var p = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
            Guid cat = WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS;
            var kCat = WPD_PROPERTY_COMMON_COMMAND_CATEGORY;
            var kId = WPD_PROPERTY_COMMON_COMMAND_ID;
            var kOp = WPD_PROPERTY_MTP_EXT_OPERATION_CODE;
            var kPrm = WPD_PROPERTY_MTP_EXT_OPERATION_PARAMS;
            p.SetGuidValue(ref kCat, ref cat);
            // WPD_COMMAND_MTP_EXT_*: 12=WITHOUT_DATA, 13=WITH_DATA_TO_READ, 14=WITH_DATA_TO_WRITE
            uint cmdId = (outData != null) ? 14u : (expectData ? 13u : 12u);
            p.SetUnsignedIntegerValue(ref kId, cmdId);
            p.SetUnsignedIntegerValue(ref kOp, opcode);
            p.SetIPortableDevicePropVariantCollectionValue(ref kPrm, MakeParams(opParams));
            if (outData != null) {
                var kTot = WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE;
                p.SetUnsignedLargeIntegerValue(ref kTot, (ulong)outData.Length);
            }
            IPortableDeviceValues res;
            dev.SendCommand(0, p, out res);
            CheckHr(res, "SendCommand(" + cmdId + ", op=0x" + opcode.ToString("X4") + ")");

            respCode = 0;
            rparams = new uint[0];
            inData = new byte[0];
            if (cmdId == 12u) {
                var kRc = WPD_PROPERTY_MTP_EXT_RESPONSE_CODE;
                res.GetUnsignedIntegerValue(ref kRc, out respCode);
                rparams = ReadRespParamsArray(res);
            } else if (cmdId == 13u) {
                var kCtx = WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT;
                var kTot = WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE;
                string ctx = null;
                try { res.GetStringValue(ref kCtx, out ctx); } catch {
                    var kRc = WPD_PROPERTY_MTP_EXT_RESPONSE_CODE;
                    res.GetUnsignedIntegerValue(ref kRc, out respCode);
                    rparams = ReadRespParamsArray(res);
                    return;
                }
                bool ended = false;
                try {
                    ulong total = 0; res.GetUnsignedLargeIntegerValue(ref kTot, out total);
                    if (total > (ulong)int.MaxValue) throw new Exception("READ_DATA total too large: " + total);
                    uint optChunk = 262144u;
                    try {
                        var kOpt = WPD_PROPERTY_MTP_EXT_OPTIMAL_TRANSFER_BUFFER_SIZE;
                        uint reported = 0;
                        res.GetUnsignedIntegerValue(ref kOpt, out reported);
                        if (reported >= 4096u && reported <= 262144u) optChunk = reported;
                    } catch {}
                    byte[] dst = new byte[(int)total];
                    int dstOff = 0;
                    ulong rem = total;
                    var kNr = WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_READ;
                    var kActual = WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_READ;
                    var kBuf = WPD_PROPERTY_MTP_EXT_TRANSFER_DATA;
                    byte[] dummyReq = null;
                    while (rem > 0) {
                        uint chunk = (uint)Math.Min(rem, (ulong)optChunk);
                        if (dummyReq == null || dummyReq.Length != (int)chunk) dummyReq = new byte[chunk];
                        var rp = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                        rp.SetGuidValue(ref kCat, ref cat);
                        rp.SetUnsignedIntegerValue(ref kId, 15u); // READ_DATA
                        rp.SetStringValue(ref kCtx, ctx);
                        rp.SetUnsignedIntegerValue(ref kNr, chunk);
                        rp.SetBufferValue(ref kBuf, dummyReq, chunk);
                        IPortableDeviceValues rres;
                        dev.SendCommand(0, rp, out rres);
                        CheckHr(rres, "READ_DATA");
                        IntPtr ptr; uint sz;
                        rres.GetBufferValue(ref kBuf, out ptr, out sz);
                        uint actual = sz;
                        try { rres.GetUnsignedIntegerValue(ref kActual, out actual); } catch {}
                        if (actual > sz) actual = sz;
                        if (actual > rem) {
                            Marshal.FreeCoTaskMem(ptr);
                            throw new Exception("READ_DATA overflow: actual=" + actual + " rem=" + rem);
                        }
                        if (actual > 0) {
                            Marshal.Copy(ptr, dst, dstOff, (int)actual);
                            dstOff += (int)actual;
                        }
                        Marshal.FreeCoTaskMem(ptr);
                        if (actual == 0) {
                            throw new Exception("READ_DATA returned 0 bytes with rem=" + rem);
                        }
                        rem -= actual;
                    }
                    inData = dst;
                    var ep = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                    ep.SetGuidValue(ref kCat, ref cat);
                    ep.SetUnsignedIntegerValue(ref kId, 17u); // END_DATA_TRANSFER
                    ep.SetStringValue(ref kCtx, ctx);
                    IPortableDeviceValues eres;
                    dev.SendCommand(0, ep, out eres);
                    ended = true;
                    CheckHr(eres, "END_DATA_TRANSFER");
                    var kRc2 = WPD_PROPERTY_MTP_EXT_RESPONSE_CODE;
                    eres.GetUnsignedIntegerValue(ref kRc2, out respCode);
                    rparams = ReadRespParamsArray(eres);
                } finally {
                    if (!ended) {
                        try {
                            var ep2 = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                            ep2.SetGuidValue(ref kCat, ref cat);
                            ep2.SetUnsignedIntegerValue(ref kId, 17u);
                            ep2.SetStringValue(ref kCtx, ctx);
                            IPortableDeviceValues eres2;
                            dev.SendCommand(0, ep2, out eres2);
                        } catch {}
                    }
                }
            } else if (cmdId == 14u) {
                var kCtx = WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT;
                string ctx = null;
                try { res.GetStringValue(ref kCtx, out ctx); } catch {
                    var kRc = WPD_PROPERTY_MTP_EXT_RESPONSE_CODE;
                    res.GetUnsignedIntegerValue(ref kRc, out respCode);
                    rparams = ReadRespParamsArray(res);
                    return;
                }
                uint optChunk = 262144u;
                try {
                    var kOpt = WPD_PROPERTY_MTP_EXT_OPTIMAL_TRANSFER_BUFFER_SIZE;
                    uint reported = 0;
                    res.GetUnsignedIntegerValue(ref kOpt, out reported);
                    if (reported >= 4096u && reported <= 262144u) optChunk = reported;
                } catch {}
                bool ended = false;
                try {
                    var kNw = WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_WRITE;
                    var kWritten = WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_WRITTEN;
                    var kBuf = WPD_PROPERTY_MTP_EXT_TRANSFER_DATA;
                    int off = 0;
                    while (off < outData.Length) {
                        int chunk = Math.Min(outData.Length - off, (int)optChunk);
                        byte[] slice;
                        if (off == 0 && chunk == outData.Length) {
                            slice = outData;
                        } else {
                            slice = new byte[chunk];
                            Buffer.BlockCopy(outData, off, slice, 0, chunk);
                        }
                        var wp = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                        wp.SetGuidValue(ref kCat, ref cat);
                        wp.SetUnsignedIntegerValue(ref kId, 16u); // WRITE_DATA
                        wp.SetStringValue(ref kCtx, ctx);
                        wp.SetUnsignedIntegerValue(ref kNw, (uint)chunk);
                        wp.SetBufferValue(ref kBuf, slice, (uint)chunk);
                        IPortableDeviceValues wres;
                        dev.SendCommand(0, wp, out wres);
                        CheckHr(wres, "WRITE_DATA");
                        uint written = (uint)chunk;
                        try { wres.GetUnsignedIntegerValue(ref kWritten, out written); } catch {}
                        if (written == 0u || written > (uint)chunk) {
                            throw new Exception("WRITE_DATA bad written=" + written + " chunk=" + chunk);
                        }
                        off += (int)written;
                    }
                    var ep = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                    ep.SetGuidValue(ref kCat, ref cat);
                    ep.SetUnsignedIntegerValue(ref kId, 17u); // END_DATA_TRANSFER
                    ep.SetStringValue(ref kCtx, ctx);
                    IPortableDeviceValues eres;
                    dev.SendCommand(0, ep, out eres);
                    ended = true;
                    CheckHr(eres, "END_DATA_TRANSFER");
                    var kRc2 = WPD_PROPERTY_MTP_EXT_RESPONSE_CODE;
                    eres.GetUnsignedIntegerValue(ref kRc2, out respCode);
                    rparams = ReadRespParamsArray(eres);
                } finally {
                    if (!ended) {
                        try {
                            var ep2 = (IPortableDeviceValues)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_PortableDeviceValues));
                            ep2.SetGuidValue(ref kCat, ref cat);
                            ep2.SetUnsignedIntegerValue(ref kId, 17u);
                            ep2.SetStringValue(ref kCtx, ctx);
                            IPortableDeviceValues eres2;
                            dev.SendCommand(0, ep2, out eres2);
                        } catch {}
                    }
                }
            }
        }

        public static void RunBinaryLoop() {
            var sin = Console.OpenStandardInput();
            var sout = Console.OpenStandardOutput();
            var banner = System.Text.Encoding.ASCII.GetBytes("Z52WPD1\n");
            sout.Write(banner, 0, banner.Length);
            sout.Flush();

            const uint MAX_REQ_DATA = 16u * 1024u * 1024u;
            var hdr = new byte[12];
            while (true) {
                int tag = sin.ReadByte();
                if (tag <= 0) break; // EOF or QUIT (0)
                bool frameConsumed = false;
                try {
                    if (tag == 1) { // DEVINFO
                        frameConsumed = true;
                        var summary = System.Text.Encoding.UTF8.GetBytes(GetDeviceInfoJson());
                        WriteRespFrame(sout, 1, 0, null, summary);
                        continue;
                    }
                    if (tag != 2) throw new Exception("Unknown request tag: " + tag);
                    if (!ReadExact(sin, hdr, 11)) break;
                    // hdr[0..10] hold: flags(0), nparams(1), pad(2), opcode(3..6), data_len(7..10)
                    byte flags = hdr[0];
                    int nparams = hdr[1];
                    uint opcode = (uint)(hdr[3] | (hdr[4] << 8) | (hdr[5] << 16) | (hdr[6] << 24));
                    uint dataLen = (uint)(hdr[7] | (hdr[8] << 8) | (hdr[9] << 16) | (hdr[10] << 24));
                    if (dataLen > MAX_REQ_DATA) {
                        throw new Exception("Request dataLen exceeds 16 MiB cap: " + dataLen);
                    }
                    var prm = new uint[nparams];
                    if (nparams > 0) {
                        var pbuf = new byte[nparams * 4];
                        if (!ReadExact(sin, pbuf, pbuf.Length)) break;
                        for (int i = 0; i < nparams; i++) {
                            int o = i * 4;
                            prm[i] = (uint)(pbuf[o] | (pbuf[o + 1] << 8) | (pbuf[o + 2] << 16) | (pbuf[o + 3] << 24));
                        }
                    }
                    byte[] outData = null;
                    if ((flags & 1) != 0) {
                        outData = new byte[(int)dataLen];
                        if (dataLen > 0 && !ReadExact(sin, outData, (int)dataLen)) break;
                    } else if (dataLen > 0) {
                        var skip = new byte[(int)dataLen];
                        if (!ReadExact(sin, skip, (int)dataLen)) break;
                    }
                    frameConsumed = true;
                    bool expectData = (flags & 2) != 0;
                    uint respCode;
                    uint[] rparams;
                    byte[] inData;
                    ExecRaw(opcode, prm, outData, expectData, out respCode, out rparams, out inData);
                    WriteRespFrame(sout, 1, respCode, rparams, inData);
                } catch (Exception ex) {
                    var err = System.Text.Encoding.UTF8.GetBytes(ex.Message ?? "WPD error");
                    WriteRespFrame(sout, 0, 0, null, err);
                    if (!frameConsumed) break; // Never continue on a desynchronized input stream
                }
            }
        }
    }
}
"@
if ($DllPath -and (Test-Path -LiteralPath $DllPath)) {
    Add-Type -Path $DllPath
} elseif ($DllPath) {
    $tmpDll = "$DllPath.$PID.tmp"
    try {
        Add-Type -TypeDefinition $src -OutputAssembly $tmpDll
        Move-Item -LiteralPath $tmpDll -Destination $DllPath -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $DllPath) {
            Add-Type -Path $DllPath
        } else {
            Add-Type -TypeDefinition $src
        }
    } catch {
        Add-Type -TypeDefinition $src
    } finally {
        if (Test-Path -LiteralPath $tmpDll) {
            Remove-Item -LiteralPath $tmpDll -Force -ErrorAction SilentlyContinue
        }
    }
} else {
    Add-Type -TypeDefinition $src
}
[Z52Wpd.WpdHelper]::OpenFirstNikon()
try {
    [Z52Wpd.WpdHelper]::RunBinaryLoop()
} finally {
    [Z52Wpd.WpdHelper]::CloseDevice()
}
"""


class WslWpdTransport(PtpTransport):
    """Windows WPD bridge transport for WSL2 (uses pwsh.exe + SetBufferValue/GetBufferValue + 0x2019 backoff)."""

    def __init__(self, *, powershell: str | None = None, max_busy_retries: int = 8) -> None:
        super().__init__()
        import shutil

        self.powershell = powershell or shutil.which("pwsh.exe") or "pwsh.exe"
        self.max_busy_retries = max_busy_retries
        self._proc: subprocess.Popen[bytes] | None = None

    @staticmethod
    def _find_win_temp_dir(powershell: str) -> tuple[str, str]:
        """Return (wsl_dir, win_dir) for a writable Windows temp directory with zero subprocesses when possible."""
        candidates: list[tuple[str, str]] = []
        users_dir = "/mnt/c/Users"
        if os.path.isdir(users_dir):
            # Prefer matching Linux username or the first non-system Windows profile with writable Temp
            skip = {"All Users", "Default", "Default User", "Public", "desktop.ini"}
            linux_user = os.environ.get("USER", "")
            try:
                entries = sorted(
                    os.listdir(users_dir),
                    key=lambda n: (0 if n.lower() == linux_user.lower() else 1, n.lower()),
                )
            except OSError:
                entries = []
            for name in entries:
                if name in skip:
                    continue
                wsl_p = f"{users_dir}/{name}/AppData/Local/Temp"
                if os.path.isdir(wsl_p) and os.access(wsl_p, os.W_OK):
                    candidates.append((wsl_p, f"C:\\Users\\{name}\\AppData\\Local\\Temp"))
                    break
        if not candidates and os.path.isdir("/mnt/c/Windows/Temp") and os.access("/mnt/c/Windows/Temp", os.W_OK):
            candidates.append(("/mnt/c/Windows/Temp", "C:\\Windows\\Temp"))
        if candidates:
            return candidates[0]
        win_tmp = subprocess.check_output(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", "[IO.Path]::GetTempPath()"],
            text=True,
        ).strip().rstrip("\\")
        wsl_tmp = subprocess.check_output(["wslpath", "-u", win_tmp], text=True).strip()
        return wsl_tmp, win_tmp

    def open(self) -> None:
        import hashlib

        # Cache both the .ps1 bridge and its compiled C# .dll in Windows %TEMP% keyed by content hash.
        # Avoids launching pwsh.exe twice and eliminates ~2s Roslyn compilation on every CLI call.
        wsl_tmp, win_tmp = self._find_win_temp_dir(self.powershell)
        tag = hashlib.sha256(_WPD_PS_BRIDGE.encode("utf-8")).hexdigest()[:16]
        ps1_name = f"z52_wpd_bridge_{tag}.ps1"
        dll_name = f"z52_wpd_bridge_{tag}.dll"
        wsl_ps1 = os.path.join(wsl_tmp, ps1_name)
        win_ps1 = f"{win_tmp}\\{ps1_name}"
        win_dll = f"{win_tmp}\\{dll_name}"

        if not os.path.isfile(wsl_ps1):
            tmp_ps1 = f"{wsl_ps1}.{os.getpid()}.tmp"
            with open(tmp_ps1, "w", encoding="utf-8", newline="\r\n") as fh:
                fh.write(_WPD_PS_BRIDGE)
            os.replace(tmp_ps1, wsl_ps1)

        self._proc = subprocess.Popen(
            [
                self.powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                win_ps1,
                "-DllPath",
                win_dll,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self._proc.stdout is not None
        try:
            banner = _read_exact(self._proc.stdout, len(_WPD_BANNER))
        except EOFError:
            banner = b""
        if banner != _WPD_BANNER:
            err = self._proc.stderr.read().decode("utf-8", errors="replace") if self._proc.stderr else ""
            self.close()
            raise PtpError(f"WPD bridge failed to initialize: {banner!r} {err}")
        self._session_open = True

    def close(self) -> None:
        if self._proc is not None:
            if self._proc.stdin:
                try:
                    self._proc.stdin.write(bytes((_WPD_REQ_QUIT,)))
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

    def _read_resp_frame(self) -> tuple[int, tuple[int, ...], bytes]:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            ok, nparams, code, data_len = _WPD_RESP_HDR_STRUCT.unpack(
                _read_exact(self._proc.stdout, _WPD_RESP_HDR_STRUCT.size)
            )
            rparams = (
                struct.unpack(f"<{nparams}I", _read_exact(self._proc.stdout, nparams * 4))
                if nparams
                else ()
            )
            payload = _read_exact(self._proc.stdout, data_len)
        except (EOFError, OSError) as exc:
            raise _WpdPipeError(f"WPD bridge exited unexpectedly: {exc}") from exc
        if ok != 1:
            raise PtpError(f"WPD error: {payload.decode('utf-8', errors='replace')}")
        return code, rparams, payload

    def get_device_info(self) -> PtpDeviceInfo:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise PtpError("WslWpdTransport is not open")
        try:
            self._proc.stdin.write(bytes((_WPD_REQ_DEVINFO,)))
            self._proc.stdin.flush()
            _code, _rparams, payload = self._read_resp_frame()
        except BaseException as exc:
            if isinstance(exc, (_WpdPipeError, OSError)) or not isinstance(exc, Exception):
                self.close()
            raise
        manuf, model, ops_csv = payload.decode("utf-8", errors="replace").split("|", 2)
        ops = tuple(int(x) for x in ops_csv.split(",") if x)
        return PtpDeviceInfo(
            manufacturer=manuf,
            model=model,
            version="WPD",
            serial="",
            extension="WPD_MTP_EXT",
            operations=ops,
            events=(),
        )

    def transaction(
        self,
        opcode: int,
        params: Sequence[int] = (),
        *,
        data: bytes | None = None,
        expect_data: bool = False,
    ) -> PtpResponse:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise PtpError("WslWpdTransport is not open")
        flags = (_WPD_FLAG_HAS_OUT if data is not None else 0) | (_WPD_FLAG_EXPECT_IN if expect_data else 0)
        nparams = len(params)
        if nparams > 255:
            raise ValueError(f"Too many PTP params: {nparams}")
        dlen = len(data) if data is not None else 0
        hdr = _WPD_EXEC_HDR_STRUCT.pack(_WPD_REQ_EXEC, flags, nparams, 0, int(opcode) & 0xFFFFFFFF, dlen)
        pbytes = struct.pack(f"<{nparams}I", *(int(p) & 0xFFFFFFFF for p in params)) if nparams else b""
        delay = 0.02
        for attempt in range(self.max_busy_retries + 1):
            try:
                self._proc.stdin.write(hdr)
                if pbytes:
                    self._proc.stdin.write(pbytes)
                if dlen:
                    assert data is not None
                    self._proc.stdin.write(data)
                self._proc.stdin.flush()
                code, rparams, raw = self._read_resp_frame()
            except BaseException as exc:
                # H2: Tear down pipe on Ctrl-C / OS pipe error / framing EOF to avoid desync
                if isinstance(exc, (_WpdPipeError, OSError)) or not isinstance(exc, Exception):
                    self.close()
                raise
            # M2: Exempt both FXP2 SUBMIT (0x95E1) and FETCH (0x95E2) so Fxp2Client handles 0x2019 immediately
            if code == RC_DEVICE_BUSY and opcode not in (0x95E1, 0x95E2) and attempt < self.max_busy_retries:
                time.sleep(delay)
                delay = min(delay * 2.0, 0.5)
                continue
            return PtpResponse(code=code, params=rparams, data=raw)
        raise PtpError("WPD transaction exhausted retries", code=RC_DEVICE_BUSY)

