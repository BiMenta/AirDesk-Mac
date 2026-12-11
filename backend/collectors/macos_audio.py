from __future__ import annotations

import ctypes
import logging
import re
import sys
from typing import Any

LOG = logging.getLogger(__name__)


def _fourcc(code: str) -> int:
    raw = code.encode('ascii')
    if len(raw) != 4:
        raise ValueError(f'Invalid FourCC: {code!r}')
    return int.from_bytes(raw, 'big')


# CoreAudio / AudioToolbox / CoreFoundation constants
kAudioObjectSystemObject = 1
kAudioObjectUnknown = 0
kAudioObjectPropertyElementMain = 0

kAudioObjectPropertyScopeGlobal = _fourcc('glob')
kAudioObjectPropertyScopeOutput = _fourcc('outp')
kAudioObjectPropertyScopeInput = _fourcc('inpt')

kAudioHardwarePropertyDevices = _fourcc('dev#')
kAudioHardwarePropertyDefaultOutputDevice = _fourcc('dOut')
kAudioHardwarePropertyDefaultSystemOutputDevice = _fourcc('sOut')

kAudioObjectPropertyName = _fourcc('lnam')
kAudioDevicePropertyDeviceUID = _fourcc('uid ')
kAudioDevicePropertyDeviceIsAlive = _fourcc('livn')
kAudioDevicePropertyDeviceIsHidden = _fourcc('hidn')
kAudioDevicePropertyStreamConfiguration = _fourcc('slay')
kAudioDevicePropertyTransportType = _fourcc('tran')
kAudioDevicePropertyDataSource = _fourcc('ssrc')
kAudioDevicePropertyVolumeScalar = _fourcc('volm')
kAudioDevicePropertyMute = _fourcc('mute')
kAudioHardwareServiceDeviceProperty_VirtualMainVolume = _fourcc('vmvc')

# Transport types
kAudioDeviceTransportTypeBuiltIn = _fourcc('bltn')
kAudioDeviceTransportTypeAggregate = _fourcc('grup')
kAudioDeviceTransportTypeVirtual = _fourcc('virt')
kAudioDeviceTransportTypePCI = _fourcc('pci ')
kAudioDeviceTransportTypeUSB = _fourcc('usb ')
kAudioDeviceTransportTypeFireWire = _fourcc('1394')
kAudioDeviceTransportTypeBluetooth = _fourcc('blue')
kAudioDeviceTransportTypeBluetoothLE = _fourcc('blea')
kAudioDeviceTransportTypeHDMI = _fourcc('hdmi')
kAudioDeviceTransportTypeDisplayPort = _fourcc('dprt')
kAudioDeviceTransportTypeAirPlay = _fourcc('airp')
kAudioDeviceTransportTypeAVB = _fourcc('eavb')
kAudioDeviceTransportTypeThunderbolt = _fourcc('thun')
kAudioDeviceTransportTypeContinuity = _fourcc('ccwd')

# Built-in data sources
_DATA_SOURCE_HEADPHONES = _fourcc('hdpn')
_DATA_SOURCE_INTERNAL_SPEAKER = _fourcc('ispk')

kCFStringEncodingUTF8 = 0x08000100

_VIRTUAL_NAME = re.compile(
    r'blackhole|soundflower|loopback|vb-cable|vb-audio|voicemeeter|virtual|'
    r'zoomaudio|microsoft teams|teams audio|obs|aggregate|multi-output|cadefault|'
    r'screenflick|background music|eqmac|ndi|jump desktop|parsec|sunshine',
    re.I,
)
_HEADPHONE_NAME = re.compile(
    r'耳机|headphone|headset|earphone|earbuds|earpods|airpods|freebuds|buds|'
    r'wh-|wf-|beats|bose qc|quietcomfort|momentum|sennheiser|sony linkbuds|openfit|shokz',
    re.I,
)
_SPEAKER_NAME = re.compile(
    r'speaker|扬声器|音箱|音响|soundbar|homepod|sonos|marshall|jbl|soundlink|echo',
    re.I,
)
_DISPLAY_NAME = re.compile(
    r'hdmi|displayport|\bdp\b|monitor|显示器|studio display|pro display|lg ultragear|'
    r'dell|benq|asus|acer|aoc|samsung|apple tv|\btv\b',
    re.I,
)

