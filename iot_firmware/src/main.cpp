#include <Arduino.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_SSD1306.h>
#include <MAX30105.h>
#include <NimBLEDevice.h>
#include <Preferences.h>
#include <Wire.h>
#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <string>

#include "config.h"
#include "spo2_algorithm.h"

namespace {

enum class AlarmState : uint8_t {
  IDLE,
  SOS_PENDING,
  SOS_ACTIVE,
};

enum class FallState : uint8_t {
  WATCHING,
  IMPACT_WINDOW,
  POST_IMPACT,
};

MAX30105 opticalSensor;
Adafruit_MPU6050 motionSensor;
Adafruit_SSD1306 display(128, 64, &Wire, -1);
Preferences preferences;

NimBLECharacteristic* emergencyPayloadCharacteristic = nullptr;
NimBLECharacteristic* telemetryCharacteristic = nullptr;
NimBLECharacteristic* sosNotificationCharacteristic = nullptr;

AlarmState alarmState = AlarmState::IDLE;
FallState fallState = FallState::WATCHING;
String triggerCode;
bool sosAcknowledged = false;
bool bleConnected = false;
bool bleEncrypted = false;
bool exerciseMode = false;
bool onWrist = false;
bool opticalSensorReady = false;
bool motionSensorReady = false;
bool displayReady = false;
bool preferencesReady = false;

uint8_t emergencyPayload[BandConfig::kMaxEmergencyPayloadBytes] = {};
size_t emergencyPayloadLength = 0;
String tagUid;

int heartRateBpm = -1;
int spo2Percent = -1;
bool spo2Valid = false;
uint32_t heartRateSamples[BandConfig::kHeartRateWindow] = {};
size_t heartRateSampleCount = 0;
size_t heartRateSampleIndex = 0;
uint32_t lastOpticalSampleAtMs = 0;

uint32_t redSamples[BandConfig::kSpo2SampleCount] = {};
uint32_t irSamples[BandConfig::kSpo2SampleCount] = {};
size_t opticalSampleCount = 0;

float motionMagnitudes[BandConfig::kMotionWindow] = {};
size_t motionSampleCount = 0;
size_t motionSampleIndex = 0;
float accelerationMagnitudeG = 0.0F;
float horizontalTiltDegrees = 0.0F;

bool rawButtonPressed = false;
bool stableButtonPressed = false;
uint32_t buttonCandidateSinceMs = 0;
uint32_t buttonPressedAtMs = 0;
uint32_t heartRateBreachSinceMs = 0;
uint32_t spo2BreachSinceMs = 0;
uint32_t pendingStartedAtMs = 0;
uint32_t nextVibrationAtMs = 0;
uint32_t vibrationPulseStartedAtMs = 0;
uint32_t freeFallStartedAtMs = 0;
uint32_t stillnessStartedAtMs = 0;
uint32_t lastSensorPollAtMs = 0;
uint32_t lastMotionPollAtMs = 0;
uint32_t lastTelemetryAtMs = 0;
uint32_t lastDisplayAtMs = 0;
bool vibrationIsOn = false;

void enterPending(const char* code, uint32_t now);
void cancelPending();
void publishSosNotification();

void logError(const char* message) {
  Serial.print("ERROR: ");
  Serial.println(message);
}

bool isEncryptedConnection(const NimBLEConnInfo& connectionInfo) {
  if (connectionInfo.isEncrypted()) {
    return true;
  }
  logError("Rejected BLE operation on an unencrypted connection");
  return false;
}

void loadEmergencyData() {
  const size_t storedLength = preferences.getBytesLength("s_emerg");
  if (storedLength > BandConfig::kMaxEmergencyPayloadBytes) {
    logError("Stored S_EMERG payload exceeds 504 bytes");
    preferences.remove("s_emerg");
    return;
  }
  if (storedLength > 0) {
    const size_t bytesRead =
        preferences.getBytes("s_emerg", emergencyPayload, storedLength);
    if (bytesRead != storedLength) {
      logError("Unable to load complete S_EMERG payload from NVS");
      emergencyPayloadLength = 0;
      return;
    }
    emergencyPayloadLength = storedLength;
  }
  tagUid = preferences.getString("tag_uid", "");
  exerciseMode = preferences.getBool("exercise", false);
}

void updateEmergencyCharacteristic() {
  if (emergencyPayloadCharacteristic != nullptr) {
    emergencyPayloadCharacteristic->setValue(
        emergencyPayload, emergencyPayloadLength);
  }
}

void setVibration(bool enabled) {
  vibrationIsOn = enabled;
  digitalWrite(BandConfig::kVibrationMotorPin, enabled ? HIGH : LOW);
}

void clearBreachTimers() {
  heartRateBreachSinceMs = 0;
  spo2BreachSinceMs = 0;
}

void enterIdle() {
  alarmState = AlarmState::IDLE;
  triggerCode = "";
  sosAcknowledged = false;
  pendingStartedAtMs = 0;
  nextVibrationAtMs = 0;
  setVibration(false);
  fallState = FallState::WATCHING;
  stillnessStartedAtMs = 0;
}

void enterPending(const char* code, uint32_t now) {
  if (alarmState != AlarmState::IDLE) {
    return;
  }
  alarmState = AlarmState::SOS_PENDING;
  triggerCode = code;
  pendingStartedAtMs = now;
  nextVibrationAtMs = now;
  setVibration(false);
}

void cancelPending() {
  if (alarmState == AlarmState::SOS_PENDING) {
    enterIdle();
    Serial.println("SOS cancelled before dispatch");
  }
}

void publishSosNotification() {
  if (sosNotificationCharacteristic == nullptr) {
    logError("SOS GATT characteristic is unavailable");
    return;
  }
  const String message = "SOS_ACTIVE:" + triggerCode;
  sosNotificationCharacteristic->setValue(message.c_str());
  if (bleConnected && bleEncrypted) {
    sosNotificationCharacteristic->notify();
  }
}

void activateSos() {
  alarmState = AlarmState::SOS_ACTIVE;
  setVibration(false);
  publishSosNotification();
  Serial.println("SOS dispatched");
}

void handleSosCommand(const std::string& command,
                      const NimBLEConnInfo& connectionInfo) {
  if (!isEncryptedConnection(connectionInfo)) {
    return;
  }
  if (command == "ACK_SOS") {
    if (alarmState == AlarmState::SOS_ACTIVE) {
      sosAcknowledged = true;
      Serial.println("SOS acknowledged by paired phone");
    } else {
      logError("ACK_SOS received when no SOS is active");
    }
    return;
  }
  if (command == "CANCEL_SOS") {
    if (alarmState == AlarmState::SOS_PENDING) {
      cancelPending();
    } else {
      logError("CANCEL_SOS is only accepted during the cancellation window");
    }
    return;
  }
  logError("Unsupported SOS command");
}

bool parseTagUid(const std::string& command, String& parsedUid) {
  constexpr char prefix[] = "TAG_UID:";
  if (command.size() != sizeof(prefix) - 1 + BandConfig::kTagUidBytes * 2 ||
      command.compare(0, sizeof(prefix) - 1, prefix) != 0) {
    return false;
  }
  parsedUid = "";
  for (size_t index = sizeof(prefix) - 1; index < command.size(); ++index) {
    const char digit = command[index];
    if (!isxdigit(static_cast<unsigned char>(digit))) {
      return false;
    }
    parsedUid += static_cast<char>(
        tolower(static_cast<unsigned char>(digit)));
  }
  return true;
}

void handleSyncCommand(const std::string& command,
                       const NimBLEConnInfo& connectionInfo) {
  if (!isEncryptedConnection(connectionInfo)) {
    return;
  }
  if (!preferencesReady) {
    logError("Sync rejected because NVS is unavailable");
    return;
  }

  if (command == "EXERCISE:1" || command == "EXERCISE:0") {
    const bool newExerciseMode = command == "EXERCISE:1";
    if (!preferences.putBool("exercise", newExerciseMode)) {
      logError("Unable to save exercise mode to NVS");
      return;
    }
    exerciseMode = newExerciseMode;
    return;
  }

  String parsedUid;
  if (parseTagUid(command, parsedUid)) {
    if (preferences.putString("tag_uid", parsedUid) != parsedUid.length()) {
      logError("Unable to save NTAG215 UID to NVS");
      return;
    }
    tagUid = parsedUid;
    return;
  }

  if (command.size() > BandConfig::kMaxEmergencyPayloadBytes) {
    logError("Rejected S_EMERG payload larger than 504 bytes");
    return;
  }
  if (command.empty() || static_cast<uint8_t>(command[0]) != 0x84) {
    logError("Rejected S_EMERG payload without canonical four-item envelope");
    return;
  }

  const size_t payloadLength = command.size();
  uint8_t incomingPayload[BandConfig::kMaxEmergencyPayloadBytes] = {};
  memcpy(incomingPayload, command.data(), payloadLength);
  const size_t bytesWritten =
      preferences.putBytes("s_emerg", incomingPayload, payloadLength);
  if (bytesWritten != payloadLength) {
    logError("Unable to persist complete S_EMERG payload in NVS");
    return;
  }
  memcpy(emergencyPayload, incomingPayload, payloadLength);
  emergencyPayloadLength = payloadLength;
  updateEmergencyCharacteristic();
}

class SosCommandCallbacks final : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* characteristic,
               NimBLEConnInfo& connectionInfo) override {
    handleSosCommand(characteristic->getValue(), connectionInfo);
  }
};

