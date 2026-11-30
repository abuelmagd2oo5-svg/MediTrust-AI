#pragma once

#include <Arduino.h>

namespace BandConfig {
constexpr uint8_t kI2cSdaPin = 8;
constexpr uint8_t kI2cSclPin = 9;
constexpr uint8_t kSosButtonPin = 4;
constexpr uint8_t kVibrationMotorPin = 5;

constexpr uint8_t kMax30102Address = 0x57;
constexpr uint8_t kMpu6050Address = 0x68;
constexpr uint8_t kSsd1306Address = 0x3C;
constexpr int8_t kBatteryAdcPin = -1;

constexpr char kDeviceName[] = "MediTrust-Band";
constexpr char kEmergencyServiceUuid[] =
    "0000fe01-0000-1000-8000-00805f9b34fb";
constexpr char kEmergencyPayloadUuid[] =
    "0000fe02-0000-1000-8000-00805f9b34fb";
constexpr char kTelemetryServiceUuid[] =
    "0000fe10-0000-1000-8000-00805f9b34fb";
constexpr char kTelemetryUuid[] =
    "0000fe11-0000-1000-8000-00805f9b34fb";
constexpr char kSosServiceUuid[] =
    "0000fe20-0000-1000-8000-00805f9b34fb";
constexpr char kSosNotificationUuid[] =
    "0000fe21-0000-1000-8000-00805f9b34fb";
constexpr char kSosCommandUuid[] =
    "0000fe22-0000-1000-8000-00805f9b34fb";
constexpr char kSyncServiceUuid[] =
    "0000fe30-0000-1000-8000-00805f9b34fb";
constexpr char kSyncCommandUuid[] =
    "0000fe31-0000-1000-8000-00805f9b34fb";

constexpr size_t kMaxEmergencyPayloadBytes = 504;
constexpr size_t kTagUidBytes = 7;
constexpr uint32_t kButtonDebounceMs = 30;
constexpr uint32_t kManualHoldMs = 3000;
constexpr uint32_t kBreachDurationMs = 30000;
constexpr uint32_t kSosCountdownMs = 20000;
constexpr uint32_t kSensorPollMs = 20;
constexpr uint32_t kMotionPollMs = 50;
constexpr uint32_t kTelemetryPeriodMs = 2000;
constexpr uint32_t kDisplayRefreshMs = 250;
constexpr uint32_t kVibrationPeriodMs = 1000;
constexpr uint32_t kVibrationPulseMs = 150;
constexpr uint32_t kSpo2SampleCount = 100;
constexpr size_t kSpo2SamplesPerUpdate = 25;
constexpr size_t kHeartRateWindow = 4;
constexpr size_t kMotionWindow = 30;

constexpr uint32_t kOffWristIrThreshold = 50000;
constexpr int kLowHeartRateBpm = 45;
constexpr int kRestingHighHeartRateBpm = 130;
constexpr int kExerciseHighHeartRateBpm = 175;
constexpr int kLowSpo2Percent = 90;
constexpr float kFreeFallThresholdG = 0.8F;
constexpr float kImpactThresholdG = 2.2F;
constexpr uint32_t kFallImpactWindowMs = 500;
constexpr float kStillnessVarianceThresholdG2 = 0.15F;
constexpr float kFallTiltThresholdDegrees = 55.0F;
constexpr uint32_t kFallStillnessDurationMs = 3000;
}  // namespace BandConfig
