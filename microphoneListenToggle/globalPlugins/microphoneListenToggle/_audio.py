# -*- coding: UTF-8 -*-
"""Core Audio helper for toggling Windows 'Listen to this device'.

Standard Windows 10/11 systems restrict direct user-mode registry writes through
IMMDevice::OpenPropertyStore(STGM_READWRITE) with E_ACCESSDENIED (0x80070005).
Like Windows Sound Control Panel (mmsys.cpl), this module reads endpoint state
with STGM_READ and writes changes through Core Audio's PolicyConfig RPC client
(delegating to the AudioEndpointBuilder system service), falling back to
STGM_READWRITE only if PolicyConfig is unavailable.
"""
from __future__ import annotations

import ctypes
import json
import os
import uuid
from ctypes import POINTER, Structure, Union, WINFUNCTYPE, byref, c_byte, c_int, c_long, c_ulong, c_void_p, c_wchar_p
from ctypes.wintypes import DWORD, LPCWSTR, LPWSTR, ULONG, VARIANT_BOOL, WORD

import addonHandler
import ui
from logHandler import log
from comtypes import CLSCTX_INPROC_SERVER, COMMETHOD, GUID, HRESULT, IUnknown, CoCreateInstance
from comtypes.automation import VARTYPE, VT_BOOL, VT_LPWSTR
from comtypes.persist import STGM_READWRITE

addonHandler.initTranslation()


# EDataFlow and ERole values from mmdeviceapi.h.
eRender = 0
eCapture = 1
eConsole = 0
DEVICE_STATE_ACTIVE = 1
STGM_READ = 0

_CLSCTX_ALL = 23
_COINIT_APARTMENTTHREADED = 2
_RPC_E_CHANGED_MODE = ctypes.c_long(0x80010106).value

# Endpoint properties used by the Windows Sound control panel's Listen tab.
_LISTEN_FMTID_STR = "{24DBB0FC-9311-4B3D-9CF0-18FF155639D4}"
_LISTEN_FMTID = GUID(_LISTEN_FMTID_STR)
_FRIENDLY_NAME_FMTID = GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}")
_FRIENDLY_NAME_PID = 14


def _get_settings_paths() -> list[str]:
	paths: list[str] = []
	try:
		import globalVars
		config_dir = getattr(globalVars.appArgs, "configPath", None)
		if config_dir and os.path.isdir(config_dir):
			paths.append(os.path.join(config_dir, "microphoneListenToggle.json"))
	except Exception:
		pass
	paths.append(os.path.join(os.path.dirname(__file__), "settings.json"))
	return paths


class PROPERTYKEY(Structure):
	_fields_ = (("fmtid", GUID), ("pid", c_ulong))


# Full ABI-sized PROPVARIANT (16 bytes on 32-bit x86 NVDA, 24 bytes on 64-bit x64 NVDA)
# so cross-process RPC marshaling via PolicyConfigClient never reads past the buffer.
class _PROPVARIANT_UNION(Union):
	_fields_ = (
		("boolVal", VARIANT_BOOL),
		("pwszVal", LPWSTR),
		("_pad", c_void_p * 2),
	)


class PROPVARIANT(Structure):
	_fields_ = (
		("vt", VARTYPE),
		("reserved1", WORD),
		("reserved2", WORD),
		("reserved3", WORD),
		("union", _PROPVARIANT_UNION),
	)


class _RAW_GUID(Structure):
	_fields_ = [("data", c_byte * 16)]

	@classmethod
	def from_str(cls, value: str) -> "_RAW_GUID":
		return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class IMMDevice(IUnknown):
	_iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
	_methods_ = (
		COMMETHOD([], HRESULT, "Activate", (['in'], POINTER(GUID), "iid"), (['in'], c_ulong, "dwClsCtx"), (['in'], c_void_p, "pActivationParams"), (['out'], POINTER(c_void_p), "ppInterface")),
		COMMETHOD([], HRESULT, "OpenPropertyStore", (['in'], c_ulong, "stgmAccess"), (['out'], POINTER(c_void_p), "ppProperties")),
		COMMETHOD([], HRESULT, "GetId", (['out'], POINTER(c_wchar_p), "ppstrId")),
		COMMETHOD([], HRESULT, "GetState", (['out'], POINTER(c_ulong), "pdwState")),
	)


class IMMDeviceCollection(IUnknown):
	_iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-C0A0B1A3F6D0}")
	_methods_ = (
		COMMETHOD([], HRESULT, "GetCount", (['out'], POINTER(c_ulong), "pcDevices")),
		COMMETHOD([], HRESULT, "Item", (['in'], c_ulong, "nDevice"), (['out'], POINTER(POINTER(IMMDevice)), "ppDevice")),
	)