class SyncCommandCallbacks final : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* characteristic,
               NimBLEConnInfo& connectionInfo) override {
    handleSyncCommand(characteristic->getValue(), connectionInfo);
  }
};

class BandServerCallbacks final : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer*, NimBLEConnInfo& connectionInfo) override {
    bleConnected = true;
    bleEncrypted = connectionInfo.isEncrypted();
    if (!bleEncrypted) {
      NimBLEDevice::startSecurity(connectionInfo.getConnHandle());
    }
  }

  void onDisconnect(NimBLEServer*, NimBLEConnInfo&, int) override {
    bleConnected = false;
    bleEncrypted = false;
    NimBLEDevice::getAdvertising()->start();
  }

  void onAuthenticationComplete(NimBLEConnInfo& connectionInfo) override {
    bleEncrypted = connectionInfo.isEncrypted();
    if (!bleEncrypted) {
      logError("BLE pairing did not establish encryption");
    }
  }
};

void initializeBle() {
  NimBLEDevice::init(BandConfig::kDeviceName);
  NimBLEDevice::setMTU(517);
  NimBLEDevice::setSecurityAuth(true, false, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_NO_INPUT_OUTPUT);

  NimBLEServer* server = NimBLEDevice::createServer();
  server->setCallbacks(new BandServerCallbacks());

  NimBLEService* emergencyService =
      server->createService(BandConfig::kEmergencyServiceUuid);
  emergencyPayloadCharacteristic = emergencyService->createCharacteristic(
      BandConfig::kEmergencyPayloadUuid,
      NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::READ_ENC);
  updateEmergencyCharacteristic();

  NimBLEService* telemetryService =
      server->createService(BandConfig::kTelemetryServiceUuid);
  telemetryCharacteristic = telemetryService->createCharacteristic(
      BandConfig::kTelemetryUuid,
      NIMBLE_PROPERTY::NOTIFY | NIMBLE_PROPERTY::READ_ENC);

  NimBLEService* sosService =
      server->createService(BandConfig::kSosServiceUuid);
  sosNotificationCharacteristic = sosService->createCharacteristic(
      BandConfig::kSosNotificationUuid,
      NIMBLE_PROPERTY::NOTIFY | NIMBLE_PROPERTY::READ_ENC);
  NimBLECharacteristic* sosCommandCharacteristic =
      sosService->createCharacteristic(
          BandConfig::kSosCommandUuid,
          NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_ENC);
  sosCommandCharacteristic->setCallbacks(new SosCommandCallbacks());

  NimBLEService* syncService =
      server->createService(BandConfig::kSyncServiceUuid);
  NimBLECharacteristic* syncCommandCharacteristic =
      syncService->createCharacteristic(
          BandConfig::kSyncCommandUuid,
          NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_ENC);
  syncCommandCharacteristic->setCallbacks(new SyncCommandCallbacks());
  server->start();

  NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
  advertising->addServiceUUID(BandConfig::kEmergencyServiceUuid);
  advertising->setName(BandConfig::kDeviceName);
  advertising->enableScanResponse(true);
  advertising->start();
}