_TRANSPORT_NAMES = {
    kAudioDeviceTransportTypeBuiltIn: 'builtin',
    kAudioDeviceTransportTypeAggregate: 'virtual',
    kAudioDeviceTransportTypeVirtual: 'virtual',
    kAudioDeviceTransportTypePCI: 'pci',
    kAudioDeviceTransportTypeUSB: 'usb',
    kAudioDeviceTransportTypeFireWire: 'firewire',
    kAudioDeviceTransportTypeBluetooth: 'bluetooth',
    kAudioDeviceTransportTypeBluetoothLE: 'bluetooth',
    kAudioDeviceTransportTypeHDMI: 'hdmi',
    kAudioDeviceTransportTypeDisplayPort: 'displayport',
    kAudioDeviceTransportTypeAirPlay: 'airplay',
    kAudioDeviceTransportTypeAVB: 'avb',
    kAudioDeviceTransportTypeThunderbolt: 'thunderbolt',
    kAudioDeviceTransportTypeContinuity: 'virtual',
}

_KIND_ORDER = {'headphones': 0, 'speaker': 1, 'display': 2, 'virtual': 3}


class AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ('mSelector', ctypes.c_uint32),
        ('mScope', ctypes.c_uint32),
        ('mElement', ctypes.c_uint32),
    ]


class AudioBuffer(ctypes.Structure):
    _fields_ = [
        ('mNumberChannels', ctypes.c_uint32),
        ('mDataByteSize', ctypes.c_uint32),
        ('mData', ctypes.c_void_p),
    ]


class _CoreAudioLibs:
    def __init__(self) -> None:
        self.coreaudio = ctypes.CDLL('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')
        self.audiotoolbox = ctypes.CDLL('/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox')
        self.cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')

        addr_p = ctypes.POINTER(AudioObjectPropertyAddress)
        u32_p = ctypes.POINTER(ctypes.c_uint32)
        bool_p = ctypes.POINTER(ctypes.c_ubyte)

        # CoreAudio AudioObject API
        self.coreaudio.AudioObjectHasProperty.argtypes = [ctypes.c_uint32, addr_p]
        self.coreaudio.AudioObjectHasProperty.restype = ctypes.c_ubyte

        self.coreaudio.AudioObjectIsPropertySettable.argtypes = [ctypes.c_uint32, addr_p, bool_p]
        self.coreaudio.AudioObjectIsPropertySettable.restype = ctypes.c_int32

        self.coreaudio.AudioObjectGetPropertyDataSize.argtypes = [
            ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, u32_p,
        ]
        self.coreaudio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32

        self.coreaudio.AudioObjectGetPropertyData.argtypes = [
            ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, u32_p, ctypes.c_void_p,
        ]
        self.coreaudio.AudioObjectGetPropertyData.restype = ctypes.c_int32

        self.coreaudio.AudioObjectSetPropertyData.argtypes = [
            ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        ]
        self.coreaudio.AudioObjectSetPropertyData.restype = ctypes.c_int32

        # AudioToolbox Hardware Service API (VirtualMainVolume 'vmvc')
        self.audiotoolbox.AudioHardwareServiceHasProperty.argtypes = [ctypes.c_uint32, addr_p]
        self.audiotoolbox.AudioHardwareServiceHasProperty.restype = ctypes.c_ubyte

        self.audiotoolbox.AudioHardwareServiceIsPropertySettable.argtypes = [ctypes.c_uint32, addr_p, bool_p]
        self.audiotoolbox.AudioHardwareServiceIsPropertySettable.restype = ctypes.c_int32

        self.audiotoolbox.AudioHardwareServiceGetPropertyData.argtypes = [
            ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, u32_p, ctypes.c_void_p,
        ]
        self.audiotoolbox.AudioHardwareServiceGetPropertyData.restype = ctypes.c_int32

        self.audiotoolbox.AudioHardwareServiceSetPropertyData.argtypes = [
            ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        ]
        self.audiotoolbox.AudioHardwareServiceSetPropertyData.restype = ctypes.c_int32

        # CoreFoundation string helpers
        self.cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
        self.cf.CFStringGetLength.restype = ctypes.c_long

        self.cf.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, ctypes.c_uint32]
        self.cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long

        self.cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        self.cf.CFStringGetCString.restype = ctypes.c_ubyte

        self.cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.cf.CFRelease.restype = None


