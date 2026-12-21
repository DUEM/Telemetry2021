#include "Adafruit_PMTK.h"
#include "SensorInputs.hpp"
#include "SerialDebugMacros.hpp"
#include <Adafruit_GPS.h>
#include "src/CANApi/CanApiv04.hpp"
#include "StatusMsg.hpp"
#include "SD.hpp"
#include "SendMessage.hpp"
using namespace CANHelper::Messages::Telemetry;

#define GPSSerial Serial1 //hardware serial that GPS is connected to
//#define GPSECHO //enables GPS debug messages to serial (echoes every GPS char over USB; bench debugging only)

//Boolean states
bool car_on; // = !safestate
bool flag_status;
Adafruit_GPS GPS(&GPSSerial); //GPS handle

_TimeAndFix time; //store time in memory
extern conf config;
extern CANHelper::CanMsgHandler CANHandler;
long millisWhenGpsTimeUpdate;

void updateTimeCANMsg() {
  time.data.GpsHour = GPS.hour;
  time.data.GpsMinute = GPS.minute;
  time.data.GpsSeconds = GPS.seconds;
  time.data.GpsDay = GPS.day;
  time.data.GpsMonth = GPS.month;
  time.data.GpsYear = GPS.year;
  time.data.GpsFix = GPS.fix;
  time.data.GpsFixquality = GPS.fixquality;
  millisWhenGpsTimeUpdate = millis();
}

GPSData gpsData; //would be nice if this worked by using 1 can_frame variable rather than a struct of 4
void gps2canMsgs() {
  // Position messages, sent only with a position fix (see updateGPS). The
  // TimeAndFix message is sent separately, as soon as the GPS has the time.

  // Speed + angle
  gpsData.speedAngle.data.GpsSpeed = GPS.speed;
  gpsData.speedAngle.data.GpsAngle = GPS.angle;
  sendMessage(gpsData.speedAngle);

  // Latitude + longitude together (0x0FB), from the same fix. Replaces the
  // separate Latitude (248) and Longitude (249) messages, which sent NMEA
  // ddmm.mmmm as a float with the hemisphere as a separate character.
  // latitude_fixed/longitude_fixed are degrees x 1e7 parsed from the NMEA text
  // with integer maths only. Don't build them from latitudeDegrees: a double is
  // only 32-bit on the Mega (about 0.4 m steps at our latitude).
  // Adafruit_GPS 1.9 already makes south/west negative; older versions gave
  // the magnitude only. Taking the magnitude and applying the hemisphere here
  // is correct with either.
  int32_t lat = labs(GPS.latitude_fixed);
  int32_t lon = labs(GPS.longitude_fixed);
  if (GPS.lat == 'S') lat = -lat;
  if (GPS.lon == 'W') lon = -lon;
  gpsData.position.data.GpsLatitudeDeg = lat;
  gpsData.position.data.GpsLongitudeDeg = lon;
  sendMessage(gpsData.position);

  // Altitude + satellites
  gpsData.altitudeSatellites.data.GpsAltitude = GPS.altitude;
  gpsData.altitudeSatellites.data.GpsSatellites = GPS.satellites;
  sendMessage(gpsData.altitudeSatellites);

  //testing time since time fix function
  //Serial.println(GPS.secondsSinceTime());
}
/*can_frame GPSMessageStore;
void gps2canMsgs() { //doesnt work because casting from can_frame does not add id and dlc
  // Time + fix
  updateTimeCANMsg();
  sendMessage(time);

  // Speed + angle
  ((_SpeedAndAngle&) GPSMessageStore).data.GpsSpeed = GPS.speed;
  ((_SpeedAndAngle&) GPSMessageStore).data.GpsAngle = GPS.angle;
  sendMessage(GPSMessageStore);

  // Latitude
  ((_Latitude&) GPSMessageStore).data.GpsLatitude = GPS.latitude;
  ((_Latitude&) GPSMessageStore).data.GpsLat = GPS.lat;
  sendMessage(GPSMessageStore);

  // Longitude
  ((_Longitude&) GPSMessageStore).data.GpsLongitude = GPS.longitude;
  ((_Longitude&) GPSMessageStore).data.GpsLon = GPS.lon;
  sendMessage(GPSMessageStore);

  // Altitude + satellites
  ((_AltitudeAndSatellites&) GPSMessageStore).data.GpsAltitude = GPS.altitude;
  ((_AltitudeAndSatellites&) GPSMessageStore).data.GpsSatellites = GPS.satellites;
  sendMessage(GPSMessageStore);
}*/