void updateButton(uint32_t now) {
  const bool pressed = digitalRead(BandConfig::kSosButtonPin) == LOW;
  if (pressed != rawButtonPressed) {
    rawButtonPressed = pressed;
    buttonCandidateSinceMs = now;
  }
  if (pressed != stableButtonPressed &&
      now - buttonCandidateSinceMs >= BandConfig::kButtonDebounceMs) {
    stableButtonPressed = pressed;
    if (stableButtonPressed) {
      buttonPressedAtMs = now;
      if (alarmState == AlarmState::SOS_PENDING) {
        cancelPending();
      }
    }
  }

  if (alarmState == AlarmState::IDLE && stableButtonPressed &&
      now - buttonPressedAtMs >= BandConfig::kManualHoldMs) {
    enterPending("A1_BUTTON", now);
  }
}

void addHeartRateSample(uint32_t bpm) {
  heartRateSamples[heartRateSampleIndex] = bpm;
  heartRateSampleIndex =
      (heartRateSampleIndex + 1) % BandConfig::kHeartRateWindow;
  if (heartRateSampleCount < BandConfig::kHeartRateWindow) {
    ++heartRateSampleCount;
  }
  uint32_t total = 0;
  for (size_t index = 0; index < heartRateSampleCount; ++index) {
    total += heartRateSamples[index];
  }
  heartRateBpm = static_cast<int>(total / heartRateSampleCount);
}

