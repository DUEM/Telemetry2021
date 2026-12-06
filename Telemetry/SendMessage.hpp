#ifndef SENDMESSAGE_HEADER
#define SENDMESSAGE_HEADER

#include "src/CANApi/CanApiv04.hpp"

struct GPSData {
  CANHelper::Messages::Telemetry::_SpeedAndAngle speedAngle;
  CANHelper::Messages::Telemetry::_Latitude latitude;
  CANHelper::Messages::Telemetry::_Longitude longitude;
  CANHelper::Messages::Telemetry::_AltitudeAndSatellites altitudeSatellites;
};

void setupSending();
void sendMessage(CANHelper::Messages::CANMsg& msg);
void sendMessage(can_frame& msg);
void serviceXBee();          // send queued radio bytes without waiting; call every loop()
extern uint16_t xbeeDrops;   // frames left out of the radio stream (queue full) since the last status message

#endif