void setupSensorInputs() {
  GPS.begin(9600);

  GPS.sendCommand(PMTK_SET_NMEA_OUTPUT_RMCGGA);
  GPS.sendCommand(PMTK_SET_NMEA_UPDATE_1HZ);
  //GPS.sendCommand(PGCMD_ANTENNA);
  //GPSSerial.println(PMTK_Q_RELEASE);

  //fix to stop excel complaining about illegal characters when GPS fix not yet aqcuired. Ignore this. GPS fix messages are no longer sent until fix is found
  //gpsData.latitude.data.GpsLat = 'U'; //U = Unknown. Will become either E or W when GPS gets location
  //gpsData.longitude.data.GpsLon = 'U'; //Will become either N or S when GPS gets location
  //DEBUG_PRINTLN("Set GpsLat and GpsLon to U to stop excel complaining");

  /* setup() then calls waitForGPSTime(), which waits briefly for the GPS
   * time before the log files are opened. The status message's "GPS Time
   * Obtained" byte shows whether the GPS has the time (updateGPSTimeStatus). */
}

bool gpsHasTime() {
  /* Whether the GPS module knows the date and time. Until it does, it reports
   * year 0, or its default date of 5 January 1980 (year 80), as seen at the
   * start of the NMEA logs (e.g. $GPRMC,...,050180). The date comes from RMC
   * sentences and is kept by the GPS object between them. */
  return GPS.year != 0 && GPS.year != 80;
}

void updateGPSTimeStatus() {
  /* "GPS Time Obtained" in the status message: 0x00 (unknown) until the first
   * GPS sentence is parsed, then 0xFF (good) while the GPS knows the date and
   * time, or 0xAA (bad) while it does not. Updated from every parsed sentence,
   * so it follows the GPS module: the module keeps the time without a position
   * fix, and keeps it over a restart of the board if its backup battery holds. */
  setGPSObtainedStatus(gpsHasTime() ? STAT_GOOD : STAT_BAD);
}

uint8_t gpsUpdateSeconds() {
  /* The GPS module sends its sentences once a second (PMTK_SET_NMEA_UPDATE_1HZ
   * in setupSensorInputs), so the GPS messages are sent every gps_update ms
   * (config.txt) rounded to whole GPS seconds: 1000 every second, 2000 every
   * other second, and so on. Anything under 1500, including 0 (a config.txt
   * without the key), is every second, the most the GPS module gives. */
  uint16_t seconds = (config.gps_update + 500UL) / 1000;
  if (seconds < 1) return 1;
  if (seconds > 255) return 255;
  return seconds;
}

bool readGPS() {
  // Returns true if a new RMC sentence (time, date, fix, speed) was parsed.
  // Each GPS second the module sends GGA (altitude, satellites) then RMC, so
  // this is when the GPS time has just changed and all the GPS values are
  // from the same second.
  // Drain everything the GPS has sent since the last loop. The old version read
  // one char per loop(), so whenever loop() stalled (SD writes, CAN) the 64-byte
  // Serial1 buffer overflowed and sentences were lost or corrupted.
  bool newSecond = false;
  while (GPSSerial.available()) {
    char c = GPS.read();
    if (c) {
      logNMEAChar(c); // raw byte to SD before parsing: source of truth
#ifdef GPSECHO
      DEBUG_PRINT(c);
#endif
    }
    if (GPS.newNMEAreceived()) {
      DEBUG_PRINTLN("New NMEA received");
      if (GPS.parse(GPS.lastNMEA())) {
        DEBUG_PRINTLN("New NMEA parsed");
        updateGPSTimeStatus();
        if (strcmp(GPS.lastSentence, "RMC") == 0) newSecond = true;
      } else {
        DEBUG_PRINTLN("Could not parse new NMEA");
      }
      //debug print NMEA
      DEBUG_PRINT("NMEA: ");
      DEBUG_PRINTLN(GPS.lastNMEA());
    }
  }
  return newSecond;
}