void updateSpo2Estimate() {
  if (opticalSampleCount < BandConfig::kSpo2SampleCount) {
    return;
  }

  int32_t calculatedSpo2 = -1;
  int32_t calculatedHeartRate = -1;
  int8_t validSpo2Result = 0;
  int8_t validHeartRateResult = 0;
  maxim_heart_rate_and_oxygen_saturation(
      irSamples, static_cast<int32_t>(BandConfig::kSpo2SampleCount),
      redSamples, &calculatedSpo2, &validSpo2Result,
      &calculatedHeartRate, &validHeartRateResult);
  constexpr size_t retainedSampleCount =
      BandConfig::kSpo2SampleCount - BandConfig::kSpo2SamplesPerUpdate;
  memmove(redSamples, redSamples + BandConfig::kSpo2SamplesPerUpdate,
          retainedSampleCount * sizeof(redSamples[0]));
  memmove(irSamples, irSamples + BandConfig::kSpo2SamplesPerUpdate,
          retainedSampleCount * sizeof(irSamples[0]));
  opticalSampleCount = retainedSampleCount;

  if (validSpo2Result != 0 && calculatedSpo2 >= 0 &&
      calculatedSpo2 <= 100) {
    spo2Percent = calculatedSpo2;
    spo2Valid = true;
  } else {
    spo2Percent = -1;
    spo2Valid = false;
  }

  if (validHeartRateResult != 0 && calculatedHeartRate >= 30 &&
      calculatedHeartRate <= 220) {
    addHeartRateSample(static_cast<uint32_t>(calculatedHeartRate));
  } else {
    heartRateBpm = -1;
    heartRateSampleCount = 0;
  }
}

