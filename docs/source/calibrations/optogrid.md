## OptoGrid Calibration

![OptoGrid calibration screen](/_static/optogrid_calibration.webp)

[OptoGrid](https://github.com/erlichlab/optogrid) is a wireless, head-mounted
optogenetic stimulation device: a 64-µLED array over the brain, controlled over
Bluetooth, with an IMU that records head movements. This panel provides a visual map of
its LEDs for composing an LED selection and inspecting the device over Bluetooth.

Always available in the `CALIBRATION` screen.

### Scanning and connecting

**SCAN** looks for nearby OptoGrid devices over Bluetooth Low Energy. Selecting one
and connecting reads back its current parameters and battery level (mV and estimated
percentage) — useful to check the device is alive and see what it's currently
configured with before a session. While connected, the battery level is updated every
second (each time the screen refreshes, see `UPDATE_TIME_TABLE`).

### Selecting LEDs

Click or drag on the interactive brain map to toggle individual LEDs on or off. The
selection is a 64-bit mask (`led_selection`) mapping directly to anatomical
coordinates on the map, so you can compose exactly which LEDs a stimulation should
target by eye instead of working out bit positions by hand.

### Stimulation parameters

The panel also lists the device's stimulation parameters for reference: sequence
length, LED selection, duration, period, pulse width, amplitude, PWM frequency, and
ramp up/down — the same parameters a task sets when driving the device via
`village.devices.optogrid.OptoGrid`.

---

Want to write your own calibration panel? See [Custom Calibrations](../advanced_customization/calibrations.md) and the [led_calibration.py](../examples/led_calibration.md) example.