class IMMDeviceEnumerator(IUnknown):
	_iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
	_methods_ = (
		COMMETHOD([], HRESULT, "EnumAudioEndpoints", (['in'], c_ulong, "dataFlow"), (['in'], c_ulong, "dwStateMask"), (['out'], POINTER(c_void_p), "ppDevices")),
		COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (['in'], c_ulong, "dataFlow"), (['in'], c_ulong, "role"), (['out'], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
		COMMETHOD([], HRESULT, "GetDevice", (['in'], c_wchar_p, "pwstrId"), (['out'], POINTER(POINTER(IMMDevice)), "ppDevice")),
		COMMETHOD([], HRESULT, "RegisterEndpointNotificationCallback", (['in'], c_void_p, "pClient")),
		COMMETHOD([], HRESULT, "UnregisterEndpointNotificationCallback", (['in'], c_void_p, "pClient")),
	)


class IPropertyStore(IUnknown):
	_iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
	_methods_ = (
		COMMETHOD([], HRESULT, "GetCount", (['out'], POINTER(c_ulong), "cProps")),
		COMMETHOD([], HRESULT, "GetAt", (['in'], c_ulong, "iProp"), (['out'], POINTER(PROPERTYKEY), "pkey")),
		COMMETHOD([], HRESULT, "GetValue", (['in'], POINTER(PROPERTYKEY), "key"), (['out'], POINTER(PROPVARIANT), "pv")),
		COMMETHOD([], HRESULT, "SetValue", (['in'], POINTER(PROPERTYKEY), "key"), (['in'], POINTER(PROPVARIANT), "propvar")),
		COMMETHOD([], HRESULT, "Commit"),
	)


_CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

# PolicyConfigClient interfaces (delegate endpoint property writes to AudioEndpointBuilder service):
# 1) IPolicyConfig (Windows 7 / 10 / 11): SetPropertyValue is vtable slot 12
# 2) IPolicyConfigVista (fallback): SetPropertyValue is vtable slot 11
_POLICY_CONFIG_CANDIDATES = (
	(
		_RAW_GUID.from_str("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"),
		_RAW_GUID.from_str("{F8679F50-850A-41CF-9C72-430F290290C8}"),
		12,
	),
	(
		_RAW_GUID.from_str("{294935CE-F637-4E7C-A41B-AB255460B862}"),
		_RAW_GUID.from_str("{568B9108-44BF-40B4-9006-86AFE5B5A620}"),
		11,
	),
)


def _com_vtable_method(ptr: c_void_p, index: int, restype, *argtypes):
	vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
	prototype = WINFUNCTYPE(restype, c_void_p, *argtypes)
	return prototype(vtable[index])


def _release_com_ptr(ptr: c_void_p) -> None:
	if ptr and ptr.value:
		_com_vtable_method(ptr, 2, ULONG)(ptr)


def _set_properties_via_policy_config(device_id: str, properties: list[tuple[PROPERTYKEY, PROPVARIANT]]) -> bool:
	"""Write endpoint properties via AudioSes PolicyConfigClient RPC to avoid E_ACCESSDENIED."""
	ole32 = ctypes.OleDLL("ole32")
	ole32.CoInitializeEx.argtypes = (c_void_p, DWORD)
	ole32.CoInitializeEx.restype = c_long
	ole32.CoUninitialize.argtypes = ()
	ole32.CoCreateInstance.argtypes = (
		POINTER(_RAW_GUID),
		c_void_p,
		DWORD,
		POINTER(_RAW_GUID),
		POINTER(c_void_p),
	)
	ole32.CoCreateInstance.restype = c_long

	initialized = False
	init_hr = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
	if init_hr in (0, 1):
		initialized = True
	elif init_hr != _RPC_E_CHANGED_MODE:
		return False

	try:
		for clsid, iid, set_slot in _POLICY_CONFIG_CANDIDATES:
			policy_ptr = c_void_p()
			hr = ole32.CoCreateInstance(byref(clsid), None, _CLSCTX_ALL, byref(iid), byref(policy_ptr))
			if hr < 0 or not policy_ptr.value:
				continue
			try:
				set_prop = _com_vtable_method(
					policy_ptr,
					set_slot,
					c_long,
					LPCWSTR,
					c_int,
					POINTER(PROPERTYKEY),
					POINTER(PROPVARIANT),
				)
				all_ok = True
				for key, propvar in properties:
					set_hr = set_prop(policy_ptr, device_id, 0, byref(key), byref(propvar))
					if set_hr < 0:
						log.warning(
							"PolicyConfig SetPropertyValue(slot=%d, pid=%d) failed: 0x%08X",
							set_slot,
							key.pid,
							set_hr & 0xFFFFFFFF,
						)
						all_ok = False
						break
				if all_ok:
					return True
			finally:
				_release_com_ptr(policy_ptr)
		return False
	finally:
		if initialized:
			ole32.CoUninitialize()


def _write_endpoint_properties(microphone, device_id: str, properties: list[tuple[PROPERTYKEY, PROPVARIANT]]) -> None:
	if _set_properties_via_policy_config(device_id, properties):
		return
	# Final fallback if PolicyConfig COM interfaces are unavailable on a custom Windows environment
	store = _property_store(microphone, STGM_READWRITE)
	for key, propvar in properties:
		store.SetValue(key, propvar)
	store.Commit()


def _key(pid):
	return PROPERTYKEY(_LISTEN_FMTID, pid)


def _property_store(device, access=STGM_READ):
	store = device.OpenPropertyStore(access)
	# comtypes cannot infer an interface from a void pointer in this API declaration.
	return ctypes.cast(store, POINTER(IPropertyStore))


def _default_device(enumerator, flow):
	return enumerator.GetDefaultAudioEndpoint(flow, eConsole)


def _endpoint_id(device):
	return device.GetId()


def _bool_from_variant(value):
	if value.vt == VT_BOOL:
		return bool(value.union.boolVal)
	return False


def load_selected_device_id() -> str:
	for path in _get_settings_paths():
		try:
			with open(path, "r", encoding="utf-8") as file:
				return str(json.load(file).get("deviceId", ""))
		except (OSError, ValueError, TypeError):
			continue
	return ""


def set_selected_device_id(deviceId: str) -> None:
	last_error: Exception | None = None
	for path in _get_settings_paths():
		try:
			with open(path, "w", encoding="utf-8") as file:
				json.dump({"deviceId": deviceId}, file)
			return
		except OSError as err:
			last_error = err
	if last_error is not None:
		raise last_error


def get_capture_devices():
	"""Return active recording endpoints as (endpointId, friendlyName) tuples."""
	enumerator = CoCreateInstance(_CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_INPROC_SERVER)
	collection = ctypes.cast(enumerator.EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE), POINTER(IMMDeviceCollection))
	devices = []
	for index in range(collection.GetCount()):
		device = collection.Item(index)
		nameKey = PROPERTYKEY(_FRIENDLY_NAME_FMTID, _FRIENDLY_NAME_PID)
		propvar = _property_store(device, STGM_READ).GetValue(nameKey)
		name = propvar.union.pwszVal if propvar.vt == VT_LPWSTR else None
		devices.append((device.GetId(), name or _("Adsız giriş aygıtı")))
	return devices