void pollOpticalSensor(uint32_t now) {
  if (!opticalSensorReady || now - lastSensorPollAtMs < BandConfig::kSensorPollMs) {
    return;
  }
  lastSensorPollAtMs = now;

  opticalSensor.check();
  while (opticalSensor.available()) {
    const uint32_t irValue = opticalSensor.getIR();
    const uint32_t redValue = opticalSensor.getRed();
    opticalSensor.nextSample();

    lastOpticalSampleAtMs = now;
    onWrist = irValue >= BandConfig::kOffWristIrThreshold;
    if (!onWrist) {
      clearBreachTimers();
      heartRateBpm = -1;
      spo2Percent = -1;
      spo2Valid = false;
      opticalSampleCount = 0;
      heartRateSampleCount = 0;
      if (opticalSensorReady) {
        opticalSensor.clearFIFO();
      }
      continue;
    }

    redSamples[opticalSampleCount] = redValue;
    irSamples[opticalSampleCount] = irValue;
    ++opticalSampleCount;
    updateSpo2Estimate();
  }
}

bool opticalDataIsFresh(uint32_t now) {
  return opticalSensorReady && lastOpticalSampleAtMs != 0 &&
      now - lastOpticalSampleAtMs <= 1000;
}

void invalidateStaleOpticalData(uint32_t now) {
  if (opticalDataIsFresh(now) || lastOpticalSampleAtMs == 0) {
    return;
  }
  onWrist = false;
  heartRateBpm = -1;
  spo2Percent = -1;
  spo2Valid = false;
  heartRateSampleCount = 0;
  opticalSampleCount = 0;
  clearBreachTimers();
}

float calculateMotionVariance() {
  if (motionSampleCount < BandConfig::kMotionWindow) {
    return INFINITY;
  }
  float sum = 0.0F;
  float squareSum = 0.0F;
  for (float magnitude : motionMagnitudes) {
    sum += magnitude;
    squareSum += magnitude * magnitude;
  }
  const float mean = sum / BandConfig::kMotionWindow;
  return (squareSum / BandConfig::kMotionWindow) - mean * mean;
}

void resetFallDetector() {
  fallState = FallState::WATCHING;
  stillnessStartedAtMs = 0;
}

void updateFallDetector(uint32_t now) {
  if (!motionSensorReady || alarmState != AlarmState::IDLE || !onWrist) {
    resetFallDetector();
    return;
  }

  if (fallState == FallState::WATCHING) {
    if (accelerationMagnitudeG < BandConfig::kFreeFallThresholdG) {
      freeFallStartedAtMs = now;
      fallState = FallState::IMPACT_WINDOW;
    }
    return;
  }

  if (fallState == FallState::IMPACT_WINDOW) {
    if (accelerationMagnitudeG > BandConfig::kImpactThresholdG &&
        now - freeFallStartedAtMs <= BandConfig::kFallImpactWindowMs) {
      stillnessStartedAtMs = 0;
      fallState = FallState::POST_IMPACT;
      return;
    }
    if (now - freeFallStartedAtMs > BandConfig::kFallImpactWindowMs) {
      resetFallDetector();
    }
    return;
  }

  const bool still =
      calculateMotionVariance() < BandConfig::kStillnessVarianceThresholdG2;
  const bool tilted =
      horizontalTiltDegrees > BandConfig::kFallTiltThresholdDegrees;
  if (!still || !tilted) {
    stillnessStartedAtMs = 0;
    return;
  }
  if (stillnessStartedAtMs == 0) {
    stillnessStartedAtMs = now;
    return;
  }
  if (now - stillnessStartedAtMs >= BandConfig::kFallStillnessDurationMs) {
    enterPending("A4_FALL", now);
  }
}

void pollMotionSensor(uint32_t now) {
  if (!motionSensorReady || now - lastMotionPollAtMs < BandConfig::kMotionPollMs) {
    return;
  }
  lastMotionPollAtMs = now;

  sensors_event_t acceleration;
  sensors_event_t gyroscope;
  sensors_event_t temperature;
  motionSensor.getEvent(&acceleration, &gyroscope, &temperature);
  const float ax = acceleration.acceleration.x / SENSORS_GRAVITY_STANDARD;
  const float ay = acceleration.acceleration.y / SENSORS_GRAVITY_STANDARD;
  const float az = acceleration.acceleration.z / SENSORS_GRAVITY_STANDARD;
  accelerationMagnitudeG = sqrtf(ax * ax + ay * ay + az * az);
  horizontalTiltDegrees =
      atan2f(sqrtf(ax * ax + ay * ay), fabsf(az)) * 180.0F / PI;
  motionMagnitudes[motionSampleIndex] = accelerationMagnitudeG;
  motionSampleIndex = (motionSampleIndex + 1) % BandConfig::kMotionWindow;
  if (motionSampleCount < BandConfig::kMotionWindow) {
    ++motionSampleCount;
  }
  updateFallDetector(now);
}

