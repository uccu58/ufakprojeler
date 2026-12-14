# -*- coding: UTF-8 -*-
"""Toggle the Windows 'Listen to this device' setting for the default microphone.

The setting is not exposed by a public high-level Windows API.  It is stored in
the endpoint property store used by the Sound control-panel, so this plug-in uses
the documented Core Audio COM interfaces to write that property store directly.
"""
from __future__ import annotations

import ctypes
import json
import os
from ctypes import POINTER, Structure, Union, byref, c_ulong, c_void_p, c_wchar_p
from ctypes.wintypes import LPWSTR, VARIANT_BOOL, WORD

import addonHandler
import globalPluginHandler
import ui
import wx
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

# Endpoint properties used by the Windows Sound control-panel's Listen tab.
_LISTEN_FMTID = GUID("{24DBB0FC-9311-4B3D-9CF0-18FF155639D4}")
_FRIENDLY_NAME_FMTID = GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}")
_FRIENDLY_NAME_PID = 14
_SETTINGS_FILE = os.path.join(os.path.dirname(__file__), "settings.json")


class PROPERTYKEY(Structure):
	_fields_ = (("fmtid", GUID), ("pid", c_ulong))


# NVDA's bundled comtypes deliberately does not export PROPVARIANT. The COM
# layout is small and documented, so define the endpoint-property variant here.
class _PROPVARIANT_UNION(Union):
	_fields_ = (("boolVal", VARIANT_BOOL), ("pwszVal", LPWSTR))


class PROPVARIANT(Structure):
	_fields_ = (
		("vt", VARTYPE),
		("reserved1", WORD),
		("reserved2", WORD),
		("reserved3", WORD),
		("union", _PROPVARIANT_UNION),
	)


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


def _key(pid):
	return PROPERTYKEY(_LISTEN_FMTID, pid)


def _property_store(device, access=STGM_READWRITE):
	store = device.OpenPropertyStore(access)
	# comtypes cannot infer an interface from a void pointer in this API declaration.
	return ctypes.cast(store, POINTER(IPropertyStore))


def _default_device(enumerator, flow):
	return enumerator.GetDefaultAudioEndpoint(flow, eConsole)


def _endpoint_id(device):
	value = device.GetId()
	return value


def _bool_from_variant(value):
	if value.vt == VT_BOOL:
		return bool(value.union.boolVal)
	return False


def _load_selected_device_id():
	try:
		with open(_SETTINGS_FILE, "r", encoding="utf-8") as file:
			return str(json.load(file).get("deviceId", ""))
	except (OSError, ValueError, TypeError):
		return ""


def set_selected_device_id(deviceId):
	with open(_SETTINGS_FILE, "w", encoding="utf-8") as file:
		json.dump({"deviceId": deviceId}, file)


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


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""NVDA global plug-in that exposes a reassignable input gesture."""

	scriptCategory = _("Mikrofon Dinleme")

	__gestures = {
		"kb:NVDA+shift+m": "toggleMicrophoneListening",
	}

	def script_toggleMicrophoneListening(self, gesture):
		try:
			enumerator = CoCreateInstance(
				_CLSID_MMDeviceEnumerator,
				interface=IMMDeviceEnumerator,
				clsctx=CLSCTX_INPROC_SERVER,
			)
			selectedId = _load_selected_device_id()
			microphone = enumerator.GetDevice(selectedId) if selectedId else _default_device(enumerator, eCapture)
			store = _property_store(microphone)
			enabledKey = _key(1)
			# comtypes returns [out] values directly. Passing ``byref`` here causes
			# the call to fail before Windows receives the setting change.
			current = store.GetValue(enabledKey)
			enabled = _bool_from_variant(current)

			if enabled:
				# Clear both values so Windows stops the monitor path completely.
				disabled = PROPVARIANT(VT_BOOL)
				disabled.union.boolVal = False
				store.SetValue(enabledKey, disabled)
				store.Commit()
				ui.message(_("Mikrofon dinleme kapatıldı"))
				return

			# Resolve both endpoints at trigger time: changing either default device is
			# therefore automatically respected at the next activation.
			playback = _default_device(enumerator, eRender)
			playbackId = _endpoint_id(playback)
			targetKey = _key(0)
			target = PROPVARIANT(VT_LPWSTR)
			target.union.pwszVal = playbackId
			store.SetValue(targetKey, target)
			active = PROPVARIANT(VT_BOOL)
			active.union.boolVal = True
			store.SetValue(enabledKey, active)
			store.Commit()
			ui.message(_("Mikrofon dinleme açıldı; varsayılan çalma aygıtına yönlendirildi"))
		except Exception as error:
			log.error("Microphone Listen Toggle failed", exc_info=True)
			message = _("Mikrofon dinleme ayarı değiştirilemedi.\n\n%s") % error
			ui.message(_("Mikrofon dinleme hatası"))
			wx.CallAfter(wx.MessageBox, message, _("Mikrofon dinleme hatası"), wx.OK | wx.ICON_WARNING)

	script_toggleMicrophoneListening.__doc__ = _("Mikrofon dinlemeyi aç/kapat")
