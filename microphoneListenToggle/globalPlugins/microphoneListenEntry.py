# -*- coding: UTF-8 -*-
"""Minimal NVDA entry point for the Microphone Listen add-on.

Keeping the gesture registration free of Windows audio imports ensures that a
driver/API problem cannot prevent the command from appearing in Input Gestures.
"""
import addonHandler
import globalPluginHandler
import gui
import importlib
from logHandler import log
import ui
import wx

addonHandler.initTranslation()


class DeviceSelectionDialog(wx.Dialog):

	def __init__(self, parent, choices, selection=0):
		super().__init__(parent, title=_("Mikrofon dinleme aygıtı"))
		mainSizer = wx.BoxSizer(wx.VERTICAL)
		sHelper = gui.guiHelper.BoxSizerHelper(self, sizer=mainSizer)

		self.deviceChoice = sHelper.addLabeledControl(
			_("Dinlenecek &giriş aygıtını seçin:"),
			wx.Choice,
			choices=choices,
		)
		if 0 <= selection < len(choices):
			self.deviceChoice.SetSelection(selection)
		self.deviceChoice.SetFocus()

		buttonSizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
		if buttonSizer:
			sHelper.addDialogDismissButtons(buttonSizer)

		mainSizer.Fit(self)
		self.SetSizer(mainSizer)
		self.CentreOnScreen()

	def getSelection(self):
		return self.deviceChoice.GetSelection()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	scriptCategory = _("Mikrofon Dinleme")
	__gestures = {
		"kb:NVDA+shift+m": "toggleMicrophoneListening",
		"kb:NVDA+shift+alt+m": "selectMicrophone",
	}

	def script_toggleMicrophoneListening(self, gesture):
		try:
			# Audio support is isolated from gesture registration. This lets the
			# command remain available even when a driver rejects a Core Audio call.
			core = importlib.import_module("globalPlugins.microphoneListenToggle")
			core.GlobalPlugin().script_toggleMicrophoneListening(gesture)
		except Exception as error:
			log.error("Microphone Listen Toggle audio operation failed", exc_info=True)
			ui.message(_("Mikrofon dinleme hatası: %s") % error)
			wx.CallAfter(wx.MessageBox, _("Mikrofon dinleme ayarı değiştirilemedi.\n\n%s") % error, _("Mikrofon dinleme hatası"), wx.OK | wx.ICON_WARNING)

	def script_selectMicrophone(self, gesture):
		wx.CallAfter(self._popupDeviceSelectionDialog)

	def _popupDeviceSelectionDialog(self):
		try:
			core = importlib.import_module("globalPlugins.microphoneListenToggle")
			devices = core.get_capture_devices()
			choices = [_('Varsayılan giriş aygıtı')]
			choices.extend(name for _, name in devices)
			selectedId = core._load_selected_device_id()
			selection = next((i + 1 for i, (deviceId, _) in enumerate(devices) if deviceId == selectedId), 0)

			gui.mainFrame.prePopup()
			try:
				dialog = DeviceSelectionDialog(gui.mainFrame, choices, selection)
				if dialog.ShowModal() == wx.ID_OK:
					index = dialog.getSelection()
					if index != wx.NOT_FOUND and 0 <= index < len(choices):
						core.set_selected_device_id("" if index == 0 else devices[index - 1][0])
						ui.message(_("Dinlenecek giriş aygıtı seçildi: %s") % choices[index])
				dialog.Destroy()
			finally:
				gui.mainFrame.postPopup()
		except Exception as error:
			log.error("Unable to list microphone devices", exc_info=True)
			wx.CallAfter(wx.MessageBox, _("Giriş aygıtları listelenemedi.\n\n%s") % error, _("Mikrofon dinleme hatası"), wx.OK | wx.ICON_WARNING)

	script_toggleMicrophoneListening.__doc__ = _("Mikrofon dinlemeyi aç/kapat")
	script_selectMicrophone.__doc__ = _("Dinlenecek giriş aygıtını seç")

