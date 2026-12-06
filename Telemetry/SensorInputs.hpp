
#define SLEEP_INT 33
#define FLAG_INT 22

void setupSensorInputs();
void powerStatus(); //Power check
void flagStatus(); //Marker switch check

void updateGPS(); //Update GPS
void readGPS(); //Get GPS to read
// Longest wait at start-up for the GPS to report the time (it sends a sentence
// about once a second, and keeps the time on its backup battery)
#define GPS_TIME_WAIT_MS 3000
void waitForGPSTime(); //At start-up: wait up to GPS_TIME_WAIT_MS for the GPS time
long whenTimeFix(); //For time resolving
