#include "Arduino.h"
#include "SD.hpp"
#include "SerialDebugMacros.hpp"
#include <SD.h>
#include "StatusMsg.hpp"
#include <ArduinoJson.h>
#include "src/CANApi/CanApiv04.hpp"

#define SD_SS 12 //was 12 or 53
#define CONFIG_FILENAME "config.txt"

conf config;
extern CANHelper::Messages::Telemetry::_TimeAndFix time;
File dataFile;
File nmeaFile; // raw GPS NMEA stream, same YYMMDDNN name as dataFile with .gps extension (SD library allows 3-letter extensions only)

// The SD library has a single 512-byte block cache, shared by all open files.
// A write of less than a whole block goes through that cache: if the cache
// holds the other file's block, that block is first written to the card and
// this file's block read in, a few ms each, during which CAN frames are not
// read. A write of exactly one whole, block-aligned 512 bytes is sent straight
// to the card instead, without using the cache (SdFile::write in the SD
// library). So the NMEA stream is collected into whole blocks and written only
// when a block is full: dataFile's CAN frames keep the cache to themselves.
// The file's length is then always a multiple of 512, so every write stays
// aligned. Cost: up to 511 bytes (about 3.5 s at the GPS's 1 Hz RMC + GGA) of
// NMEA are lost if the power goes before the block is full.
#define SD_BLOCK_SIZE 512
static uint8_t nmeaBuf[SD_BLOCK_SIZE];
static uint16_t nmeaBufLen = 0;

void logNMEAChar(char c) {
    /* Record one raw byte from the GPS module, before any parsing, so the file
     * holds exactly what the module sent (including sentences that later fail
     * checksum). Standard NMEA, so it opens in any GPS tool. Nothing is
     * recorded if gps_nmea_log is 0 in config.txt (nmeaFile is not opened).
     */
    if (!nmeaFile) return;
    nmeaBuf[nmeaBufLen++] = c;
    if (nmeaBufLen >= SD_BLOCK_SIZE) {
        nmeaFile.write(nmeaBuf, SD_BLOCK_SIZE);  // one whole block: bypasses the cache
        nmeaBufLen = 0;
    }
}

void flushSDLogs() {
    /* Save both files' sizes in the card's directory. The partly filled NMEA
     * block is not written here: writing it would break the block alignment
     * (see above). */
    dataFile.flush();
    if (nmeaFile) {
        nmeaFile.flush();
    }
}

void set_defaults() {
    /* We run this if for whatever reason we can't read config.txt
        a)  Either can't initialise SD card, or
        b)  can't find file or deserialize it.
        c)  At the moment if a field doesn't exist, it's incorrectly read as zero.
     */
    config.gps_update = 2000; // 2000ms update on position and time
    config.sd_update = 2000;
    config.status_update = 500;
    config.time_fix = 20000; //
    config.mppt_update = 1000;
    config.serialCanMsg = 1;    // Default send CAN messages on serial
    config.gps_nmea_log = 1;    // record the raw GPS NMEA stream
    config.value0 = -1;
    config.value1 = -1;
    DEBUG_PRINTLN("Using defaults");

    /// Actually probably better to set these at the start and overwrite IF we can. ie if we can't we just use the original value
    /// However, I think a null field just overwrites as zero...
}

void load_config() {
    // Open file for reading
    File configFile = SD.open(CONFIG_FILENAME);
    DEBUG_PRINT("Opening: ");
    DEBUG_PRINTLN(CONFIG_FILENAME);
    //char configFile[] = "{\"speedtype\":\"kmh\",\"mode\":1,\"somevalues\":[1.1,1.23456]}";

    // Size of the stuff. Keys read from a file are copied into the document, so
    // this must hold every key and value in config.txt; if it is too small,
    // deserializeJson fails and all the defaults are used. Only used during
    // setup. Tool to calculate this value: https://arduinojson.org/v6/assistant/
    DynamicJsonDocument doc(384);

    // Parse the file
    DeserializationError error = deserializeJson(doc, configFile);

    if (error) {
        setLoadedConfigStatus(STAT_DEFAULTS);  // Cry if we have an error
        //sendMessage(sysStatus);
        DEBUG_PRINT(F("deserializeJson() failed: "));
        DEBUG_PRINTLN(error.f_str());
        // But also do what we can and use some defaults
        set_defaults();
        return;
    }

    setLoadedConfigStatus(STAT_GOOD);  // No error
    //sendMessage(sysStatus);

    // Put the read values into our config structure
    config.gps_update = doc["gps_update"];  DEBUG_PRINT("GPS UPDATE:\t");   DEBUG_PRINTLN(config.gps_update);
    config.time_fix = doc["time_fix"];      DEBUG_PRINT("TIME FIX:\t");     DEBUG_PRINTLN(config.time_fix);
    config.sd_update = doc["sd_update"];    DEBUG_PRINT("SD UPDATE:\t");    DEBUG_PRINTLN(config.sd_update);
    config.status_update = doc["status_update"];    DEBUG_PRINT("STATUS UPDATE:\t");    DEBUG_PRINTLN(config.status_update);
    config.mppt_update = doc["mppt_update"]; DEBUG_PRINT("MPPT UPDATE:\t");  DEBUG_PRINTLN(config.mppt_update);
    config.serialCanMsg = doc["serialCanMsg"];      DEBUG_PRINT("SERIAL CAN:\t");       DEBUG_PRINTLN(config.serialCanMsg);
    config.gps_nmea_log = doc["gps_nmea_log"] | 1;  DEBUG_PRINT("GPS NMEA LOG:\t");    DEBUG_PRINTLN(config.gps_nmea_log);  // on (1) if not in config.txt
    config.value0 = doc["spare"][0];   DEBUG_PRINT("VAL0:\t");   DEBUG_PRINTLN(config.value0);
    config.value1 = doc["spare"][1];   DEBUG_PRINT("VAL1:\t");   DEBUG_PRINTLN(config.value1);

    DEBUG_PRINTLN("Configuration set from SD, closing file");
    // Close the file; we can only have one open at a time
    configFile.close();

    // If wanted to do a bigger file: https://arduinojson.org/v6/how-to/deserialize-a-very-large-document/
}