_LIBS: _CoreAudioLibs | None = None
_LIBS_FAILED = False


def _get_libs() -> _CoreAudioLibs | None:
    global _LIBS, _LIBS_FAILED
    if sys.platform != 'darwin':
        return None
    if _LIBS is not None:
        return _LIBS
    if _LIBS_FAILED:
        return None
    try:
        _LIBS = _CoreAudioLibs()
    except OSError:
        LOG.debug('Failed to load CoreAudio / AudioToolbox frameworks', exc_info=True)
        _LIBS_FAILED = True
        return None
    return _LIBS


def _addr(selector: int, scope: int = kAudioObjectPropertyScopeGlobal, element: int = kAudioObjectPropertyElementMain) -> AudioObjectPropertyAddress:
    return AudioObjectPropertyAddress(selector, scope, element)


def _cfstring_to_str(libs: _CoreAudioLibs, ref: ctypes.c_void_p) -> str:
    if not ref or not ref.value:
        return ''
    try:
        length = libs.cf.CFStringGetLength(ref)
        if length <= 0:
            return ''
        max_size = libs.cf.CFStringGetMaximumSizeForEncoding(length, kCFStringEncodingUTF8) + 1
        buf = ctypes.create_string_buffer(max(max_size, 16))
        if libs.cf.CFStringGetCString(ref, buf, len(buf), kCFStringEncodingUTF8):
            return buf.value.decode('utf-8', errors='replace')
        return ''
    finally:
        libs.cf.CFRelease(ref)


def _get_u32(libs: _CoreAudioLibs, obj_id: int, selector: int, scope: int = kAudioObjectPropertyScopeGlobal,
             element: int = kAudioObjectPropertyElementMain) -> int | None:
    addr = _addr(selector, scope, element)
    if not libs.coreaudio.AudioObjectHasProperty(obj_id, ctypes.byref(addr)):
        return None
    val = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(val))
    status = libs.coreaudio.AudioObjectGetPropertyData(
        obj_id, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(val),
    )
    return int(val.value) if status == 0 else None


def _get_cfstring(libs: _CoreAudioLibs, obj_id: int, selector: int, scope: int = kAudioObjectPropertyScopeGlobal,
                  element: int = kAudioObjectPropertyElementMain) -> str | None:
    addr = _addr(selector, scope, element)
    if not libs.coreaudio.AudioObjectHasProperty(obj_id, ctypes.byref(addr)):
        return None
    ref = ctypes.c_void_p(0)
    size = ctypes.c_uint32(ctypes.sizeof(ref))
    status = libs.coreaudio.AudioObjectGetPropertyData(
        obj_id, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(ref),
    )
    if status != 0 or not ref.value:
        return None
    return _cfstring_to_str(libs, ref)


def _output_channel_count(libs: _CoreAudioLibs, device_id: int) -> int:
    addr = _addr(kAudioDevicePropertyStreamConfiguration, kAudioObjectPropertyScopeOutput, kAudioObjectPropertyElementMain)
    if not libs.coreaudio.AudioObjectHasProperty(device_id, ctypes.byref(addr)):
        return 0
    size = ctypes.c_uint32(0)
    if libs.coreaudio.AudioObjectGetPropertyDataSize(device_id, ctypes.byref(addr), 0, None, ctypes.byref(size)) != 0:
        return 0
    if size.value < ctypes.sizeof(ctypes.c_uint32):
        return 0
    raw = ctypes.create_string_buffer(size.value)
    if libs.coreaudio.AudioObjectGetPropertyData(
        device_id, ctypes.byref(addr), 0, None, ctypes.byref(size), raw,
    ) != 0:
        return 0
    num_buffers = ctypes.c_uint32.from_buffer(raw, 0).value
    if num_buffers == 0:
        return 0
    # AudioBufferList on 64-bit has 4 bytes padding before mBuffers[0] (aligned to pointer size).
    header_size = ctypes.sizeof(ctypes.c_void_p)
    buf_stride = ctypes.sizeof(AudioBuffer)
    channels = 0
    for idx in range(num_buffers):
        offset = header_size + idx * buf_stride
        if offset + buf_stride > size.value:
            break
        buf = AudioBuffer.from_buffer(raw, offset)
        channels += int(buf.mNumberChannels)
    return channels


