#include "src/CANApi/CanApiv04.hpp"
#include "SD.hpp"
#include <SD.h>
#include "SendMessage.hpp"
#include <Adafruit_GPS.h>
#include "SerialDebugMacros.hpp"
#include "SendMessage.hpp"
#include "StatusMsg.hpp"
#include "SensorInputs.hpp"

//pins
#define MCP_SS 10 //was 51 or 10
#define SLEEP_INT 33
#define FLAG_INT 22

CANHelper::CanMsgHandler CANHandler(MCP_SS);
// A second handle on the same MCP2515 CAN controller (same chip select pin).
// CANHandler keeps its MCP2515 private (in the CANApi submodule), so this one
// is used to reset the controller in setup() and to check for waiting frames
// in loop(). An MCP2515 object holds only the pin and SPI settings, so two
// handles on the same chip are safe.
MCP2515 canController(MCP_SS);
#define MAX_CAN_FRAMES_PER_LOOP 8 // so GPS, SD and status still run during long bursts

// CAN acceptance filters (setupCAN). Receive buffer 0 takes every standard
// (11-bit ID) frame. Receive buffer 1 takes only these extended (29-bit ID)
// frames: the Orion thermistor expansion module's two temperature messages,
// 0x1838F380 (general broadcast, type 2) and 0x1839F380 (summary to the BMS,
// type 1), which differ only in ID bit 16, so the mask leaves that bit out.
// Every other extended frame is dropped by the MCP2515 itself: the module's
// J1939 address claim, 0x18EEFF80 (0xFF80 as sent), 5 times a second with no
// measurements in it, and any other device's 29-bit IDs (none on Peri in
// December 2026: add a filter here for a new one). See
// dbc/peri-WSC-2027/orion-thermister-expansion.dbc.
#define THERMISTOR_EXT_ID   0x1838F380UL
#define THERMISTOR_EXT_MASK 0x1FFEFFFFUL  // all 29 ID bits except bit 16
// The SD card is written only when no CAN frame has been read for this long.
// The longest gap inside a WaveSculptor burst is about 8 ms (0x307 to 0x317,
// 12 Dec 2026), and the bursts are 40 to 200 ms apart (see SD.cpp).
#define CAN_QUIET_MICROS 10000UL
uint32_t lastCanFrameMicros = 0;  // when readCAN() last read a frame

// Health measurements, sent in the status message and reset after each one
uint16_t canOverflows = 0;    // times the MCP2515 had to drop a frame (both receive buffers full)
uint32_t maxLoopMicros = 0;   // longest loop() since the last status message
extern conf config;
extern File dataFile;
extern CANHelper::Messages::Telemetry::_TimeAndFix time;

//#define canTestMsg //This was running the whole time and sending false status messages lol
#ifdef canTestMsg
CANHelper::Messages::Telemetry::_SystemStatusMessages canTest; //synthetic CAN test
#endif

uint8_t statusNumber; //For status LEDs
void setup() { //dont forget to change bitrate to 50 kbit/s
  Serial.begin(230400);
  DEBUG_PRINTLN("Setting up");

  //Set status LED pinmodes
  pinMode(35, OUTPUT);
  pinMode(37, OUTPUT);
  pinMode(39, OUTPUT);

  statusNumber = 0;
  updateStatusLEDs(++statusNumber);
  //Set pinmodes
  pinMode(12, OUTPUT); //stop SDSS going into slave mode. This might be why the SD card is freezing
  pinMode(10, OUTPUT); // Default CS pin must be set o/p even if not being used.
  pinMode(SLEEP_INT, INPUT_PULLUP);
  pinMode(FLAG_INT, INPUT_PULLUP);

  //feature boards setups
  updateStatusLEDs(++statusNumber);
  setupSD(); //must be done before sensor inputs because GPS needs this
  updateStatusLEDs(++statusNumber);
  setupSensorInputs();
  waitForGPSTime(); //up to 3 s, so the log files are named after the GPS date
  updateStatusLEDs(++statusNumber);
  startSDLog(); //must be done after waitForGPSTime: the file name is the GPS date
  updateStatusLEDs(++statusNumber);
  setupSending();
  updateStatusLEDs(++statusNumber);
  sendMessage(time); //To synchronise receiver. This should be the first message in SD log and radio

  setupCAN();
  updateStatusLEDs(0);

  setPowerStatus(STAT_GOOD);  // Position 0 is power. Send status that setup is happening.
  updateStatus();

  //CAN test test data
#ifdef canTestMsg
  canTest.data.Power = 24;
#endif

  DEBUG_PRINTLN("Setup complete");
}

