#include "Arduino.h"
#include "SD.hpp"
#include "SerialDebugMacros.hpp"
#include <SD.h>
#include <SPI.h>
#include "StatusMsg.hpp"
#include "SendMessage.hpp"
#include <ArduinoJson.h>
#include "src/CANApi/CanApiv04.hpp"

#define SD_SS 12 //was 12 or 53
#define CONFIG_FILENAME "config.txt"

conf config;
extern CANHelper::Messages::Telemetry::_TimeAndFix time;
File dataFile;
File nmeaFile; // raw GPS NMEA stream, same YYMMDDNN name as dataFile with .gps extension (SD library allows 3-letter extensions only)

// SD card writes, kept out of the way of CAN reads.
//
// The MCP2515 CAN controller holds only two received frames, and its
// interrupt pin is not wired, so loop() must call readCAN() at least every
// 2 ms or so while a burst of CAN frames is arriving (at 125 kbit/s a frame
// takes about 1 ms). A write to the SD card can take several ms, so writing
// each frame to the card as it arrived lost about 3% of frames on the car
// (WaveSculptor bursts: 4 to 16% of some messages, 12 Dec 2026).
//
// So both log files are collected in RAM and written to the card in whole
// 512-byte blocks by serviceSDLogs(), called from loop(), and only:
//   * when the CAN bus has been quiet for CAN_QUIET_MICROS (Telemetry.ino):
//     a WaveSculptor burst has finished, and the next is tens of ms away;
//     a single frame arriving during a write fits in the MCP2515; and
//   * when the card is not still busy storing the previous block
//     (File::availableForWrite() is 0 while it is). availableForWrite() also
//     puts the file in the SD library's non-blocking mode, so a block write
//     sends the 512 bytes (about 1 ms) and returns without waiting for the
//     card to store them; the board reads CAN frames meanwhile.
// One block is written per pass of loop(), so readCAN() runs between writes.
//
// The SD library has a single 512-byte block cache, shared by all open files.
// A write of less than a whole block goes through that cache: if the cache
// holds the other file's block, that block is first written to the card and
// this file's block read in, a few ms each. A write of exactly one whole,
// block-aligned 512 bytes is sent straight to the card instead, without using
// the cache (SdFile::write in the SD library). Every write here is a whole
// block, so the files' lengths are always multiples of 512 and stay aligned.
//
// If a buffer fills before a quiet moment comes (it holds about 1 s of CAN
// frames), a block is written straight away, as before this change, and
// counted in sdForcedWrites. Cost: the frames still in RAM (up to about 1 s
// of CAN frames, and up to about 7 s of NMEA) are lost if the power goes.
#define SD_BLOCK_SIZE 512
#define CAN_LOG_BLOCKS 3    // 1.5 kB: about 1 s of CAN frames at 1.4 kB/s
#define NMEA_LOG_BLOCKS 2   // 1 kB: about 7 s of NMEA at 140 B/s
#define SD_FLUSH_MAX_WAIT_MS 2000  // flush anyway if no quiet moment comes for this long

struct BlockLog {
    File* file;
    uint8_t* buf;
    uint16_t size;   // bytes, a whole number of blocks
    uint16_t head;   // oldest byte not yet written: always the start of a block
    uint16_t count;  // bytes waiting
};
static uint8_t canLogBuf[CAN_LOG_BLOCKS * SD_BLOCK_SIZE];
static uint8_t nmeaLogBuf[NMEA_LOG_BLOCKS * SD_BLOCK_SIZE];
static BlockLog canLog = {&dataFile, canLogBuf, sizeof(canLogBuf), 0, 0};
static BlockLog nmeaLog = {&nmeaFile, nmeaLogBuf, sizeof(nmeaLogBuf), 0, 0};
uint16_t sdForcedWrites = 0;        // blocks written without waiting for a quiet moment
static bool sdFlushDue = false;
static uint32_t sdFlushDueSince = 0;