void updateBreachTimers(uint32_t now) {
  if (alarmState != AlarmState::IDLE || !onWrist || !opticalDataIsFresh(now)) {
    clearBreachTimers();
    return;
  }

  const int highHeartRateThreshold = exerciseMode
      ? BandConfig::kExerciseHighHeartRateBpm
      : BandConfig::kRestingHighHeartRateBpm;
  const bool heartRateBreach = heartRateBpm >= 0 &&
      (heartRateBpm < BandConfig::kLowHeartRateBpm ||
       heartRateBpm > highHeartRateThreshold);
  if (heartRateBreach) {
    if (heartRateBreachSinceMs == 0) {
      heartRateBreachSinceMs = now;
    } else if (now - heartRateBreachSinceMs >= BandConfig::kBreachDurationMs) {
      enterPending("A2_HEART_RATE", now);
      return;
    }
  } else {
    heartRateBreachSinceMs = 0;
  }

  if (spo2Valid && spo2Percent < BandConfig::kLowSpo2Percent) {
    if (spo2BreachSinceMs == 0) {
      spo2BreachSinceMs = now;
    } else if (now - spo2BreachSinceMs >= BandConfig::kBreachDurationMs) {
      enterPending("A3_SPO2", now);
    }
  } else {
    spo2BreachSinceMs = 0;
  }
}

void updateAlarmState(uint32_t now) {
  if (alarmState != AlarmState::SOS_PENDING) {
    return;
  }

  if (static_cast<int32_t>(now - nextVibrationAtMs) >= 0) {
    setVibration(true);
    vibrationPulseStartedAtMs = now;
    nextVibrationAtMs = now + BandConfig::kVibrationPeriodMs;
  }
  if (vibrationIsOn &&
      now - vibrationPulseStartedAtMs >= BandConfig::kVibrationPulseMs) {
    setVibration(false);
  }
  if (now - pendingStartedAtMs >= BandConfig::kSosCountdownMs) {
    activateSos();
  }
}

int readBatteryPercent() {
  return -1;
}

const char* alarmStateName() {
  switch (alarmState) {
    case AlarmState::IDLE:
      return "IDLE";
    case AlarmState::SOS_PENDING:
      return "SOS_PENDING";
    case AlarmState::SOS_ACTIVE:
      return "SOS_ACTIVE";
  }
  return "UNKNOWN";
}

void sendTelemetry(uint32_t now) {
  if (!bleConnected || !bleEncrypted ||
      now - lastTelemetryAtMs < BandConfig::kTelemetryPeriodMs) {
    return;
  }
  lastTelemetryAtMs = now;
  char frame[160];
  snprintf(frame, sizeof(frame),
           "{\"hr\":%d,\"spo2\":%d,\"on_wrist\":%s,"
           "\"exercise_mode\":%s,\"battery\":%d,\"state\":\"%s\"}",
           heartRateBpm, spo2Valid ? spo2Percent : -1,
           onWrist ? "true" : "false",
           exerciseMode ? "true" : "false", readBatteryPercent(),
           alarmStateName());
  telemetryCharacteristic->setValue(frame);
  telemetryCharacteristic->notify();
}

