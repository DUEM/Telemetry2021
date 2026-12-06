#include "StatusMsg.hpp"
#include "SendMessage.hpp"

CANHelper::Messages::Telemetry::_SystemStatusMessages sysStatus; //access in all other compilation units

void updateStatus() {
  sendMessage(sysStatus);
}

void setPowerStatus(uint8_t s) {
  sysStatus.data.Power = s;
}
void setWritingSDStatus(uint8_t s) {
  sysStatus.data.WritingToSd = s;
}
void setGPSObtainedStatus(uint8_t s) {
  sysStatus.data.GpsTimeObtained = s;
}
void setLoadedConfigStatus(uint8_t s) {
  sysStatus.data.LoadedConfig = s;
}
void setMarkerFlagStatus(uint8_t s) {
  sysStatus.data.Flag = s;
}
// The CANApi message still calls bytes 5, 6 and 7 Spare1, Spare2 and Spare3; the
// receiver's dbc/Telemetry.dbc names them CanOverflows, MaxLoopTime and RadioDrops.
void setCanOverflowsStatus(uint8_t s) {
  sysStatus.data.Spare1 = s;
}
void setMaxLoopTimeStatus(uint8_t s) {
  sysStatus.data.Spare2 = s;
}
void setRadioDropsStatus(uint8_t s) {
  sysStatus.data.Spare3 = s;
}