void startSDLog() {
    // filename is "dataYYMMDD00.csv"
    // https://learn.adafruit.com/adafruit-data-logger-shield/using-the-real-time-clock-3
    DEBUG_PRINTLN("Starting SD log");

    // Get date. If GPS signal is not available this will default to 00/00/00
    int8_t YY = time.data.GpsYear;
    int8_t MM = time.data.GpsMonth;
    int8_t DD = time.data.GpsDay;

    char filename[13]; //"YYMMDD00.txt" Filename is max 12 characters long

    // Replace YYMMDD with date
    filename[0] = YY/10 + '0';
    filename[1] = YY%10 + '0';
    filename[2] = MM/10 + '0';
    filename[3] = MM%10 + '0';
    filename[4] = DD/10 + '0';
    filename[5] = DD%10 + '0';
    
    filename[8] = '.';
    filename[9] = 'b'; //t
    filename[10] = 'i'; //x
    filename[11] = 'n'; //t
    filename[12] = '\0';

    // NMEA log shares the name, so YYMMDDNN.bin and YYMMDDNN.gps are one session
    char nmeaFilename[13];

    // If we've already recorded today, +1 to trailing number
    for (uint8_t i = 0; i < 100; i++) {
        filename[10-4] = i/10 + '0';
        filename[11-4] = i%10 + '0';
        memcpy(nmeaFilename, filename, sizeof(filename));
        nmeaFilename[9] = 'g';
        nmeaFilename[10] = 'p';
        nmeaFilename[11] = 's';
        if (! SD.exists(filename) && ! SD.exists(nmeaFilename)) {
            if (config.gps_nmea_log) {
                nmeaFile = SD.open(nmeaFilename, FILE_WRITE);
                if (nmeaFile) {
                    DEBUG_PRINT("Opening NMEA file: ");
                    DEBUG_PRINTLN(nmeaFilename);
                } else {
                    DEBUG_PRINT("Could not open NMEA file: ");
                    DEBUG_PRINTLN(nmeaFilename);
                }
            } else {
                DEBUG_PRINTLN("GPS NMEA log off (gps_nmea_log is 0 in config.txt)");
            }

            dataFile = SD.open(filename, FILE_WRITE); // Only create a new file which doesn't exist
            if (dataFile) {
                DEBUG_PRINT("Opening file: ");
                DEBUG_PRINTLN(filename);
                // Log our current configuration in some form
                //dataFile.println("Logging to file");
                //dataFile.println("ESC ID0 ID1 DLC B0 B1 B2 B3 B4 B5 B6 B7 CRC0 CRC1");
                
                //dataFile.println("ID0 ID1 DLC B0 B1 B2 B3 B4 B5 B6 B7 CRC0 CRC1 ESC"); //moving marker to the end to simplify receiver code
                //dataFile.println("");
                
                //dataFile.flush();
                //updateStatus(3, 100+i);   // Config file opened with i=i
                setLoadedConfigStatus(100 + i);
                //sendMessage(sysStatus);
            }
            // if the file isn't open, pop up an error:
            else {
                DEBUG_PRINT("Could not open file: ");
                DEBUG_PRINTLN(filename);
                /// Some sort of backup filename here?
                // will only log in loop if dataFile==True
                //updateStatus(3, 90);   // Config file not opened
                //sendMessage(sysStatus);
                setLoadedConfigStatus(90);
            }
            return;
        }
    }
}

void setupSD() {
  /* Start the SD card */
  if(SD.begin(SD_SS)) {
    DEBUG_PRINTLN("SD card initialised");
    setWritingSDStatus(STAT_GOOD);
    load_config(); // Load mode and pop it in config
  } else {
    DEBUG_PRINTLN("SD card failed, or not present");
    setWritingSDStatus(STAT_BAD);
    set_defaults(); //use default config
  }

  //start SD log even when card not present. When it is inserted, log should automatically start writing (without reboot)
  //startSDLog(); //moved to main file due to how it depends on when GPS starts
}
