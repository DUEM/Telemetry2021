#define USE_MSG_Telemetry_SystemStatusMessages
#define USE_MSG_Telemetry_TimeAndFix
#define USE_MSG_Telemetry_SpeedAndAngle
#define USE_MSG_Telemetry_Latitude
#define USE_MSG_Telemetry_Longitude
#define USE_MSG_Telemetry_AltitudeAndSatellites

// DriverControls SpeedValCurrVal (0x501) has no handler of its own: like every
// other CAN frame it is logged and sent to the radio by processAll(). (Its old
// test handler echoed each frame back onto the CAN bus, so the motor
// controller received every drive command twice, and printed it on USB.)

#define USE_MSG_Telemetry_MpptPollJaved
#define USE_MSG_Telemetry_MpptPollWoof

#define PROCESS_ALL_MSG