def _classify_output_kind(transport: int | None, name: str, data_source: int | None = None) -> tuple[str, str]:
    """Return (schema_kind, transport_label).

    schema_kind is always one of 'headphones', 'speaker', 'display', 'virtual'.
    """
    transport_label = _TRANSPORT_NAMES.get(transport or 0, 'other')

    if transport in (kAudioDeviceTransportTypeVirtual, kAudioDeviceTransportTypeAggregate, kAudioDeviceTransportTypeContinuity):
        return 'virtual', transport_label
    if _VIRTUAL_NAME.search(name):
        return 'virtual', transport_label

    if transport in (kAudioDeviceTransportTypeHDMI, kAudioDeviceTransportTypeDisplayPort):
        return 'display', transport_label

    if transport in (kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE):
        if _SPEAKER_NAME.search(name) and not _HEADPHONE_NAME.search(name):
            return 'speaker', transport_label
        return 'headphones', transport_label

    if transport == kAudioDeviceTransportTypeBuiltIn:
        if data_source == _DATA_SOURCE_HEADPHONES or _HEADPHONE_NAME.search(name):
            return 'headphones', transport_label
        if data_source == _DATA_SOURCE_INTERNAL_SPEAKER:
            return 'speaker', transport_label
        return 'speaker', transport_label

    if transport == kAudioDeviceTransportTypeAirPlay:
        if _HEADPHONE_NAME.search(name):
            return 'headphones', transport_label
        if _DISPLAY_NAME.search(name):
            return 'display', transport_label
        return 'speaker', transport_label

    if _HEADPHONE_NAME.search(name):
        return 'headphones', transport_label
    if _DISPLAY_NAME.search(name):
        return 'display', transport_label
    return 'speaker', transport_label


def _get_default_output_device_id(libs: _CoreAudioLibs) -> int:
    val = _get_u32(libs, kAudioObjectSystemObject, kAudioHardwarePropertyDefaultOutputDevice)
    return val if val and val != kAudioObjectUnknown else 0


def _enumerate_output_devices(libs: _CoreAudioLibs) -> list[tuple[int, dict[str, Any]]]:
    addr = _addr(kAudioHardwarePropertyDevices)
    size = ctypes.c_uint32(0)
    if libs.coreaudio.AudioObjectGetPropertyDataSize(
        kAudioObjectSystemObject, ctypes.byref(addr), 0, None, ctypes.byref(size),
    ) != 0:
        return []
    count = size.value // ctypes.sizeof(ctypes.c_uint32)
    if count <= 0:
        return []
    device_ids = (ctypes.c_uint32 * count)()
    if libs.coreaudio.AudioObjectGetPropertyData(
        kAudioObjectSystemObject, ctypes.byref(addr), 0, None, ctypes.byref(size), device_ids,
    ) != 0:
        return []

    default_id = _get_default_output_device_id(libs)
    results: list[tuple[int, dict[str, Any]]] = []
    for raw_id in device_ids:
        dev_id = int(raw_id)
        if not dev_id:
            continue
        alive = _get_u32(libs, dev_id, kAudioDevicePropertyDeviceIsAlive)
        if alive == 0:
            continue
        hidden = _get_u32(libs, dev_id, kAudioDevicePropertyDeviceIsHidden)
        if hidden == 1:
            continue
        if _output_channel_count(libs, dev_id) <= 0:
            continue
        uid = (_get_cfstring(libs, dev_id, kAudioDevicePropertyDeviceUID) or '').strip()
        if not uid:
            continue
        name = (_get_cfstring(libs, dev_id, kAudioObjectPropertyName) or '').strip() or uid
        transport = _get_u32(libs, dev_id, kAudioDevicePropertyTransportType)
        data_source = _get_u32(libs, dev_id, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeOutput)
        kind, transport_label = _classify_output_kind(transport, name, data_source)
        results.append((
            dev_id,
            {
                'id': uid,
                'name': name,
                'kind': kind,
                'transport': transport_label,
                'is_default': dev_id == default_id,
            },
        ))
    results.sort(key=lambda item: (_KIND_ORDER.get(item[1]['kind'], 1), item[1]['name'].casefold(), item[1]['id']))
    return results


