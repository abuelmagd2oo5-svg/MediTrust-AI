# MediTrust Emergency Smart Band firmware

This is the ESP32-C3 SuperMini Arduino/PlatformIO firmware for the Smart Band
hardware and BLE protocol. It caches the backend-produced encrypted `S_EMERG`
envelope as opaque bytes; it does not decrypt, create, or modify clinical data.
The firmware is a prototype and is not a certified medical device.

## Hardware and wiring

| Component | Signal | ESP32-C3 SuperMini |
| --- | --- | --- |
| MAX30102, I2C address `0x57` | SDA | GPIO 8 |
| MAX30102, I2C address `0x57` | SCL | GPIO 9 |
| MPU6050, I2C address `0x68` | SDA / SCL | Shared GPIO 8 / GPIO 9 |
| SSD1306 128x64 OLED, I2C address `0x3C` | SDA / SCL | Shared GPIO 8 / GPIO 9 |
| SOS / cancel momentary button | One terminal | GPIO 4 (`INPUT_PULLUP`) |
| SOS / cancel momentary button | Other terminal | GND (active LOW) |
| Vibration motor | GPIO control | GPIO 5 through a 2N2222 driver |
| Vibration motor | Motor supply | External rated supply; transistor flyback diode required |
| NTAG215 (504-byte user memory) | NFC | Passive tag; phone app reads/writes it externally |

Use a common ground for the MCU, sensor modules, and motor driver. Do not drive
the motor directly from GPIO 5; use the transistor, a base resistor, and a
flyback diode. Power sensor modules at their specified logic voltage and check
their pull-ups before joining the I2C bus. Mount the NTAG215 with the specified
2 mm ferrite spacer. The phone app owns physical NFC operations and may mirror
the seven-byte tag UID to the band as `TAG_UID:<14 hex digits>`.

No battery-voltage ADC pin or divider is specified for this board design.
Telemetry therefore reports `battery: -1` (unknown), not a fabricated
percentage. Do not connect a battery to an ADC input without a designed,
measured divider and an explicitly verified board pin.

## Build and upload with PlatformIO

Install PlatformIO Core and a USB serial driver if required, then from this
directory run:

```powershell
pio run
pio run --target upload
pio device monitor --baud 115200
```

`platformio.ini` selects `esp32-c3-devkitm-1` and installs NimBLE-Arduino,
SparkFun MAX3010x, Adafruit MPU6050, Adafruit SSD1306, Adafruit GFX, and
Adafruit Unified Sensor.

For Arduino IDE, open `meditrust_band/meditrust_band.ino` as the sketch, install
the same libraries through Library Manager, select an ESP32-C3 board, and
ensure the IDE can resolve `../src/main.cpp` and `../src/config.h`. PlatformIO
is the reproducible build configuration.

## BLE GATT and protocol test

The band advertises as `MediTrust-Band` with the emergency service UUID; all
four services are discoverable after connection. Characteristics that expose
patient data or accept commands require an encrypted, bonded BLE connection.
Pair the intended phone first, then use a BLE browser such as nRF Connect to
verify:

| Service | Characteristic | Access | Expected data |
| --- | --- | --- | --- |
| `0000fe01-0000-1000-8000-00805f9b34fb` | `0000fe02-0000-1000-8000-00805f9b34fb` | Encrypted read | Cached opaque canonical-CBOR `S_EMERG`, at most 504 bytes |
| `0000fe10-0000-1000-8000-00805f9b34fb` | `0000fe11-0000-1000-8000-00805f9b34fb` | Encrypted read / notify | JSON telemetry every 2 seconds while connected |
| `0000fe20-0000-1000-8000-00805f9b34fb` | `0000fe21-0000-1000-8000-00805f9b34fb` | Encrypted read / notify | `SOS_ACTIVE:A1_BUTTON`, `A2_HEART_RATE`, `A3_SPO2`, or `A4_FALL` |
| `0000fe20-0000-1000-8000-00805f9b34fb` | `0000fe22-0000-1000-8000-00805f9b34fb` | Encrypted write | UTF-8 `ACK_SOS` or `CANCEL_SOS` |
| `0000fe30-0000-1000-8000-00805f9b34fb` | `0000fe31-0000-1000-8000-00805f9b34fb` | Encrypted write | Binary envelope, `TAG_UID:<14 hex digits>`, `EXERCISE:1`, or `EXERCISE:0` |

Subscribe to telemetry and SOS notifications after pairing. Check that the
telemetry keys are `hr`, `spo2`, `on_wrist`, `exercise_mode`, `battery`, and
`state`; unavailable heart rate and SpO2 are reported as `-1`, and the
unspecified battery input is `-1`. Use only the backend-generated encrypted
envelope when testing payload sync. The firmware enforces the 504-byte limit
and requires the canonical four-item CBOR array prefix; it does not validate
the envelope signature.

Try a button hold of at least 3 seconds, verify the 20-second cancel countdown
and vibration pulses, then press GPIO 4 during the countdown and confirm that
the state returns to `IDLE` without an SOS notification. Repeat without
cancelling and verify the `SOS_ACTIVE:A1_BUTTON` notification after 20
seconds. `CANCEL_SOS` cancels only a pending SOS; an already dispatched SOS
cannot be recalled. `ACK_SOS` records acknowledgement and does not erase the
dispatch.

## Detection and commissioning notes

Off-wrist is detected at MAX30102 IR below 50,000; it clears HR/SpO2 breach
timers and shows `Band Off-Wrist`. A1 is a debounced 3-second hold. A2, A3,
and A4 use the configured thresholds and continuous breach/stillness windows
in `src/config.h`. Exercise mode changes the high-HR threshold from 130 to
175 BPM.

The firmware uses the Maxim pulse-oximetry algorithm bundled with the SparkFun
MAX3010x library over a 100-sample rolling window refreshed every 25 samples.
It remains a prototype measurement, not clinically validated, and must not be
used for diagnosis, treatment, or patient-care decisions. Sensor fit, optical
calibration, motion variance, fall orientation, alert thresholds, battery
measurement, BLE pairing procedure, and end-to-end responder dispatch all
require hardware-in-the-loop validation and clinical and security review
before any real-world use. A BLE notification is emitted only to an encrypted
connected client; the firmware does not itself dispatch an emergency to a
backend or responder.
