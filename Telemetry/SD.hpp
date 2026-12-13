#ifndef SD_HEADER
#define SD_HEADER

#include <stdint.h>

struct conf {
    unsigned int gps_update;
    unsigned int sd_update;
    unsigned int status_update;
    unsigned int mppt_update;
    int gps_nmea_log;  // 1: record the raw GPS NMEA stream in YYMMDDNN.gps (default), 0: don't
};

void setupSD();
void startSDLog();
void logCANFrame(const uint8_t* frame, uint8_t len); // buffer one frame for the CAN log (.BIN)
void logNMEAChar(char c);           // buffer one raw GPS byte for the NMEA log (.GPS)
void serviceSDLogs(bool canBusQuiet); // write buffered blocks / flush; call every loop(), after readCAN()
void sendSDTest();                  // TEMPORARY SOLUTION: SD wait test results, message 0x112 (SD.cpp)
void requestSDFlush();              // flush both log files at the next quiet moment
extern uint16_t sdForcedWrites;     // blocks written without waiting for a quiet moment (buffer full)

void getConfig();

void SDwriteLine();
void SDwrite();

#endif