// TEMPORARY SOLUTION: SD wait test (branch PERI-DEVELOPMENT-BBJ-1226SDwaitTest).
// Finds out whether the quiet-time writes below really happen, or whether the
// card always looks busy and every block ends up as a forced write. Run 1 (13
// Dec 2026): always busy. cardReady() below is the fix being tried. The results are sent as message 0x112 (radio and SD log, not the
// CAN bus) after each status message; read them with tools/read_sd_test.py.
#define SD_TEST_ID 0x112
#define SD_TEST_STUCK_MS 50  // a card should be free again this long after a write
struct {
    uint8_t quietWrites;    // blocks written in a quiet moment, as intended
    uint8_t forcedWrites;   // blocks written because the buffer was full
    uint8_t busyAnswers;    // times availableForWrite() said 0 (stops at 255)
    uint8_t longestWrite;   // longest block write, in 0.1 ms (stops at 255)
    uint8_t longestFlush;   // longest flush, in ms (stops at 255)
    uint8_t thrownAway;     // first byte from the card, 50 ms or more after a write (see cardReady) ...
    uint8_t thenReady;      // ... and whether the library then said it was ready (1) or busy (0)
    uint8_t checked;        // 1 if thrownAway and thenReady were filled in, else 0
} sdTest;
static uint32_t lastWriteMs = 0;

static uint8_t cap255(uint32_t n) { return n > 255 ? 255 : n; }

static bool cardReady(File& file) {
    /* Whether the card can take a block now, without waiting.
     *
     * The SD library's availableForWrite() decides from the first byte the
     * card sends after it is selected (0xFF = not busy). On the car that first
     * byte is wrong even when the card is free, so the library always said
     * busy and no block was ever written in a quiet moment (13 Dec 2026 test).
     * The bytes after it are right. So select the card and throw one byte away
     * first; the library then reads a good one. */
    SPI.beginTransaction(SPISettings(4000000, MSBFIRST, SPI_MODE0)); // as the SD library
    digitalWrite(SD_SS, LOW);
    uint8_t thrownAway = SPI.transfer(0xFF);
    digitalWrite(SD_SS, HIGH);
    SPI.endTransaction();
    bool ready = file.availableForWrite() != 0;

    // SD wait test: what was thrown away, long after the last write
    if (!ready && sdTest.busyAnswers < 255) sdTest.busyAnswers++;
    if (!sdTest.checked && millis() - lastWriteMs >= SD_TEST_STUCK_MS) {
        sdTest.thrownAway = thrownAway;
        sdTest.thenReady = ready;
        sdTest.checked = 1;
    }
    return ready;
}

void sendSDTest() {
    /* Send the results since the last call, then start again from 0. */
    CANHelper::Messages::Telemetry::_SystemStatusMessages msg; // any 8-byte message will do
    msg.metadata.id = SD_TEST_ID;
    memcpy(&msg.data, &sdTest, 8);
    memset(&sdTest, 0, sizeof(sdTest)); // first: sendMessage() may itself write a block
    sendMessage(msg);
}

static void writeBlock(BlockLog& log) {
    /* Write the oldest whole block. head is always the start of a block and
     * the buffer is a whole number of blocks, so the block is contiguous. */
    uint32_t start = micros();
    log.file->write(log.buf + log.head, SD_BLOCK_SIZE);
    uint8_t took = cap255((micros() - start) / 100);
    if (took > sdTest.longestWrite) sdTest.longestWrite = took;
    lastWriteMs = millis();
    log.head += SD_BLOCK_SIZE;
    if (log.head >= log.size) log.head = 0;
    log.count -= SD_BLOCK_SIZE;
}

static void append(BlockLog& log, const uint8_t* data, uint8_t len) {
    if (!*log.file) return;  // no card, or the file did not open
    if (log.count + len > log.size) {
        writeBlock(log);  // full: no quiet moment came in time
        sdForcedWrites++;
        sdTest.forcedWrites++;
    }
    uint16_t tail = log.head + log.count;
    if (tail >= log.size) tail -= log.size;
    for (uint8_t i = 0; i < len; i++) {
        log.buf[tail] = data[i];
        if (++tail == log.size) tail = 0;
    }
    log.count += len;
}