void drawDisplay(uint32_t now) {
  if (!displayReady || now - lastDisplayAtMs < BandConfig::kDisplayRefreshMs) {
    return;
  }
  lastDisplayAtMs = now;
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setTextSize(1);
  display.setCursor(0, 0);

  if (alarmState == AlarmState::SOS_PENDING) {
    const uint32_t elapsed = now - pendingStartedAtMs;
    const uint32_t remaining =
        elapsed >= BandConfig::kSosCountdownMs
            ? 0
            : (BandConfig::kSosCountdownMs - elapsed + 999) / 1000;
    display.println("EMERGENCY");
    display.print("SOS IN ");
    display.print(remaining);
    display.println("s");
    display.println("PRESS TO CANCEL");
  } else if (alarmState == AlarmState::SOS_ACTIVE) {
    display.println("SOS DISPATCHED");
    display.print("Trigger: ");
    display.println(triggerCode);
    if (sosAcknowledged) {
      display.println("SOS ACKNOWLEDGED");
    }
  } else if (!opticalSensorReady) {
    display.println("MAX30102 ERROR");
    display.println("Check I2C wiring");
  } else if (!motionSensorReady) {
    display.println("MPU6050 ERROR");
    display.println("Fall detection off");
  } else if (!opticalDataIsFresh(now)) {
    display.println("OPTICAL DATA STALE");
    display.println("Check sensor fit");
  } else if (!onWrist) {
    display.println("Band Off-Wrist");
  } else {
    display.println("MediTrust Band");
    display.print("HR: ");
    if (heartRateBpm >= 0) {
      display.print(heartRateBpm);
      display.println(" bpm");
    } else {
      display.println("--");
    }
    display.print("SpO2: ");
    if (spo2Valid) {
      display.print(spo2Percent);
      display.println("%");
    } else {
      display.println("--");
    }
    display.print("Mode: ");
    display.println(exerciseMode ? "Exercise" : "Rest");
    if (motionSensorReady) {
      display.println("Hold button 3s for SOS");
    } else {
      display.println("Fall sensor error");
    }
  }
  display.display();
}

void initializeSensors() {
  Wire.begin(BandConfig::kI2cSdaPin, BandConfig::kI2cSclPin);
  Wire.setClock(400000);

  opticalSensorReady =
      opticalSensor.begin(Wire, I2C_SPEED_FAST, BandConfig::kMax30102Address);
  if (opticalSensorReady) {
    opticalSensor.setup(60, 4, 2, 100, 411, 4096);
    opticalSensor.setPulseAmplitudeRed(0x2A);
    opticalSensor.setPulseAmplitudeIR(0x2A);
    opticalSensor.setPulseAmplitudeGreen(0);
  } else {
    logError("MAX30102 not found at I2C address 0x57");
  }

  motionSensorReady = motionSensor.begin(BandConfig::kMpu6050Address, &Wire);
  if (motionSensorReady) {
    motionSensor.setAccelerometerRange(MPU6050_RANGE_8_G);
    motionSensor.setGyroRange(MPU6050_RANGE_500_DEG);
    motionSensor.setFilterBandwidth(MPU6050_BAND_21_HZ);
  } else {
    logError("MPU6050 not found at I2C address 0x68");
  }

  displayReady = display.begin(SSD1306_SWITCHCAPVCC,
                              BandConfig::kSsd1306Address);
  if (!displayReady) {
    logError("SSD1306 OLED not found at I2C address 0x3C");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
  pinMode(BandConfig::kSosButtonPin, INPUT_PULLUP);
  pinMode(BandConfig::kVibrationMotorPin, OUTPUT);
  setVibration(false);

  preferencesReady = preferences.begin("meditrust", false);
  if (!preferencesReady) {
    logError("Unable to open band Preferences namespace");
  } else {
    loadEmergencyData();
  }

  initializeSensors();
  initializeBle();

  if (displayReady) {
    display.clearDisplay();
    display.setTextColor(SSD1306_WHITE);
    display.setTextSize(1);
    display.setCursor(0, 0);
    display.println("MediTrust Band");
    display.println("BLE ready");
    display.display();
  }
}

void loop() {
  const uint32_t now = millis();
  updateButton(now);
  pollOpticalSensor(now);
  invalidateStaleOpticalData(now);
  pollMotionSensor(now);
  updateBreachTimers(now);
  updateAlarmState(now);
  sendTelemetry(now);
  drawDisplay(now);
}