def toggle_microphone_listening() -> None:
	enumerator = CoCreateInstance(
		_CLSID_MMDeviceEnumerator,
		interface=IMMDeviceEnumerator,
		clsctx=CLSCTX_INPROC_SERVER,
	)
	selectedId = load_selected_device_id()
	microphone = None
	if selectedId:
		try:
			candidate = enumerator.GetDevice(selectedId)
			if candidate.GetState() == DEVICE_STATE_ACTIVE:
				microphone = candidate
			else:
				log.warning("Selected capture device is not active; falling back to default capture device")
		except Exception:
			log.warning("Selected capture device not found; falling back to default capture device")

	if microphone is None:
		microphone = _default_device(enumerator, eCapture)

	micId = _endpoint_id(microphone)
	# Open read-only (STGM_READ) so checking current status never fails with E_ACCESSDENIED.
	readStore = _property_store(microphone, STGM_READ)
	enabledKey = _key(1)
	current = readStore.GetValue(enabledKey)
	enabled = _bool_from_variant(current)

	if enabled:
		disabled = PROPVARIANT(VT_BOOL)
		disabled.union.boolVal = False
		_write_endpoint_properties(microphone, micId, [(enabledKey, disabled)])
		ui.message(_("Mikrofon dinleme kapatıldı"))
		return

	# Resolve endpoints at trigger time so default device changes are respected.
	playback = _default_device(enumerator, eRender)
	playbackId = _endpoint_id(playback)
	targetKey = _key(0)
	target = PROPVARIANT(VT_LPWSTR)
	target.union.pwszVal = playbackId
	active = PROPVARIANT(VT_BOOL)
	active.union.boolVal = True
	_write_endpoint_properties(microphone, micId, [(targetKey, target), (enabledKey, active)])
	ui.message(_("Mikrofon dinleme açıldı; varsayılan çalma aygıtına yönlendirildi"))