uint32_t sd_timer = millis();
uint32_t status_timer = millis();
uint32_t gps_timer = millis();
uint32_t mppt_timer = millis();
void loop() {
  //Serial.println("LOOP START");
  uint32_t loopStart = micros();

  powerStatus();  // Check power status
  flagStatus();   // Check flag
  serviceXBee();  // Send queued radio bytes, without waiting
  readCAN();      // Read all waiting CAN messages and treat accordingly
  serviceSDLogs(micros() - lastCanFrameMicros > CAN_QUIET_MICROS); // SD writes, between CAN bursts
  //pollSensor();   // Poll additional sensors

  /* Flush SD files (save their sizes) at the interval defined in the config
   * file, at the next quiet moment on the CAN bus */
  if ((millis() - sd_timer) > config.sd_update) {
    sd_timer = millis();
    requestSDFlush(); // CAN binary log + raw NMEA log
    DEBUG_PRINTLN("SD Flush");
  }

  /* Update GPS */
  readGPS();
  if((millis() - gps_timer) > config.gps_update) {
    gps_timer = millis();
    updateGPS();
  }

  /* Send system status update at desired interval */
  if ((millis() - status_timer) > config.status_update) {
    // CAN overflows and longest loop() since the last status message, capped at 255
    setCanOverflowsStatus(canOverflows > 255 ? 255 : canOverflows);
    uint32_t maxLoopMs = (maxLoopMicros + 999) / 1000; // rounded up, so any loop over 0 ms shows as at least 1
    setMaxLoopTimeStatus(maxLoopMs > 255 ? 255 : maxLoopMs);
    setRadioDropsStatus(xbeeDrops > 255 ? 255 : xbeeDrops);
    updateStatus();
    if (sdForcedWrites) {
      DEBUG_PRINT("SD blocks written without a quiet moment: ");
      DEBUG_PRINTLN(sdForcedWrites);
      sdForcedWrites = 0;
    }
    canOverflows = 0;
    maxLoopMicros = 0;
    xbeeDrops = 0;
    status_timer = millis();
  }

  /* MPPT Poll */
  if((millis() - mppt_timer) > config.mppt_update) {
    CANHelper::Messages::Telemetry::_MpptPollJaved javedPoll;
    CANHelper::Messages::Telemetry::_MpptPollWoof woofPoll;

    //Send to radio and SD
    sendMessage(javedPoll);
    sendMessage(woofPoll);

    //Send over CAN bus
    CANHandler.send(javedPoll);
    CANHandler.send(woofPoll);
    mppt_timer = millis();
  }

#ifdef canTestMsg
  CANHandler.send(canTest);
#endif

  //Serial.println("Reading...");
  //CANHandler.read();

  //DEBUG_PRINTLN(""); //println break between frames. Easier to read serial
  //delay(1000); //This breaks GPS. Something to do with Serial overwriting probably

  uint32_t loopTime = micros() - loopStart;
  if (loopTime > maxLoopMicros) maxLoopMicros = loopTime;
}