void logCANFrame(const uint8_t* frame, uint8_t len) {
    /* Add one frame, exactly as sent to the radio, to the CAN log (.BIN). */
    append(canLog, frame, len);
}

void logNMEAChar(char c) {
    /* Record one raw byte from the GPS module, before any parsing, so the file
     * holds exactly what the module sent (including sentences that later fail
     * checksum). Standard NMEA, so it opens in any GPS tool. Nothing is
     * recorded if gps_nmea_log is 0 in config.txt (nmeaFile is not opened).
     */
    uint8_t b = c;
    append(nmeaLog, &b, 1);
}

static void flushSDLogs() {
    /* Save both files' sizes in the card's directory. Partly filled blocks
     * stay in RAM: writing them would break the block alignment (see above). */
    dataFile.flush();
    if (nmeaFile) {
        nmeaFile.flush();
    }
}

void requestSDFlush() {
    /* Called every sd_update ms: flush at the next quiet moment. */
    if (!sdFlushDue) {
        sdFlushDue = true;
        sdFlushDueSince = millis();
    }
}

void serviceSDLogs(bool canBusQuiet) {
    /* Called on every pass of loop(), after readCAN(). Does at most one SD
     * card operation, and only when the CAN bus is quiet and the card is not
     * busy, except a flush that has waited SD_FLUSH_MAX_WAIT_MS. */
    bool flushOverdue = sdFlushDue && (millis() - sdFlushDueSince) > SD_FLUSH_MAX_WAIT_MS;
    if (!canBusQuiet && !flushOverdue) return;

    // A buffer only holds data if its file is open (see append)
    BlockLog* log = canLog.count >= SD_BLOCK_SIZE ? &canLog
                  : nmeaLog.count >= SD_BLOCK_SIZE ? &nmeaLog : NULL;
    if (log) {
        // 0 while the card is busy. Also sets this file's non-blocking write
        // mode (it is kept per file), so the write does not wait for the card.
        if (!cardReady(*log->file)) return;
        writeBlock(*log);
        sdTest.quietWrites++;
    } else if (sdFlushDue) {
        if (dataFile) {
            if (!flushOverdue && !cardReady(dataFile)) return;
            uint32_t start = millis();
            flushSDLogs();
            uint8_t took = cap255(millis() - start);
            if (took > sdTest.longestFlush) sdTest.longestFlush = took;
            lastWriteMs = millis();
        }
        sdFlushDue = false;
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
    config.mppt_update = 1000;
    config.gps_nmea_log = 1;    // record the raw GPS NMEA stream
    DEBUG_PRINTLN("Using defaults");

    /// Actually probably better to set these at the start and overwrite IF we can. ie if we can't we just use the original value
    /// However, I think a null field just overwrites as zero...
}

void load_config() {
    // Open file for reading
    File configFile = SD.open(CONFIG_FILENAME);
    DEBUG_PRINT("Opening: ");
    DEBUG_PRINTLN(CONFIG_FILENAME);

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
    config.sd_update = doc["sd_update"];    DEBUG_PRINT("SD UPDATE:\t");    DEBUG_PRINTLN(config.sd_update);
    config.status_update = doc["status_update"];    DEBUG_PRINT("STATUS UPDATE:\t");    DEBUG_PRINTLN(config.status_update);
    config.mppt_update = doc["mppt_update"]; DEBUG_PRINT("MPPT UPDATE:\t");  DEBUG_PRINTLN(config.mppt_update);
    config.gps_nmea_log = doc["gps_nmea_log"] | 1;  DEBUG_PRINT("GPS NMEA LOG:\t");    DEBUG_PRINTLN(config.gps_nmea_log);  // on (1) if not in config.txt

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
