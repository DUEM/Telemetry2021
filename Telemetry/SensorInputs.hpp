
#include <stdint.h>

#define SLEEP_INT 33
#define FLAG_INT 22

void setupSensorInputs();
void powerStatus(); //Power check
void flagStatus(); //Marker switch check

void updateGPS(); //Send the GPS messages (TimeAndFix; position, speed and altitude with a fix)
bool readGPS(); //Read and parse the GPS module's sentences: true if a new GPS second's RMC sentence was parsed
uint8_t gpsUpdateSeconds(); //Send the GPS messages every this many GPS seconds (gps_update in config.txt)
// Longest wait at start-up for the GPS to report the time (it sends a sentence
// about once a second, and keeps the time on its backup battery)
#define GPS_TIME_WAIT_MS 3000
void waitForGPSTime(); //At start-up: wait up to GPS_TIME_WAIT_MS for the GPS time
long whenTimeFix(); //For time resolving