void setupCAN()
{
  /* Reset the MCP2515, then set the bit rate, the acceptance filters and
   * normal mode again (reset leaves it in configuration mode). CANHandler's
   * constructor sets the bit rate and mode but never resets the chip, so until
   * December 2026 it ran with its power-on settings: every frame went to
   * receive buffer 0 and buffer 1 was never used, so a second frame arriving
   * while the first was being sent was lost. reset() turns on rollover from
   * buffer 0 to buffer 1 (BUKT). */
  if (canController.reset() != MCP2515::ERROR_OK) {
    DEBUG_PRINTLN("CAN controller reset failed");
  }
  if (canController.setBitrate(CAN_125KBPS, MCP_8MHZ) != MCP2515::ERROR_OK) {
    DEBUG_PRINTLN("CAN bit rate setting failed");
  }

  /* Acceptance filters (see THERMISTOR_EXT_ID above). A filter's EXIDE bit
   * (the `ext` argument) makes it match only standard or only extended
   * frames. Buffer 0 (mask 0, filters 0 and 1): mask 0 compares no ID bits,
   * and both filters are standard, so every standard frame is accepted and no
   * extended frame. Buffer 1 (mask 1, filters 2 to 5): all four filters are
   * the thermistor ID, extended, so only the two thermistor messages. A
   * standard frame that arrives while buffer 0 is full still rolls over into
   * buffer 1 (BUKT), whatever buffer 1's filters. */
  bool filtersOk =
      canController.setFilterMask(MCP2515::MASK0, false, 0) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF0, false, 0) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF1, false, 0) == MCP2515::ERROR_OK &&
      canController.setFilterMask(MCP2515::MASK1, true, THERMISTOR_EXT_MASK) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF2, true, THERMISTOR_EXT_ID) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF3, true, THERMISTOR_EXT_ID) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF4, true, THERMISTOR_EXT_ID) == MCP2515::ERROR_OK &&
      canController.setFilter(MCP2515::RXF5, true, THERMISTOR_EXT_ID) == MCP2515::ERROR_OK;
  if (!filtersOk) {
    DEBUG_PRINTLN("CAN acceptance filter setting failed");
  }
  if (canController.setNormalMode() != MCP2515::ERROR_OK) {
    DEBUG_PRINTLN("CAN normal mode setting failed");
  }
}

void readCAN()
{
  /* Read every CAN frame waiting in the MCP2515's two receive buffers, not
   * just one per loop(): frames can arrive about 1 ms apart, and the loop
   * often takes longer. Capped so that a long burst cannot hold up the GPS,
   * SD card and status work in loop(). */
  for (uint8_t n = 0; n < MAX_CAN_FRAMES_PER_LOOP && canController.checkReceive(); n++) {
    CANHandler.read();
    lastCanFrameMicros = micros();
  }

  /* Count frames the MCP2515 had to drop because both receive buffers were
   * full (its RX0OVR / RX1OVR error flags), then clear the flags. Each flag
   * found set means at least one frame was lost, so this is a lower bound.
   * Only the overflow flags and ERRIF are cleared: clearRXnOVR() would also
   * clear the receive flags of frames still waiting to be read. */
  uint8_t eflg = canController.getErrorFlags();
  if (eflg & (MCP2515::EFLG_RX0OVR | MCP2515::EFLG_RX1OVR)) {
    if (eflg & MCP2515::EFLG_RX0OVR) canOverflows++;
    if (eflg & MCP2515::EFLG_RX1OVR) canOverflows++;
    canController.clearRXnOVRFlags();
    canController.clearERRIF();
  }
}

void updateStatusLEDs(uint8_t statusCode)
{
  digitalWrite(35, (statusCode & 4) ? HIGH : LOW);
  digitalWrite(37, (statusCode & 2) ? HIGH : LOW);
  digitalWrite(39, (statusCode & 1) ? HIGH : LOW);
  //delay(1000);
}

//Just relays all CAN messages over radio
void CANHelper::Messages::processAll(CANHelper::Messages::CANMsg& msg)
{
  sendMessage(msg);

  //if 0xXX1, its a status message. See updateStatus below
  /*if(msg.metadata.is & 1) {

  }*/
}

/*void updateStatus(int pos, uint8_t val) { //wandering if worth adding to library. Then all IDs in format 0xXX1 could be status IDs. Can then log them in status logs
    // Have as a function so we can add functionality like LEDs.
    sysStatus.data[pos] = val;
}*/

void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_SystemStatusMessages&) {}  // not used: these are the board's own messages
void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_TimeAndFix&) {}  // not used: these are the board's own messages
void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_SpeedAndAngle&) {}  // not used: these are the board's own messages
void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_AltitudeAndSatellites&) {}  // not used: these are the board's own messages
void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_MpptPollJaved&) {}  // not used: these are the board's own messages
void CANHelper::Messages::processMessage(CANHelper::Messages::Telemetry::_MpptPollWoof&) {}  // not used: these are the board's own messages