void updateGPS() { //https://learn.adafruit.com/adafruit-ultimate-gps?view=all //FIX LED flashes every second until it gets a fix
    //char c = GPS.read(); //check why reading more frequently than logging. (reads every loop but only logs after a certain time interval). Not sure if necessary
    //if (millis() - timer > config.gps_update) { //handled in calling code (Telemetry.ino)
        //timer = millis(); // reset the timer
        /* Send the time as soon as the GPS knows it, with or without a
         * position fix: with its backup battery the module keeps the time
         * while the car is off, and has it within a second of power-up,
         * well before a fix. The message's GpsFix field says whether there
         * is a fix. The receiver uses this message to timestamp everything
         * (it ignores day 0 and implausible years, not a missing fix). */
        if (gpsHasTime()) {
          updateTimeCANMsg();
          sendMessage(time);
        }
        if(GPS.fix) {
          gps2canMsgs();  // position, speed, altitude: only meaningful with a fix
        }
    //}
}

void waitForGPSTime() {
  /* At start-up, wait up to GPS_TIME_WAIT_MS for the GPS to report the date
   * and time, so the log files are named after the date (YYMMDDNN) and the
   * first message sent, the TimeAndFix that synchronises the receiver, holds
   * the real time. With a working backup battery the module reports its
   * clock's time in its first sentences after power-up, about once a second,
   * before it has a fix. If it does not have the time (e.g. a flat battery)
   * this gives up and the files are named 000000NN, as before. The NMEA log
   * is not open yet, so the sentences read here are not in the .gps file. */
  uint32_t start = millis();
  while (!gpsHasTime() && millis() - start < GPS_TIME_WAIT_MS) {
    readGPS();
  }
  if (gpsHasTime()) {
    updateTimeCANMsg();
    DEBUG_PRINT("GPS time obtained after ms: ");
    DEBUG_PRINTLN(millis() - start);
  } else {
    DEBUG_PRINTLN("No GPS time yet: log files will be named 000000NN");
  }
}

long whenTimeFix() {
  return millisWhenGpsTimeUpdate;
}

void powerStatus() {
    /* Check status.
     * Update and send if there has been a change, and always on the first
     * call (the first loop after setup), so that Power is set from the input
     * even if the car is already off at start-up: without this, car_on starts
     * false, an input already at 0 never counts as a change, and Power stayed
     * 0xFF ("starting up") until the input first changed.
     * Flush SD to ensure event recorded
     * Code proceeds as normal; BMS messages can still be received when safestate.
     */
    static bool powerKnown = false;  // false until the input has been read once
    bool sleepInput = digitalRead(SLEEP_INT);  // read once, so the test and the value agree
    if (!powerKnown || car_on != sleepInput) {
        powerKnown = true;
        car_on = sleepInput;
        //updateStatus(0, car_on);
        setPowerStatus(car_on);
        //sendMessage(sysStatus);
        //dataFile.flush();
        DEBUG_PRINT("State of car: ");
        DEBUG_PRINTLN(car_on);
    }
}

void flagStatus() {
    /* Driver can change the flag to put a marker in the data.
     * Only update and send on a change.
     */
    if (flag_status != digitalRead(FLAG_INT)) {
        flag_status = !flag_status;
        //updateStatus(4, digitalRead(FLAG_INT));
        //sendMessage(sysStatus);
        setMarkerFlagStatus(flag_status);
        DEBUG_PRINT("Flag: ");
        DEBUG_PRINTLN(flag_status);
    }
}