def list_audio_outputs() -> list[dict[str, Any]]:
    """Return active macOS output devices sorted by kind and name."""
    libs = _get_libs()
    if libs is None:
        return []
    try:
        return [info for _, info in _enumerate_output_devices(libs)]
    except Exception:
        LOG.debug('CoreAudio list_audio_outputs failed', exc_info=True)
        return []


def _read_virtual_main_volume(libs: _CoreAudioLibs, device_id: int) -> float | None:
    addr = _addr(
        kAudioHardwareServiceDeviceProperty_VirtualMainVolume,
        kAudioObjectPropertyScopeOutput,
        kAudioObjectPropertyElementMain,
    )
    if not libs.audiotoolbox.AudioHardwareServiceHasProperty(device_id, ctypes.byref(addr)):
        return None
    vol = ctypes.c_float(0.0)
    size = ctypes.c_uint32(ctypes.sizeof(vol))
    status = libs.audiotoolbox.AudioHardwareServiceGetPropertyData(
        device_id, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(vol),
    )
    return float(vol.value) if status == 0 else None


def _read_scalar_volume(libs: _CoreAudioLibs, device_id: int) -> float | None:
    # Prefer main element (0), then average available stereo channels (1, 2).
    for channels in ((0,), (1, 2)):
        values: list[float] = []
        for ch in channels:
            addr = _addr(kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeOutput, ch)
            if not libs.coreaudio.AudioObjectHasProperty(device_id, ctypes.byref(addr)):
                continue
            vol = ctypes.c_float(0.0)
            size = ctypes.c_uint32(ctypes.sizeof(vol))
            status = libs.coreaudio.AudioObjectGetPropertyData(
                device_id, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(vol),
            )
            if status == 0:
                values.append(float(vol.value))
        if values:
            return sum(values) / len(values)
    return None


def _read_mute(libs: _CoreAudioLibs, device_id: int) -> bool | None:
    for ch in (0, 1, 2):
        val = _get_u32(libs, device_id, kAudioDevicePropertyMute, kAudioObjectPropertyScopeOutput, ch)
        if val is not None:
            return bool(val)
    return None


def get_default_volume() -> tuple[int, bool]:
    """Return (volume_0_to_100, is_muted) for the default macOS output device.

    Gracefully handles fixed-level HDMI/DisplayPort devices without software volume.
    """
    libs = _get_libs()
    if libs is None:
        return 60, False
    try:
        dev_id = _get_default_output_device_id(libs)
        if not dev_id:
            return 60, False
        vol = _read_virtual_main_volume(libs, dev_id)
        if vol is None:
            vol = _read_scalar_volume(libs, dev_id)
        muted = _read_mute(libs, dev_id)
        level = 100 if vol is None else max(0, min(100, int(round(vol * 100))))
        return level, bool(muted) if muted is not None else False
    except Exception:
        LOG.debug('CoreAudio get_default_volume failed', exc_info=True)
        return 60, False


def _set_mute_for_device(libs: _CoreAudioLibs, device_id: int, muted: bool) -> bool:
    flag = ctypes.c_uint32(1 if muted else 0)
    size = ctypes.c_uint32(ctypes.sizeof(flag))
    for channels in ((0,), (1, 2)):
        applied = False
        for ch in channels:
            addr = _addr(kAudioDevicePropertyMute, kAudioObjectPropertyScopeOutput, ch)
            if not libs.coreaudio.AudioObjectHasProperty(device_id, ctypes.byref(addr)):
                continue
            settable = ctypes.c_ubyte(0)
            if libs.coreaudio.AudioObjectIsPropertySettable(
                device_id, ctypes.byref(addr), ctypes.byref(settable),
            ) != 0 or not settable.value:
                continue
            if libs.coreaudio.AudioObjectSetPropertyData(
                device_id, ctypes.byref(addr), 0, None, size, ctypes.byref(flag),
            ) == 0:
                applied = True
        if applied:
            return True
    return False


def set_default_volume(level: int) -> bool:
    """Set default output volume (0-100). Returns False if the device lacks software volume."""
    libs = _get_libs()
    if libs is None:
        return False
    try:
        dev_id = _get_default_output_device_id(libs)
        if not dev_id:
            return False
        clamped = max(0, min(100, int(level)))
        scalar = ctypes.c_float(clamped / 100.0)
        size = ctypes.c_uint32(ctypes.sizeof(scalar))
        applied = False

        # Try AudioHardwareService VirtualMainVolume ('vmvc') first.
        vmvc_addr = _addr(
            kAudioHardwareServiceDeviceProperty_VirtualMainVolume,
            kAudioObjectPropertyScopeOutput,
            kAudioObjectPropertyElementMain,
        )
        if libs.audiotoolbox.AudioHardwareServiceHasProperty(dev_id, ctypes.byref(vmvc_addr)):
            settable = ctypes.c_ubyte(0)
            if (libs.audiotoolbox.AudioHardwareServiceIsPropertySettable(
                dev_id, ctypes.byref(vmvc_addr), ctypes.byref(settable),
            ) == 0 and settable.value):
                if libs.audiotoolbox.AudioHardwareServiceSetPropertyData(
                    dev_id, ctypes.byref(vmvc_addr), 0, None, size, ctypes.byref(scalar),
                ) == 0:
                    applied = True

        # Fallback to per-channel kAudioDevicePropertyVolumeScalar ('volm').
        if not applied:
            for channels in ((0,), (1, 2)):
                ch_applied = False
                for ch in channels:
                    addr = _addr(kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeOutput, ch)
                    if not libs.coreaudio.AudioObjectHasProperty(dev_id, ctypes.byref(addr)):
                        continue
                    settable = ctypes.c_ubyte(0)
                    if (libs.coreaudio.AudioObjectIsPropertySettable(
                        dev_id, ctypes.byref(addr), ctypes.byref(settable),
                    ) != 0 or not settable.value):
                        continue
                    if libs.coreaudio.AudioObjectSetPropertyData(
                        dev_id, ctypes.byref(addr), 0, None, size, ctypes.byref(scalar),
                    ) == 0:
                        ch_applied = True
                if ch_applied:
                    applied = True
                    break

        if applied and clamped > 0 and _read_mute(libs, dev_id):
            _set_mute_for_device(libs, dev_id, False)
        return applied
    except Exception:
        LOG.debug('CoreAudio set_default_volume failed', exc_info=True)
        return False


def set_default_mute(muted: bool) -> bool:
    """Set mute state on the default macOS output device."""
    libs = _get_libs()
    if libs is None:
        return False
    try:
        dev_id = _get_default_output_device_id(libs)
        if not dev_id:
            return False
        return _set_mute_for_device(libs, dev_id, bool(muted))
    except Exception:
        LOG.debug('CoreAudio set_default_mute failed', exc_info=True)
        return False


def toggle_mute() -> bool:
    """Toggle mute state on the default macOS output device."""
    libs = _get_libs()
    if libs is None:
        return False
    try:
        dev_id = _get_default_output_device_id(libs)
        if not dev_id:
            return False
        current = _read_mute(libs, dev_id)
        if current is None:
            return False
        return _set_mute_for_device(libs, dev_id, not current)
    except Exception:
        LOG.debug('CoreAudio toggle_mute failed', exc_info=True)
        return False


def set_default_output(device_uid: str) -> bool:
    """Switch macOS default output device by CoreAudio DeviceUID."""
    libs = _get_libs()
    if libs is None or not device_uid:
        return False
    try:
        target_id = next((dev_id for dev_id, info in _enumerate_output_devices(libs) if info['id'] == device_uid), 0)
        if not target_id:
            return False
        val = ctypes.c_uint32(target_id)
        size = ctypes.c_uint32(ctypes.sizeof(val))

        out_addr = _addr(kAudioHardwarePropertyDefaultOutputDevice)
        if libs.coreaudio.AudioObjectSetPropertyData(
            kAudioObjectSystemObject, ctypes.byref(out_addr), 0, None, size, ctypes.byref(val),
        ) != 0:
            return False

        # Best-effort sync system alert output device as well.
        sys_addr = _addr(kAudioHardwarePropertyDefaultSystemOutputDevice)
        try:
            libs.coreaudio.AudioObjectSetPropertyData(
                kAudioObjectSystemObject, ctypes.byref(sys_addr), 0, None, size, ctypes.byref(val),
            )
        except Exception:
            pass
        return True
    except Exception:
        LOG.debug('CoreAudio set_default_output failed', exc_info=True)
        return False
